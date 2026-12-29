package provider_test

import (
	"bytes"
	"context"
	"fmt"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nebius/gosdk"
	"github.com/nebius/gosdk/conn"
	computepb "github.com/nebius/gosdk/proto/nebius/compute/v1"
	rpcstatus "google.golang.org/genproto/googleapis/rpc/status"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/durationpb"
	corev1 "k8s.io/api/core/v1"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/provider"
)

const secretMarker = "example-join-secret-marker"

type logBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (l *logBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.Write(p)
}

func (l *logBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.String()
}

type env struct {
	t      *testing.T
	fake   *fakeNebius
	cfg    *provider.Config
	logs   *logBuffer
	client protos.CloudProviderClient
}

func testConfig(t *testing.T) *provider.Config {
	t.Helper()
	machine := filepath.Join(t.TempDir(), "machine.yaml")
	content := "cluster:\n  token: " + secretMarker + "\nmachine:\n  kubelet:\n    extraArgs:\n      provider-id: ${PROVIDER_ID}\n"
	if err := os.WriteFile(machine, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	pool := provider.PoolConfig{
		Name: "gpu-shared", MinSize: 0, MaxSize: 3,
		Platform: "gpu-h100-sxm", Preset: "1gpu-16vcpu-200gb", BootDiskGiB: 200,
		MachineConfigFile: machine, GPUType: "h100",
		Template: provider.TemplateConfig{
			CPU: "16", Memory: "200Gi", Pods: 110, GPUs: 1, GPUShares: 4,
			Labels: map[string]string{"ai-platform/pool": "gpu-shared"},
			Taints: []provider.TaintConfig{{Key: "nvidia.com/gpu", Value: "true", Effect: "NoSchedule"}},
		},
	}
	other := pool
	other.Name, other.MaxSize, other.GPUType = "gpu-large", 2, "h200"
	return &provider.Config{
		Cluster: "test", GPULabel: "ai-platform/gpu-type", GPUResourceName: "nvidia.com/gpu",
		ProvisionTimeout: 15 * time.Minute,
		Nebius: provider.NebiusConfig{ParentID: "project-example", SubnetID: "subnet-example", ImageID: "image-example", SecurityGroupIDs: []string{"sg-nodes-example", "sg-extra-example"},
			Filesystems: []provider.FilesystemConfig{{MountTag: "weights", ID: "computefilesystem-weights"}, {MountTag: "extra", ID: "computefilesystem-extra"}}},
		Pools: []provider.PoolConfig{pool, other},
	}
}

func newEnv(t *testing.T) *env {
	t.Helper()
	e := &env{t: t, fake: startFake(t), cfg: testConfig(t), logs: &logBuffer{}}
	e.restart()
	return e
}

// restart creates a new adapter without the previous one's state, against the same fake API.
func (e *env) restart() {
	t := e.t
	t.Helper()
	logger := slog.New(slog.NewJSONHandler(e.logs, &slog.HandlerOptions{Level: slog.LevelDebug}))
	sdk, err := provider.NewSDK(context.Background(),
		gosdk.WithCredentials(gosdk.NoCredentials()),
		gosdk.WithResolvers(conn.NewBasicResolver("nebius.*", e.fake.address)),
		gosdk.WithDialOptions(grpc.WithTransportCredentials(insecure.NewCredentials())),
		gosdk.WithLoggerHandler(logger.Handler()),
	)
	if err != nil {
		t.Fatalf("NewSDK: %v", err)
	}
	t.Cleanup(func() { _ = sdk.Close() })
	p := provider.New(e.cfg, sdk.Services().Compute().V1().Instance(),
		provider.WithLogger(logger), provider.WithRetry(10*time.Millisecond, time.Second))

	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := grpc.NewServer()
	protos.RegisterCloudProviderServer(server, p)
	go func() { _ = server.Serve(listener) }()
	t.Cleanup(server.Stop)
	connection, err := grpc.NewClient(listener.Addr().String(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = connection.Close() })
	e.client = protos.NewCloudProviderClient(connection)
}

func ctx() context.Context { return context.Background() }

func (e *env) increase(pool string, delta int32) error {
	_, err := e.client.NodeGroupIncreaseSize(ctx(), &protos.NodeGroupIncreaseSizeRequest{Id: pool, Delta: delta})
	return err
}

func (e *env) mustIncrease(pool string, delta int32) {
	e.t.Helper()
	if err := e.increase(pool, delta); err != nil {
		e.t.Fatalf("IncreaseSize: %v", err)
	}
}

func (e *env) decrease(delta int32) error {
	_, err := e.client.NodeGroupDecreaseTargetSize(ctx(), &protos.NodeGroupDecreaseTargetSizeRequest{Id: "gpu-shared", Delta: delta})
	return err
}

func (e *env) remove(pool string, providerIDs ...string) error {
	request := &protos.NodeGroupDeleteNodesRequest{Id: pool}
	for _, id := range providerIDs {
		request.Nodes = append(request.Nodes, &protos.ExternalGrpcNode{ProviderID: id, Name: id})
	}
	_, err := e.client.NodeGroupDeleteNodes(ctx(), request)
	return err
}

func (e *env) refresh() {
	e.t.Helper()
	if _, err := e.client.Refresh(ctx(), &protos.RefreshRequest{}); err != nil {
		e.t.Fatalf("Refresh: %v", err)
	}
}

func (e *env) target(pool string) int32 {
	e.t.Helper()
	response, err := e.client.NodeGroupTargetSize(ctx(), &protos.NodeGroupTargetSizeRequest{Id: pool})
	if err != nil {
		e.t.Fatalf("TargetSize: %v", err)
	}
	return response.GetTargetSize()
}

func (e *env) nodes(pool string) []*protos.Instance {
	e.t.Helper()
	response, err := e.client.NodeGroupNodes(ctx(), &protos.NodeGroupNodesRequest{Id: pool})
	if err != nil {
		e.t.Fatalf("Nodes: %v", err)
	}
	return response.GetInstances()
}

func wantCode(t *testing.T, err error, code codes.Code) {
	t.Helper()
	if status.Code(err) != code {
		t.Fatalf("code %s, expected %s: %v", status.Code(err), code, err)
	}
}

func wantEqual[T comparable](t *testing.T, got, want T, what string) {
	t.Helper()
	if got != want {
		t.Fatalf("%s: %v, expected %v", what, got, want)
	}
}

func TestNodeGroupsFromConfig(t *testing.T) {
	e := newEnv(t)
	response, err := e.client.NodeGroups(ctx(), &protos.NodeGroupsRequest{})
	if err != nil {
		t.Fatal(err)
	}
	wantEqual(t, len(response.GetNodeGroups()), 2, "pool count")
	first := response.GetNodeGroups()[0]
	wantEqual(t, first.GetId(), "gpu-shared", "name")
	wantEqual(t, first.GetMinSize(), 0, "minimum")
	wantEqual(t, first.GetMaxSize(), 3, "maximum")
}

func TestIncreaseSizeCreatesServerWithProviderID(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)

	wantEqual(t, len(e.fake.all()), 1, "servers")
	created := e.fake.all()[0]
	wantEqual(t, created.GetSpec().GetResources().GetPlatform(), "gpu-h100-sxm", "platform")
	wantEqual(t, created.GetSpec().GetResources().GetPreset(), "1gpu-16vcpu-200gb", "preset")
	wantEqual(t, created.GetSpec().GetBootDisk().GetManagedDisk().GetSpec().GetSourceImageId(), "image-example", "image")
	wantEqual(t, created.GetMetadata().GetParentId(), "project-example", "project")
	wantEqual(t, e.target("gpu-shared"), 1, "target")
	nodes := e.nodes("gpu-shared")
	wantEqual(t, len(nodes), 1, "instances")
	wantEqual(t, nodes[0].GetId(), "nebius://"+created.GetMetadata().GetId(), "providerID")
	wantEqual(t, nodes[0].GetStatus().GetInstanceState(), protos.InstanceStatus_instanceCreating, "state")

	e.refresh()
	configured := e.fake.all()[0]
	wantEqual(t, configured.GetSpec().GetStopped(), false, "stopped")
	if !strings.Contains(configured.GetSpec().GetCloudInitUserData(), "provider-id: nebius://"+created.GetMetadata().GetId()+"\n") {
		t.Fatal("node configuration lacks the server providerID")
	}

	e.fake.boot()
	e.refresh()
	wantEqual(t, e.nodes("gpu-shared")[0].GetStatus().GetInstanceState(), protos.InstanceStatus_instanceRunning, "state")
	wantEqual(t, e.fake.count("Update"), 1, "updates")
}

