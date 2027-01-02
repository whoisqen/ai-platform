package provider

import (
	"context"
	"log/slog"
	"time"

	"github.com/nebius/gosdk/operations"
	commonpb "github.com/nebius/gosdk/proto/nebius/common/v1"
	computepb "github.com/nebius/gosdk/proto/nebius/compute/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/anypb"
	"google.golang.org/protobuf/types/known/durationpb"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
)

// InstanceAPI is a subset of the instance service from the Nebius SDK.
type InstanceAPI interface {
	List(context.Context, *computepb.ListInstancesRequest, ...grpc.CallOption) (*computepb.ListInstancesResponse, error)
	GetByName(context.Context, *commonpb.GetByNameRequest, ...grpc.CallOption) (*computepb.Instance, error)
	Create(context.Context, *computepb.CreateInstanceRequest, ...grpc.CallOption) (operations.Operation, error)
	Update(context.Context, *computepb.UpdateInstanceRequest, ...grpc.CallOption) (operations.Operation, error)
	Delete(context.Context, *computepb.DeleteInstanceRequest, ...grpc.CallOption) (operations.Operation, error)
}

// Provider implements CloudProvider from externalgrpc.
type Provider struct {
	protos.UnimplementedCloudProviderServer
	state
}

// Option changes Provider parameters.
type Option func(*Provider)

// WithLogger sets the logger.
func WithLogger(log *slog.Logger) Option { return func(p *Provider) { p.log = log } }

// WithRetry sets the first pause between attempts and the timeout of a single attempt.
func WithRetry(backoff, perAttempt time.Duration) Option {
	return func(p *Provider) { p.backoff, p.perAttempt = backoff, perAttempt }
}

// New creates a Provider.
func New(cfg *Config, api InstanceAPI, options ...Option) *Provider {
	p := &Provider{state: newState(cfg, api)}
	for _, option := range options {
		option(p)
	}
	return p
}

func (p *Provider) pool(id string) (*PoolConfig, error) {
	for i := range p.cfg.Pools {
		if p.cfg.Pools[i].Name == id {
			return &p.cfg.Pools[i], nil
		}
	}
	return nil, status.Errorf(codes.NotFound, "pool %q is not defined", id)
}

func nodeGroup(pool *PoolConfig) *protos.NodeGroup {
	return &protos.NodeGroup{Id: pool.Name, MinSize: int32(pool.MinSize), MaxSize: int32(pool.MaxSize), Debug: pool.Name}
}

// NodeGroups returns the pools from the configuration.
func (p *Provider) NodeGroups(context.Context, *protos.NodeGroupsRequest) (*protos.NodeGroupsResponse, error) {
	response := &protos.NodeGroupsResponse{}
	for i := range p.cfg.Pools {
		response.NodeGroups = append(response.NodeGroups, nodeGroup(&p.cfg.Pools[i]))
	}
	return response, nil
}

// NodeGroupForNode finds the pool by providerID; foreign nodes get an empty group.
func (p *Provider) NodeGroupForNode(ctx context.Context, request *protos.NodeGroupForNodeRequest) (*protos.NodeGroupForNodeResponse, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := p.ensureLoaded(ctx); err != nil {
		return nil, err
	}
	response := &protos.NodeGroupForNodeResponse{NodeGroup: &protos.NodeGroup{}}
	if found, ok := p.find(request.GetNode().GetProviderID()); ok {
		pool, err := p.pool(found.pool)
		if err != nil {
			return nil, err
		}
		response.NodeGroup = nodeGroup(pool)
	}
	return response, nil
}

// GPULabel returns the name of the GPU node label.
func (p *Provider) GPULabel(context.Context, *protos.GPULabelRequest) (*protos.GPULabelResponse, error) {
	return &protos.GPULabelResponse{Label: p.cfg.GPULabel}, nil
}

// GetAvailableGPUTypes returns the GPU types from the configuration.
func (p *Provider) GetAvailableGPUTypes(context.Context, *protos.GetAvailableGPUTypesRequest) (*protos.GetAvailableGPUTypesResponse, error) {
	types := map[string]*anypb.Any{}
	for i := range p.cfg.Pools {
		types[p.cfg.Pools[i].GPUType] = &anypb.Any{}
	}
	return &protos.GetAvailableGPUTypesResponse{GpuTypes: types}, nil
}

// Cleanup closes nothing: autoscaler calls it while stopping, and the adapter keeps running.
func (p *Provider) Cleanup(context.Context, *protos.CleanupRequest) (*protos.CleanupResponse, error) {
	return &protos.CleanupResponse{}, nil
}

// Refresh updates server state, deletes preempted servers and configures new ones.
func (p *Provider) Refresh(ctx context.Context, _ *protos.RefreshRequest) (*protos.RefreshResponse, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := p.sync(ctx); err != nil {
		return nil, err
	}
	p.removePreempted(ctx)
	p.configureAll(ctx)
	return &protos.RefreshResponse{}, nil
}

