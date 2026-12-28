package provider_test

import (
	"context"
	"fmt"
	"net"
	"slices"
	"sort"
	"strconv"
	"sync"
	"testing"

	commonpb "github.com/nebius/gosdk/proto/nebius/common/v1"
	computepb "github.com/nebius/gosdk/proto/nebius/compute/v1"
	rpcstatus "google.golang.org/genproto/googleapis/rpc/status"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/anypb"
	"google.golang.org/protobuf/types/known/timestamppb"
)

// fakeNebius imitates InstanceService and OperationService; real Nebius behaviour is not verified.
type fakeNebius struct {
	computepb.UnimplementedInstanceServiceServer
	mu sync.Mutex

	instances map[string]*computepb.Instance
	hidden    map[string]bool
	ops       map[string]*commonpb.Operation
	byKey     map[string]*commonpb.Operation
	seq       int
	address   string

	calls      map[string]int
	createKeys []string
	deleted    []string

	down          bool
	createErr     error
	createOpFail  *rpcstatus.Status
	updateOpFail  *rpcstatus.Status
	loseResponses int
	deleteOpFail  *rpcstatus.Status
	pendingOps    bool
	results       map[string]*rpcstatus.Status
}

type fakeOperations struct {
	commonpb.UnimplementedOperationServiceServer
	f *fakeNebius
}