func TestIncreaseSizeLimits(t *testing.T) {
	e := newEnv(t)
	wantCode(t, e.increase("gpu-shared", 4), codes.InvalidArgument)
	wantCode(t, e.increase("gpu-shared", 0), codes.InvalidArgument)
	wantCode(t, e.increase("gpu-shared", -1), codes.InvalidArgument)
	wantCode(t, e.increase("unknown", 1), codes.NotFound)
	wantEqual(t, e.fake.count("Create"), 0, "Create calls")
	e.mustIncrease("gpu-shared", 3)
	wantCode(t, e.increase("gpu-shared", 1), codes.InvalidArgument)
	wantEqual(t, len(e.fake.all()), 3, "servers")
	wantEqual(t, e.target("gpu-shared"), 3, "target with pagination")
	wantEqual(t, e.target("gpu-large"), 0, "target of the other pool")
}

func TestForeignServersAreInvisible(t *testing.T) {
	e := newEnv(t)
	system := e.fake.add("system-0", nil, computepb.InstanceStatus_RUNNING)
	foreign := e.fake.add("other", map[string]string{"ai-platform-cluster": "other", "ai-platform-pool": "gpu-shared"}, computepb.InstanceStatus_RUNNING)
	e.refresh()
	wantEqual(t, e.target("gpu-shared"), 0, "target")
	for _, id := range []string{system, foreign} {
		wantCode(t, e.remove("gpu-shared", "nebius://"+id), codes.InvalidArgument)
	}
	wantEqual(t, e.fake.count("Delete"), 0, "Delete calls")
}

