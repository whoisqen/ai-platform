package provider

import (
	"context"
	"maps"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
)

// NodeGroupTemplateNodeInfo describes an empty node so autoscaler can fill a pool from zero.
func (p *Provider) NodeGroupTemplateNodeInfo(_ context.Context, request *protos.NodeGroupTemplateNodeInfoRequest) (*protos.NodeGroupTemplateNodeInfoResponse, error) {
	pool, err := p.pool(request.GetId())
	if err != nil {
		return nil, err
	}
	encoded, err := templateNode(p.cfg, pool).Marshal()
	if err != nil {
		return nil, status.Errorf(codes.Internal, "node template: %v", err)
	}
	return &protos.NodeGroupTemplateNodeInfoResponse{NodeBytes: encoded}, nil
}

func templateNode(cfg *Config, pool *PoolConfig) *corev1.Node {
	name := "template-" + pool.Name
	labels := map[string]string{
		corev1.LabelOSStable:           "linux",
		corev1.LabelArchStable:         "amd64",
		corev1.LabelHostname:           name,
		corev1.LabelInstanceTypeStable: pool.Preset,
		cfg.GPULabel:                   pool.GPUType,
	}
	maps.Copy(labels, pool.Template.Labels)
	// Quantities were validated while reading the configuration.
	resources := corev1.ResourceList{
		corev1.ResourceCPU:    resource.MustParse(pool.Template.CPU),
		corev1.ResourceMemory: resource.MustParse(pool.Template.Memory),
		corev1.ResourcePods:   *resource.NewQuantity(pool.Template.Pods, resource.DecimalSI),
		corev1.ResourceName(cfg.GPUResourceName): *resource.NewQuantity(
			pool.Template.GPUs*pool.Template.GPUShares, resource.DecimalSI),
	}
	node := &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{Name: name, Labels: labels},
		Status: corev1.NodeStatus{
			Capacity:    resources,
			Allocatable: resources.DeepCopy(),
			Conditions:  []corev1.NodeCondition{{Type: corev1.NodeReady, Status: corev1.ConditionTrue}},
		},
	}
	for _, taint := range pool.Template.Taints {
		node.Spec.Taints = append(node.Spec.Taints, corev1.Taint{
			Key: taint.Key, Value: taint.Value, Effect: corev1.TaintEffect(taint.Effect),
		})
	}
	return node
}