func startFake(t *testing.T) *fakeNebius {
	t.Helper()
	f := &fakeNebius{
		instances: map[string]*computepb.Instance{},
		hidden:    map[string]bool{},
		ops:       map[string]*commonpb.Operation{},
		byKey:     map[string]*commonpb.Operation{},
		calls:     map[string]int{},
		results:   map[string]*rpcstatus.Status{},
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := grpc.NewServer()
	computepb.RegisterInstanceServiceServer(server, f)
	commonpb.RegisterOperationServiceServer(server, &fakeOperations{f: f})
	go func() { _ = server.Serve(listener) }()
	t.Cleanup(server.Stop)
	f.address = listener.Addr().String()
	return f
}

func serviceError(code codes.Code, detail *commonpb.ServiceError) *status.Status {
	st, err := status.New(code, "fake: "+detail.GetCode()).WithDetails(detail)
	if err != nil {
		panic(err)
	}
	return st
}

func noResources() *status.Status {
	return serviceError(codes.ResourceExhausted, &commonpb.ServiceError{
		Service: "compute", Code: "NotEnoughResources",
		Details: &commonpb.ServiceError_NotEnoughResources{NotEnoughResources: &commonpb.NotEnoughResources{
			Violations: []*commonpb.NotEnoughResources_Violation{{ResourceType: "gpu", Message: "no capacity"}},
		}},
	})
}

func quotaExceeded() *status.Status {
	return serviceError(codes.ResourceExhausted, &commonpb.ServiceError{
		Service: "compute", Code: "QuotaFailure",
		Details: &commonpb.ServiceError_QuotaFailure{QuotaFailure: &commonpb.QuotaFailure{}},
	})
}

func (f *fakeNebius) enter(method string) error {
	f.calls[method]++
	if f.down {
		return status.Error(codes.Unavailable, "fake: down")
	}
	return nil
}

func (f *fakeNebius) newOp(resourceID string, failure *rpcstatus.Status) *commonpb.Operation {
	f.seq++
	op := &commonpb.Operation{Id: "op-" + strconv.Itoa(f.seq), ResourceId: resourceID, CreatedAt: timestamppb.Now()}
	result := failure
	if result == nil {
		result = &rpcstatus.Status{Code: int32(codes.OK)}
	}
	if f.pendingOps {
		f.results[op.Id] = result
	} else {
		op.Status = result
	}
	f.ops[op.Id] = op
	return op
}

// finish completes pending operations the way OperationService will later show them.
func (f *fakeNebius) finish() {
	f.mu.Lock()
	defer f.mu.Unlock()
	for id, result := range f.results {
		op := proto.Clone(f.ops[id]).(*commonpb.Operation)
		op.Status = result
		f.ops[id] = op
		instance := f.instances[op.GetResourceId()]
		if instance.GetStatus().GetState() == computepb.InstanceStatus_DELETING {
			if result.GetCode() == int32(codes.OK) {
				delete(f.instances, op.GetResourceId())
			} else {
				instance.Status.State = computepb.InstanceStatus_RUNNING
			}
		}
	}
	clear(f.results)
}

func (f *fakeNebius) byName(name string) *computepb.Instance {
	for _, instance := range f.instances {
		if instance.GetMetadata().GetName() == name {
			return instance
		}
	}
	return nil
}

func (f *fakeNebius) Create(ctx context.Context, request *computepb.CreateInstanceRequest) (*commonpb.Operation, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	md, _ := metadata.FromIncomingContext(ctx)
	key := ""
	if values := md.Get("x-idempotency-key"); len(values) > 0 {
		key = values[0]
	}
	f.createKeys = append(f.createKeys, key)
	if err := f.enter("Create"); err != nil {
		return nil, err
	}
	if f.createErr != nil {
		return nil, f.createErr
	}
	if op, ok := f.byKey[key]; ok {
		return op, nil
	}
	if f.byName(request.GetMetadata().GetName()) != nil {
		return nil, serviceError(codes.AlreadyExists, &commonpb.ServiceError{
			Service: "compute", Code: "ResourceAlreadyExists",
			Details: &commonpb.ServiceError_ResourceAlreadyExists{ResourceAlreadyExists: &commonpb.ResourceAlreadyExists{}},
		}).Err()
	}
	f.seq++
	id := "computeinstance-" + strconv.Itoa(f.seq)
	if f.createOpFail != nil {
		return f.newOp(id, f.createOpFail), nil
	}
	metadataCopy := proto.Clone(request.GetMetadata()).(*commonpb.ResourceMetadata)
	metadataCopy.Id = id
	metadataCopy.ResourceVersion = 1
	state := computepb.InstanceStatus_CREATING
	if request.GetSpec().GetStopped() {
		state = computepb.InstanceStatus_STOPPED
	}
	f.instances[id] = &computepb.Instance{
		Metadata: metadataCopy,
		Spec:     proto.Clone(request.GetSpec()).(*computepb.InstanceSpec),
		Status:   &computepb.InstanceStatus{State: state},
	}
	op := f.newOp(id, nil)
	f.byKey[key] = op
	if f.loseResponses > 0 {
		f.loseResponses--
		return nil, status.Error(codes.Unavailable, "fake: response lost")
	}
	return op, nil
}

func (f *fakeNebius) List(_ context.Context, request *computepb.ListInstancesRequest) (*computepb.ListInstancesResponse, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.enter("List"); err != nil {
		return nil, err
	}
	var ids []string
	for id := range f.instances {
		if !f.hidden[id] {
			ids = append(ids, id)
		}
	}
	sort.Strings(ids)
	start, _ := strconv.Atoi(request.GetPageToken())
	response := &computepb.ListInstancesResponse{}
	// A page of two servers forces the client to read all pages.
	for i := start; i < len(ids) && i < start+2; i++ {
		response.Items = append(response.Items, proto.Clone(f.instances[ids[i]]).(*computepb.Instance))
	}
	if start+2 < len(ids) {
		response.NextPageToken = strconv.Itoa(start + 2)
	}
	return response, nil
}

func (f *fakeNebius) GetByName(_ context.Context, request *commonpb.GetByNameRequest) (*computepb.Instance, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.enter("GetByName"); err != nil {
		return nil, err
	}
	if instance := f.byName(request.GetName()); instance != nil {
		return proto.Clone(instance).(*computepb.Instance), nil
	}
	return nil, status.Error(codes.NotFound, "fake: not found")
}

func (f *fakeNebius) Update(_ context.Context, request *computepb.UpdateInstanceRequest) (*commonpb.Operation, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.enter("Update"); err != nil {
		return nil, err
	}
	id := request.GetMetadata().GetId()
	instance, ok := f.instances[id]
	if !ok {
		return nil, status.Error(codes.NotFound, "fake: not found")
	}
	if f.updateOpFail != nil {
		return f.newOp(id, f.updateOpFail), nil
	}
	instance.Metadata = proto.Clone(request.GetMetadata()).(*commonpb.ResourceMetadata)
	instance.Spec = proto.Clone(request.GetSpec()).(*computepb.InstanceSpec)
	if !instance.Spec.GetStopped() {
		instance.Status.State = computepb.InstanceStatus_STARTING
	}
	return f.newOp(id, nil), nil
}

func (f *fakeNebius) Delete(_ context.Context, request *computepb.DeleteInstanceRequest) (*commonpb.Operation, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.enter("Delete"); err != nil {
		return nil, err
	}
	if _, ok := f.instances[request.GetId()]; !ok {
		return nil, status.Error(codes.NotFound, "fake: not found")
	}
	f.deleted = append(f.deleted, request.GetId())
	switch {
	case f.pendingOps:
		f.instances[request.GetId()].Status.State = computepb.InstanceStatus_DELETING
	case f.deleteOpFail == nil:
		delete(f.instances, request.GetId())
	}
	return f.newOp(request.GetId(), f.deleteOpFail), nil
}

func (s *fakeOperations) Get(_ context.Context, request *commonpb.GetOperationRequest) (*commonpb.Operation, error) {
	s.f.mu.Lock()
	defer s.f.mu.Unlock()
	if op, ok := s.f.ops[request.GetId()]; ok {
		return op, nil
	}
	return nil, status.Error(codes.NotFound, "fake: no operation")
}

func opFailure(st *status.Status) *rpcstatus.Status {
	p := st.Proto()
	return &rpcstatus.Status{Code: p.GetCode(), Message: p.GetMessage(), Details: append([]*anypb.Any(nil), p.GetDetails()...)}
}

func (f *fakeNebius) with(change func()) {
	f.mu.Lock()
	defer f.mu.Unlock()
	change()
}

func (f *fakeNebius) count(method string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.calls[method]
}

func (f *fakeNebius) all() []*computepb.Instance {
	f.mu.Lock()
	defer f.mu.Unlock()
	var result []*computepb.Instance
	for _, instance := range f.instances {
		result = append(result, proto.Clone(instance).(*computepb.Instance))
	}
	slices.SortFunc(result, func(a, b *computepb.Instance) int {
		return slices.Compare([]string{a.GetMetadata().GetName()}, []string{b.GetMetadata().GetName()})
	})
	return result
}

func (f *fakeNebius) boot() {
	f.with(func() {
		for _, instance := range f.instances {
			if !instance.Spec.GetStopped() {
				instance.Status.State = computepb.InstanceStatus_RUNNING
			}
		}
	})
}

func (f *fakeNebius) add(name string, labels map[string]string, state computepb.InstanceStatus_InstanceState) string {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.seq++
	id := fmt.Sprintf("computeinstance-ext-%d", f.seq)
	f.instances[id] = &computepb.Instance{
		Metadata: &commonpb.ResourceMetadata{Id: id, Name: name, Labels: labels},
		Spec:     &computepb.InstanceSpec{},
		Status:   &computepb.InstanceStatus{State: state},
	}
	return id
}