func TestNodeGroupForNode(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-large", 1)
	id := e.nodes("gpu-large")[0].GetId()
	group := func(providerID string) string {
		response, err := e.client.NodeGroupForNode(ctx(), &protos.NodeGroupForNodeRequest{Node: &protos.ExternalGrpcNode{ProviderID: providerID}})
		if err != nil {
			t.Fatal(err)
		}
		return response.GetNodeGroup().GetId()
	}
	wantEqual(t, group(id), "gpu-large", "pool")
	wantEqual(t, group("nebius://computeinstance-system"), "", "system node")
	wantEqual(t, group(""), "", "node without providerID")
	e.restart()
	wantEqual(t, group(id), "gpu-large", "pool after restart")
}

func TestDeleteNodesDeletesExactlyRequested(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 3)
	e.mustIncrease("gpu-large", 1)
	e.refresh()
	e.fake.boot()
	e.refresh()
	nodes := e.nodes("gpu-shared")
	victim := nodes[1].GetId()
	other := e.nodes("gpu-large")[0].GetId()

	wantCode(t, e.remove("gpu-shared", victim, other), codes.InvalidArgument)
	wantEqual(t, e.fake.count("Delete"), 0, "no deletion when a foreign node is present")

	if err := e.remove("gpu-shared", victim); err != nil {
		t.Fatal(err)
	}
	wantEqual(t, strings.Join(e.fake.deleted, ","), strings.TrimPrefix(victim, "nebius://"), "deleted")
	wantEqual(t, e.target("gpu-shared"), 2, "target")
	if err := e.remove("gpu-shared", victim); err != nil {
		t.Fatalf("repeated deletion: %v", err)
	}
	wantEqual(t, e.fake.count("Delete"), 1, "Delete calls")
}

func TestDeleteNodesRespectsMinSize(t *testing.T) {
	e := newEnv(t)
	e.cfg.Pools[0].MinSize = 1
	e.restart()
	e.mustIncrease("gpu-shared", 1)
	e.refresh()
	e.fake.boot()
	e.refresh()
	wantCode(t, e.remove("gpu-shared", e.nodes("gpu-shared")[0].GetId()), codes.FailedPrecondition)
	wantEqual(t, e.fake.count("Delete"), 0, "Delete calls")
}