// NodeGroupTargetSize returns the server count including those being created.
func (p *Provider) NodeGroupTargetSize(ctx context.Context, request *protos.NodeGroupTargetSizeRequest) (*protos.NodeGroupTargetSizeResponse, error) {
	if _, err := p.pool(request.GetId()); err != nil {
		return nil, err
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := p.ensureLoaded(ctx); err != nil {
		return nil, err
	}
	return &protos.NodeGroupTargetSizeResponse{TargetSize: int32(p.targetSize(request.GetId()))}, nil
}

// NodeGroupNodes returns the state of every server in the pool.
func (p *Provider) NodeGroupNodes(ctx context.Context, request *protos.NodeGroupNodesRequest) (*protos.NodeGroupNodesResponse, error) {
	if _, err := p.pool(request.GetId()); err != nil {
		return nil, err
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := p.ensureLoaded(ctx); err != nil {
		return nil, err
	}
	response := &protos.NodeGroupNodesResponse{}
	for _, s := range p.servers(request.GetId()) {
		response.Instances = append(response.Instances, &protos.Instance{Id: s.providerID, Status: s.status()})
	}
	return response, nil
}

// NodeGroupIncreaseSize orders servers; lack of capacity surfaces as an instance error, not a call error.
func (p *Provider) NodeGroupIncreaseSize(ctx context.Context, request *protos.NodeGroupIncreaseSizeRequest) (*protos.NodeGroupIncreaseSizeResponse, error) {
	pool, err := p.pool(request.GetId())
	if err != nil {
		return nil, err
	}
	delta := int(request.GetDelta())
	if delta <= 0 {
		return nil, status.Error(codes.InvalidArgument, "delta must be positive")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := p.sync(ctx); err != nil {
		return nil, err
	}
	if size := p.targetSize(pool.Name); delta > pool.MaxSize-size {
		return nil, status.Errorf(codes.InvalidArgument, "pool %q: %d + %d exceeds the limit %d", pool.Name, size, delta, pool.MaxSize)
	}
	for i := range delta {
		err := p.create(ctx, pool)
		if isCapacity(err) {
			for range delta - i {
				p.fail(pool.Name, p.freeName(pool.Name), "", err)
			}
			break
		}
		if err != nil {
			return nil, apiError("Create", err)
		}
	}
	return &protos.NodeGroupIncreaseSizeResponse{}, nil
}

// NodeGroupDeleteNodes deletes exactly the given nodes.
func (p *Provider) NodeGroupDeleteNodes(ctx context.Context, request *protos.NodeGroupDeleteNodesRequest) (*protos.NodeGroupDeleteNodesResponse, error) {
	pool, err := p.pool(request.GetId())
	if err != nil {
		return nil, err
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := p.sync(ctx); err != nil {
		return nil, err
	}
	// All nodes are checked first, so a foreign node cannot leave the deletion half done.
	var victims []server
	chosen := map[string]bool{}
	for _, node := range request.GetNodes() {
		id := node.GetProviderID()
		found, ok := p.find(id)
		if !ok && p.removed[id] {
			continue
		}
		if !ok || found.pool != pool.Name {
			return nil, status.Errorf(codes.InvalidArgument, "node %q does not belong to pool %q", id, pool.Name)
		}
		if !found.deleting && !chosen[found.name] {
			chosen[found.name] = true
			victims = append(victims, found)
		}
	}
	healthy, leaving, running := 0, 0, false
	for _, s := range p.servers(pool.Name) {
		if !s.deleting && s.failure == nil {
			healthy++
		}
	}
	for _, s := range victims {
		if s.failure == nil {
			leaving++
			running = running || s.instance.GetStatus().GetState() == computepb.InstanceStatus_RUNNING
		}
	}
	if running && healthy-leaving < pool.MinSize {
		return nil, status.Errorf(codes.FailedPrecondition, "pool %q cannot be smaller than %d", pool.Name, pool.MinSize)
	}
	for _, s := range victims {
		if err := p.remove(ctx, s); err != nil {
			return nil, apiError("Delete", err)
		}
	}
	return &protos.NodeGroupDeleteNodesResponse{}, nil
}

// NodeGroupDecreaseTargetSize removes only orders whose server was never created.
func (p *Provider) NodeGroupDecreaseTargetSize(ctx context.Context, request *protos.NodeGroupDecreaseTargetSizeRequest) (*protos.NodeGroupDecreaseTargetSizeResponse, error) {
	pool, err := p.pool(request.GetId())
	if err != nil {
		return nil, err
	}
	count := -int(request.GetDelta())
	if count <= 0 {
		return nil, status.Error(codes.InvalidArgument, "delta must be negative")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := p.sync(ctx); err != nil {
		return nil, err
	}
	var failed []server
	for _, s := range p.servers(pool.Name) {
		if s.failure != nil && !s.deleting {
			failed = append(failed, s)
		}
	}
	if count > len(failed) {
		return nil, status.Errorf(codes.FailedPrecondition, "pool %q: only %d failed orders", pool.Name, len(failed))
	}
	for _, s := range failed[len(failed)-count:] {
		if err := p.remove(ctx, s); err != nil {
			return nil, apiError("Delete", err)
		}
	}
	return &protos.NodeGroupDecreaseTargetSizeResponse{}, nil
}

// NodeGroupGetOptions gives autoscaler the node join time; after it autoscaler calls DeleteNodes itself.
func (p *Provider) NodeGroupGetOptions(_ context.Context, request *protos.NodeGroupAutoscalingOptionsRequest) (*protos.NodeGroupAutoscalingOptionsResponse, error) {
	if _, err := p.pool(request.GetId()); err != nil {
		return nil, err
	}
	options := &protos.NodeGroupAutoscalingOptions{}
	if request.GetDefaults() != nil {
		options = proto.Clone(request.GetDefaults()).(*protos.NodeGroupAutoscalingOptions)
	}
	options.MaxNodeProvisionDuration = durationpb.New(p.cfg.ProvisionTimeout)
	return &protos.NodeGroupAutoscalingOptionsResponse{NodeGroupAutoscalingOptions: options}, nil
}
