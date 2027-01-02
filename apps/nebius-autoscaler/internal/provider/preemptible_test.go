package provider_test

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"

	computepb "github.com/nebius/gosdk/proto/nebius/compute/v1"
	corev1 "k8s.io/api/core/v1"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/provider"
)

const preemptiblePool = "gpu-shared-preemptible"

// newPreemptibleEnv adds a temporary pool that shares the node configuration of the regular one.
func newPreemptibleEnv(t *testing.T) *env {
	t.Helper()
	e := newEnv(t)
	temporary := e.cfg.Pools[0]
	temporary.Name, temporary.Preemptible = preemptiblePool, true
	e.cfg.Pools = append(e.cfg.Pools, temporary)
	return e
}

// running orders one server, configures it and boots it.
func (e *env) running(pool string) *computepb.Instance {
	e.t.Helper()
	e.mustIncrease(pool, 1)
	e.refresh()
	e.fake.boot()
	e.refresh()
	return e.fake.all()[0]
}

// preempt stops a server the way Compute does: the order in the spec stays unchanged.
func (e *env) preempt(id string) {
	e.fake.with(func() { e.fake.instances[id].Status.State = computepb.InstanceStatus_STOPPED })
}

func TestPreemptiblePoolOrdersPreemptibleServer(t *testing.T) {
	e := newPreemptibleEnv(t)
	spec := e.running(preemptiblePool).GetSpec()
	wantEqual(t, spec.GetPreemptible().GetOnPreemption(), computepb.PreemptibleSpec_STOP, "preemption policy")
	wantEqual(t, spec.GetRecoveryPolicy(), computepb.InstanceRecoveryPolicy_FAIL, "recovery policy")
	wantEqual(t, spec.GetFollowsSpotPrice() != nil, true, "spot pricing")
	wantEqual(t, spec.GetStopped(), false, "stopped after configuration")
}

func TestRegularPoolOrdersRegularServer(t *testing.T) {
	e := newPreemptibleEnv(t)
	spec := e.running("gpu-shared").GetSpec()
	wantEqual(t, spec.GetPreemptible() == nil, true, "no preemptible spec")
	wantEqual(t, spec.GetPricingModel() == nil, true, "no pricing model")
	wantEqual(t, spec.GetRecoveryPolicy(), computepb.InstanceRecoveryPolicy_RECOVER, "recovery policy")
}

func TestPreemptedServerIsDeletedAndNotRestarted(t *testing.T) {
	for _, restarted := range []bool{false, true} {
		t.Run(fmt.Sprintf("restarted=%t", restarted), func(t *testing.T) {
			e := newPreemptibleEnv(t)
			id := e.running(preemptiblePool).GetMetadata().GetId()
			updates := e.fake.count("Update")
			e.preempt(id)
			if restarted {
				e.restart()
			}
			for range 3 {
				e.refresh()
			}
			wantEqual(t, e.fake.count("Update"), updates, "starts after preemption")
			wantEqual(t, e.fake.count("Delete"), 1, "deletions")
			wantEqual(t, len(e.fake.all()), 0, "servers left")
			wantEqual(t, e.target(preemptiblePool), 0, "target size")
			// Autoscaler may still ask to delete the node it saw earlier.
			if !restarted {
				if err := e.remove(preemptiblePool, "nebius://"+id); err != nil {
					t.Fatalf("DeleteNodes: %v", err)
				}
			}
		})
	}
}

func TestPreemptedServerDeletionIsRetried(t *testing.T) {
	e := newPreemptibleEnv(t)
	id := e.running(preemptiblePool).GetMetadata().GetId()
	e.preempt(id)
	e.fake.with(func() { e.fake.deleteOpFail = opFailure(noResources()) })
	e.refresh()
	wantEqual(t, len(e.fake.all()), 1, "servers after a failed deletion")
	e.fake.with(func() { e.fake.deleteOpFail = nil })
	e.refresh()
	wantEqual(t, len(e.fake.all()), 0, "servers after the retry")
}

func TestPreemptedServerShownAsDeleting(t *testing.T) {
	e := newPreemptibleEnv(t)
	id := e.running(preemptiblePool).GetMetadata().GetId()
	e.preempt(id)
	e.fake.with(func() { e.fake.pendingOps = true })
	e.refresh()
	e.refresh()
	wantEqual(t, e.fake.count("Delete"), 1, "deletions")
	wantEqual(t, e.nodes(preemptiblePool)[0].GetStatus().GetInstanceState(), protos.InstanceStatus_instanceDeleting, "state")
}

func TestStoppedServerThatIsNotPreemptedStays(t *testing.T) {
	cases := map[string]struct {
		pool        string
		reconciling bool
	}{
		"regular server":            {pool: "gpu-shared"},
		"preemptible being started": {pool: preemptiblePool, reconciling: true},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			e := newPreemptibleEnv(t)
			id := e.running(c.pool).GetMetadata().GetId()
			e.preempt(id)
			e.fake.with(func() { e.fake.instances[id].Status.Reconciling = c.reconciling })
			e.refresh()
			wantEqual(t, e.fake.count("Delete"), 0, "deletions")
		})
	}
}

func TestPoolsShareNodeConfigurationAndLabels(t *testing.T) {
	machine, err := filepath.Abs("testdata/machine-config.yaml")
	if err != nil {
		t.Fatal(err)
	}
	pool := func(name, extra string) string {
		return fmt.Sprintf("  - {name: %s, maxSize: 1, platform: p, preset: s, bootDiskGiB: 10, gpuType: h100, machineConfigFile: %q, "+
			"template: {cpu: \"1\", memory: 1Gi, gpus: 1, gpuShares: 1, labels: {ai-platform/pool: gpu-shared}}%s}\n", name, machine, extra)
	}
	content := "cluster: example\ngpuLabel: ai-platform/gpu-type\n" +
		"nebius: {parentID: a, subnetID: b, imageID: c, securityGroupIDs: [d], filesystems: [{mountTag: weights, id: e}]}\npools:\n" +
		pool("gpu-shared", "") + pool(preemptiblePool, ", preemptible: true")
	path := filepath.Join(t.TempDir(), "config.yaml")
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg, err := provider.LoadConfig(path)
	if err != nil {
		t.Fatalf("LoadConfig: %v", err)
	}
	wantEqual(t, cfg.Pools[0].Preemptible, false, "regular pool")
	wantEqual(t, cfg.Pools[1].Preemptible, true, "temporary pool")

	e := newPreemptibleEnv(t)
	for _, name := range []string{"gpu-shared", preemptiblePool} {
		response, err := e.client.NodeGroupTemplateNodeInfo(ctx(), &protos.NodeGroupTemplateNodeInfoRequest{Id: name})
		if err != nil {
			t.Fatal(err)
		}
		node := &corev1.Node{}
		if err := node.Unmarshal(response.GetNodeBytes()); err != nil {
			t.Fatal(err)
		}
		wantEqual(t, node.Labels["ai-platform/pool"], "gpu-shared", name+" pool label")
	}
}