func checkOutOfResources(e *env, delta int32) {
	t := e.t
	t.Helper()
	wantEqual(t, e.target("gpu-shared"), delta, "target before decrease")
	nodes := e.nodes("gpu-shared")
	wantEqual(t, len(nodes), int(delta), "instances")
	for _, node := range nodes {
		wantEqual(t, node.GetStatus().GetInstanceState(), protos.InstanceStatus_instanceCreating, "state")
		wantEqual(t, node.GetStatus().GetErrorInfo().GetErrorCode(), "OutOfResources", "error code")
		// 1 corresponds to cloudprovider.OutOfResourcesErrorClass in Cluster Autoscaler.
		wantEqual(t, node.GetStatus().GetErrorInfo().GetInstanceErrorClass(), 1, "error class")
	}
}

func TestOutOfResourcesThenDecreaseTarget(t *testing.T) {
	cases := map[string]func(f *fakeNebius){
		"request error":   func(f *fakeNebius) { f.createErr = noResources().Err() },
		"quota exceeded":  func(f *fakeNebius) { f.createErr = quotaExceeded().Err() },
		"operation error": func(f *fakeNebius) { f.createOpFail = opFailure(noResources()) },
		"start error":     func(f *fakeNebius) { f.updateOpFail = opFailure(noResources()) },
	}
	for name, arrange := range cases {
		t.Run(name, func(t *testing.T) {
			e := newEnv(t)
			e.fake.with(func() { arrange(e.fake) })
			e.mustIncrease("gpu-shared", 2)
			e.refresh()
			e.refresh()
			checkOutOfResources(e, 2)
			creates := e.fake.count("Create")
			if creates > 2 {
				t.Fatalf("lack of capacity is not retried: %d Create calls", creates)
			}

			wantCode(t, e.decrease(1), codes.InvalidArgument)
			wantCode(t, e.decrease(-3), codes.FailedPrecondition)
			if err := e.decrease(-1); err != nil {
				t.Fatal(err)
			}
			wantEqual(t, e.target("gpu-shared"), 1, "target after decrease")
			// Cluster Autoscaler removes a failed instance through DeleteNodes.
			if err := e.remove("gpu-shared", e.nodes("gpu-shared")[0].GetId()); err != nil {
				t.Fatal(err)
			}
			e.refresh()
			wantEqual(t, e.target("gpu-shared"), 0, "target after deletion")
			wantEqual(t, len(e.fake.all()), 0, "servers")
		})
	}
}

func TestDecreaseTargetKeepsExistingServers(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)
	wantCode(t, e.decrease(-1), codes.FailedPrecondition)
	e.refresh()
	e.fake.boot()
	e.refresh()
	wantCode(t, e.decrease(-1), codes.FailedPrecondition)
	wantEqual(t, e.fake.count("Delete"), 0, "Delete calls")
}

func TestAPIUnavailableThreeAttempts(t *testing.T) {
	e := newEnv(t)
	e.fake.with(func() { e.fake.down = true })
	_, err := e.client.Refresh(ctx(), &protos.RefreshRequest{})
	wantCode(t, err, codes.Unavailable)
	wantEqual(t, e.fake.count("List"), 3, "List attempts")
	wantCode(t, e.increase("gpu-shared", 1), codes.Unavailable)

	e.fake.with(func() { e.fake.down = false; e.fake.createErr = status.Error(codes.Unavailable, "fake: down") })
	wantCode(t, e.increase("gpu-shared", 1), codes.Unavailable)
	wantEqual(t, e.fake.count("Create"), 3, "Create attempts")
	keys := e.fake.createKeys
	if keys[0] == "" || keys[0] != keys[1] || keys[1] != keys[2] {
		t.Fatal("retries of one request must share the idempotency key")
	}
}

func TestLostResponseCreatesNoDuplicate(t *testing.T) {
	e := newEnv(t)
	e.fake.with(func() { e.fake.loseResponses = 1 })
	e.mustIncrease("gpu-shared", 1)
	wantEqual(t, e.fake.count("Create"), 2, "Create calls")
	wantEqual(t, len(e.fake.all()), 1, "servers")
	wantEqual(t, e.target("gpu-shared"), 1, "target")
}

func TestRestartDuringCreation(t *testing.T) {
	e := newEnv(t)
	e.fake.with(func() { e.fake.pendingOps = true })
	e.mustIncrease("gpu-shared", 1)
	e.restart()
	e.refresh()
	wantEqual(t, e.target("gpu-shared"), 1, "target after restart")
	wantEqual(t, len(e.fake.all()), 1, "servers")
	wantEqual(t, e.fake.all()[0].GetSpec().GetStopped(), false, "configuration finished")
}

func TestRepeatedRequestAfterRestartAdoptsUnlistedServer(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)
	id := e.fake.all()[0].GetMetadata().GetId()
	// The API list does not show the just created server yet.
	e.fake.with(func() { e.fake.hidden[id] = true })
	e.restart()
	e.mustIncrease("gpu-shared", 1)
	wantEqual(t, len(e.fake.all()), 1, "servers")
	wantEqual(t, e.target("gpu-shared"), 1, "target")
}

func TestCreateUsesSecurityGroups(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)
	check := func(when string) {
		var ids []string
		for _, group := range e.fake.all()[0].GetSpec().GetNetworkInterfaces()[0].GetSecurityGroups() {
			ids = append(ids, group.GetId())
		}
		wantEqual(t, strings.Join(ids, ","), "sg-nodes-example,sg-extra-example", "security groups "+when)
	}
	check("in Create")
	e.refresh()
	check("after Update")
}

func TestCreateAttachesFilesystems(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)
	e.mustIncrease("gpu-large", 1)
	check := func(when string) {
		servers := e.fake.all()
		wantEqual(t, len(servers), 2, "servers")
		for _, instance := range servers {
			var got []string
			for _, fs := range instance.GetSpec().GetFilesystems() {
				got = append(got, fmt.Sprintf("%s=%s:%s", fs.GetMountTag(), fs.GetExistingFilesystem().GetId(), fs.GetAttachMode()))
			}
			wantEqual(t, strings.Join(got, ","), "weights=computefilesystem-weights:READ_WRITE,extra=computefilesystem-extra:READ_WRITE",
				"filesystems "+instance.GetMetadata().GetName()+" "+when)
		}
	}
	check("in Create")
	e.refresh()
	wantEqual(t, e.fake.count("Update"), 2, "updates")
	check("after Update")
}

func TestNameTakenByForeignServerIsSkipped(t *testing.T) {
	e := newEnv(t)
	foreign := e.fake.add("test-gpu-shared-0", nil, computepb.InstanceStatus_RUNNING)
	e.mustIncrease("gpu-shared", 1)
	e.mustIncrease("gpu-shared", 1)
	wantEqual(t, e.target("gpu-shared"), 2, "target")
	names := []string{}
	for _, instance := range e.fake.all() {
		names = append(names, instance.GetMetadata().GetName())
	}
	wantEqual(t, strings.Join(names, ","), "test-gpu-shared-0,test-gpu-shared-1,test-gpu-shared-2", "names")
	wantCode(t, e.remove("gpu-shared", "nebius://"+foreign), codes.InvalidArgument)
}

func TestManyForeignNamesDoNotStopGrowth(t *testing.T) {
	e := newEnv(t)
	for slot := range 5 {
		e.fake.add(fmt.Sprintf("test-gpu-shared-%d", slot), nil, computepb.InstanceStatus_RUNNING)
	}
	// One call is limited in attempts, but taken names are remembered.
	wantCode(t, e.increase("gpu-shared", 1), codes.FailedPrecondition)
	e.mustIncrease("gpu-shared", 1)
	wantEqual(t, e.target("gpu-shared"), 1, "target")
}

func TestServerOfRemovedPoolIsReported(t *testing.T) {
	e := newEnv(t)
	e.fake.add("test-gpu-old-0", map[string]string{"ai-platform-cluster": "test", "ai-platform-pool": "gpu-old"}, computepb.InstanceStatus_RUNNING)
	e.refresh()
	e.refresh()
	wantEqual(t, strings.Count(e.logs.String(), `"server":"test-gpu-old-0","pool":"gpu-old"`), 1, "warnings")
	wantEqual(t, e.fake.count("Delete"), 0, "Delete calls")
}

func TestOptionsSetProvisionTimeout(t *testing.T) {
	e := newEnv(t)
	response, err := e.client.NodeGroupGetOptions(ctx(), &protos.NodeGroupAutoscalingOptionsRequest{
		Id: "gpu-shared",
		Defaults: &protos.NodeGroupAutoscalingOptions{
			ScaleDownUtilizationThreshold: 0.5,
			ScaleDownUnneededDuration:     durationpb.New(7 * time.Minute),
			MaxNodeProvisionDuration:      durationpb.New(time.Hour),
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	options := response.GetNodeGroupAutoscalingOptions()
	wantEqual(t, options.GetMaxNodeProvisionDuration().AsDuration(), 15*time.Minute, "join time")
	wantEqual(t, options.GetScaleDownUnneededDuration().AsDuration(), 7*time.Minute, "unchanged value")
	wantEqual(t, options.GetScaleDownUtilizationThreshold(), 0.5, "unchanged threshold")
}

func TestUnjoinedServerIsDeletedOnRequest(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)
	e.refresh()
	if err := e.remove("gpu-shared", e.nodes("gpu-shared")[0].GetId()); err != nil {
		t.Fatal(err)
	}
	wantEqual(t, e.target("gpu-shared"), 0, "target")
	wantEqual(t, len(e.fake.all()), 0, "servers")
}

func TestTemplateNodeInfo(t *testing.T) {
	e := newEnv(t)
	response, err := e.client.NodeGroupTemplateNodeInfo(ctx(), &protos.NodeGroupTemplateNodeInfoRequest{Id: "gpu-shared"})
	if err != nil {
		t.Fatal(err)
	}
	node := &corev1.Node{}
	if err := node.Unmarshal(response.GetNodeBytes()); err != nil {
		t.Fatal(err)
	}
	for _, resources := range []corev1.ResourceList{node.Status.Capacity, node.Status.Allocatable} {
		gpu := resources["nvidia.com/gpu"]
		wantEqual(t, gpu.Value(), 4, "GPU shares")
		wantEqual(t, resources.Cpu().Value(), 16, "cpu")
		wantEqual(t, resources.Memory().Value(), 200<<30, "memory")
		wantEqual(t, resources.Pods().Value(), 110, "pods")
	}
	wantEqual(t, node.Labels["ai-platform/gpu-type"], "h100", "GPU label")
	wantEqual(t, node.Labels["ai-platform/pool"], "gpu-shared", "pool label")
	wantEqual(t, node.Labels["kubernetes.io/os"], "linux", "os")
	wantEqual(t, len(node.Spec.Taints), 1, "taint")
	wantEqual(t, node.Spec.Taints[0].Effect, corev1.TaintEffectNoSchedule, "effect")
	wantEqual(t, len(e.fake.all()), 0, "no servers created")
}

func TestGPULabelTypesAndCleanup(t *testing.T) {
	e := newEnv(t)
	label, err := e.client.GPULabel(ctx(), &protos.GPULabelRequest{})
	if err != nil {
		t.Fatal(err)
	}
	wantEqual(t, label.GetLabel(), "ai-platform/gpu-type", "label")
	types, err := e.client.GetAvailableGPUTypes(ctx(), &protos.GetAvailableGPUTypesRequest{})
	if err != nil {
		t.Fatal(err)
	}
	wantEqual(t, len(types.GetGpuTypes()), 2, "GPU types")
	if _, ok := types.GetGpuTypes()["h200"]; !ok {
		t.Fatal("type h200 is missing")
	}
	if _, err := e.client.Cleanup(ctx(), &protos.CleanupRequest{}); err != nil {
		t.Fatal(err)
	}
	// The adapter keeps running: Cleanup means the client stops, not the server.
	e.refresh()
}

func TestMachineConfigNotLogged(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)
	e.refresh()
	e.fake.with(func() { e.fake.updateOpFail = opFailure(noResources()) })
	e.mustIncrease("gpu-shared", 1)
	e.refresh()
	groups, err := e.client.NodeGroups(ctx(), &protos.NodeGroupsRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if e.logs.String() == "" {
		t.Fatal("the log is empty, the check proves nothing")
	}
	if strings.Contains(e.logs.String(), secretMarker) || strings.Contains(groups.String(), secretMarker) {
		t.Fatal("node configuration leaked into the log")
	}
}

func running(t *testing.T, count int32) *env {
	t.Helper()
	e := newEnv(t)
	e.mustIncrease("gpu-shared", count)
	e.refresh()
	e.fake.boot()
	e.refresh()
	return e
}

func TestPendingCreateThenNoCapacity(t *testing.T) {
	e := newEnv(t)
	e.fake.with(func() { e.fake.pendingOps, e.fake.createOpFail = true, opFailure(noResources()) })
	e.mustIncrease("gpu-shared", 1)
	wantEqual(t, e.nodes("gpu-shared")[0].GetStatus().GetErrorInfo().GetErrorCode(), "", "error before completion")
	e.fake.finish()
	e.refresh()
	checkOutOfResources(e, 1)
	if err := e.remove("gpu-shared", e.nodes("gpu-shared")[0].GetId()); err != nil {
		t.Fatal(err)
	}
	wantEqual(t, e.target("gpu-shared"), 0, "target")
}

func TestPendingStartThenNoCapacity(t *testing.T) {
	e := newEnv(t)
	e.mustIncrease("gpu-shared", 1)
	e.fake.with(func() { e.fake.pendingOps, e.fake.updateOpFail = true, opFailure(noResources()) })
	e.refresh()
	e.fake.finish()
	e.refresh()
	checkOutOfResources(e, 1)
	e.fake.with(func() { e.fake.pendingOps = false })
	if err := e.remove("gpu-shared", e.nodes("gpu-shared")[0].GetId()); err != nil {
		t.Fatal(err)
	}
	e.refresh()
	wantEqual(t, len(e.fake.all()), 0, "servers")
	wantEqual(t, e.target("gpu-shared"), 0, "target")
}

func TestPendingDelete(t *testing.T) {
	e := running(t, 1)
	victim := e.nodes("gpu-shared")[0].GetId()
	e.fake.with(func() { e.fake.pendingOps = true })
	for range 2 {
		if err := e.remove("gpu-shared", victim); err != nil {
			t.Fatal(err)
		}
		e.refresh()
	}
	wantEqual(t, e.fake.count("Delete"), 1, "Delete calls")
	wantEqual(t, e.nodes("gpu-shared")[0].GetStatus().GetInstanceState(), protos.InstanceStatus_instanceDeleting, "state")
	wantEqual(t, e.target("gpu-shared"), 0, "target")
	e.mustIncrease("gpu-shared", 1)
	wantEqual(t, len(e.fake.all()), 2, "a new server does not take the slot of the one being deleted")
	e.fake.finish()
	e.refresh()
	wantEqual(t, len(e.nodes("gpu-shared")), 1, "instances")
}

func checkDeleteRetried(e *env, victim string) {
	t := e.t
	t.Helper()
	wantEqual(t, e.target("gpu-shared"), 1, "target after a failed deletion")
	wantEqual(t, e.nodes("gpu-shared")[0].GetStatus().GetInstanceState(), protos.InstanceStatus_instanceRunning, "state")
	e.fake.with(func() { e.fake.pendingOps, e.fake.deleteOpFail = false, nil })
	if err := e.remove("gpu-shared", victim); err != nil {
		t.Fatal(err)
	}
	wantEqual(t, e.fake.count("Delete"), 2, "Delete calls")
	wantEqual(t, len(e.fake.all()), 0, "servers")
}

func diskFailure() *rpcstatus.Status {
	return &rpcstatus.Status{Code: int32(codes.FailedPrecondition), Message: "fake: disk is busy"}
}

func TestDeleteFailsImmediately(t *testing.T) {
	e := running(t, 1)
	victim := e.nodes("gpu-shared")[0].GetId()
	e.fake.with(func() { e.fake.deleteOpFail = diskFailure() })
	wantCode(t, e.remove("gpu-shared", victim), codes.Internal)
	e.refresh()
	checkDeleteRetried(e, victim)
}

func TestDeleteFailsLater(t *testing.T) {
	e := running(t, 1)
	victim := e.nodes("gpu-shared")[0].GetId()
	e.fake.with(func() { e.fake.pendingOps, e.fake.deleteOpFail = true, diskFailure() })
	if err := e.remove("gpu-shared", victim); err != nil {
		t.Fatal(err)
	}
	e.fake.finish()
	e.refresh()
	checkDeleteRetried(e, victim)
}

const validConfig = `cluster: test
gpuLabel: ai-platform/gpu-type
nebius:
  parentID: project-example
  subnetID: subnet-example
  imageID: image-example
  securityGroupIDs: [vpcsecuritygroup-example]
  filesystems: [{mountTag: weights, id: computefilesystem-example}]
pools:
  - name: gpu-shared
    minSize: 0
    maxSize: 2
    platform: gpu-h100-sxm
    preset: 1gpu-16vcpu-200gb
    bootDiskGiB: 200
    machineConfigFile: MACHINE
    gpuType: h100
    template: {cpu: "16", memory: 200Gi, gpus: 1, gpuShares: 4}
`

func TestLoadConfig(t *testing.T) {
	dir := t.TempDir()
	machine := filepath.Join(dir, "machine.yaml")
	if err := os.WriteFile(machine, []byte("provider-id: ${PROVIDER_ID}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	load := func(content string) (*provider.Config, error) {
		path := filepath.Join(dir, "config.yaml")
		if err := os.WriteFile(path, []byte(strings.ReplaceAll(content, "MACHINE", machine)), 0o600); err != nil {
			t.Fatal(err)
		}
		return provider.LoadConfig(path)
	}
	cfg, err := load(validConfig)
	if err != nil {
		t.Fatal(err)
	}
	wantEqual(t, cfg.ProvisionTimeout, 15*time.Minute, "join time")
	wantEqual(t, cfg.GPUResourceName, "nvidia.com/gpu", "GPU resource")
	wantEqual(t, cfg.Pools[0].Template.Pods, 110, "pods")

	const filesystems = "[{mountTag: weights, id: computefilesystem-example}]"
	invalid := map[string]string{
		"unknown field":           validConfig + "extra: 1\n",
		"minimum above the limit": strings.Replace(validConfig, "minSize: 0", "minSize: 3", 1),
		"no pools":                strings.Split(validConfig, "pools:")[0],
		"duplicate name":          validConfig + strings.Split(validConfig, "pools:\n")[1],
		"bad name":                strings.Replace(validConfig, "name: gpu-shared", "name: GPU_1", 1),
		"bad quantity":            strings.Replace(validConfig, "memory: 200Gi", "memory: lots", 1),
		"missing node file":       strings.Replace(validConfig, "MACHINE", "/nonexistent", 1),
		"no project":              strings.Replace(validConfig, "parentID: project-example", "parentID: \"\"", 1),
		"no security groups":      strings.Replace(validConfig, "  securityGroupIDs: [vpcsecuritygroup-example]\n", "", 1),
		"empty group list":        strings.Replace(validConfig, "[vpcsecuritygroup-example]", "[]", 1),
		"empty group":             strings.Replace(validConfig, "[vpcsecuritygroup-example]", `[""]`, 1),
		"no filesystems":          strings.Replace(validConfig, "  filesystems: "+filesystems+"\n", "", 1),
		"empty disk list":         strings.Replace(validConfig, filesystems, "[]", 1),
		"empty disk id":           strings.Replace(validConfig, "computefilesystem-example", `""`, 1),
		"empty mountTag":          strings.Replace(validConfig, "mountTag: weights", `mountTag: ""`, 1),
		"duplicate mountTag":      strings.Replace(validConfig, filesystems, "[{mountTag: weights, id: a}, {mountTag: weights, id: b}]", 1),
		"unknown disk field":      strings.Replace(validConfig, "mountTag: weights", "mountTag: weights, mode: ro", 1),
		"no shares":               strings.Replace(validConfig, "gpuShares: 4", "gpuShares: 0", 1),
	}
	for name, content := range invalid {
		if _, err := load(content); err == nil {
			t.Errorf("%s: expected an error", name)
		}
	}
	if err := os.WriteFile(machine, []byte("no placeholder "+secretMarker), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := load(validConfig); err == nil || strings.Contains(err.Error(), secretMarker) {
		t.Fatalf("configuration without ${PROVIDER_ID} must be rejected without printing its contents: %v", err)
	}
}

func TestExampleConfigLoads(t *testing.T) {
	if _, err := provider.LoadConfig("testdata/config.yaml"); err != nil {
		t.Fatal(err)
	}
}
