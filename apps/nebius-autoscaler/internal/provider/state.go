package provider

import (
	"context"
	"errors"
	"log/slog"
	"maps"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"
	"github.com/nebius/gosdk/conn"
	"github.com/nebius/gosdk/operations"
	commonpb "github.com/nebius/gosdk/proto/nebius/common/v1"
	computepb "github.com/nebius/gosdk/proto/nebius/compute/v1"
	"github.com/nebius/gosdk/serviceerror"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
)

const (
	labelCluster    = "ai-platform-cluster"
	labelPool       = "ai-platform-pool"
	labelConfigured = "ai-platform-configured"

	providerPrefix = "nebius://"

	// cloudprovider.InstanceErrorClass values from Cluster Autoscaler.
	classOutOfResources = 1
	classOther          = 99

	attempts = 3
	// How many foreign names one request skips, to fit within the call timeout.
	nameAttempts = 3
)

type pendingCreate struct {
	pool, id string
	op       operations.Operation
	since    time.Time
}

type failure struct {
	pool, providerID, code, message string
	class                           int32
}

// server combines what the API shows with what the adapter still remembers about the order.
type server struct {
	pool, name, id, providerID string
	instance                   *computepb.Instance
	failure                    *failure
	deleting                   bool
}

// state keeps only what may be lost on restart: the API is the source of truth.
type state struct {
	cfg        *Config
	api        InstanceAPI
	log        *slog.Logger
	backoff    time.Duration
	perAttempt time.Duration

	mu       sync.Mutex
	loaded   bool
	listed   map[string]*computepb.Instance
	creates  map[string]*pendingCreate
	failures map[string]*failure
	updates  map[string]operations.Operation
	deletes  map[string]operations.Operation
	removed  map[string]bool
	// Names taken by foreign servers, and pool servers missing from the configuration.
	taken, orphans map[string]bool
}

func newState(cfg *Config, api InstanceAPI) state {
	return state{
		cfg: cfg, api: api, log: slog.New(slog.DiscardHandler),
		backoff: 200 * time.Millisecond, perAttempt: 3 * time.Second,
		listed:   map[string]*computepb.Instance{},
		creates:  map[string]*pendingCreate{},
		failures: map[string]*failure{},
		updates:  map[string]operations.Operation{},
		deletes:  map[string]operations.Operation{},
		removed:  map[string]bool{},
		taken:    map[string]bool{},
		orphans:  map[string]bool{},
	}
}

func providerID(instanceID string) string { return providerPrefix + instanceID }

func serverName(cluster, pool string, slot int) string {
	return cluster + "-" + pool + "-" + strconv.Itoa(slot)
}

// call makes three attempts with a growing pause if the API is unavailable.
func call[T any](ctx context.Context, s *state, request func(context.Context) (T, error)) (T, error) {
	for attempt := 0; ; attempt++ {
		limited, cancel := context.WithTimeout(ctx, s.perAttempt)
		result, err := request(limited)
		cancel()
		if err == nil || !isTransient(err) || attempt == attempts-1 {
			return result, err
		}
		select {
		case <-ctx.Done():
			return result, err
		case <-time.After(s.backoff << attempt):
		}
	}
}

var errForeignName = status.Error(codes.FailedPrecondition, "the new server name is taken by a foreign server")

func apiError(method string, err error) error {
	if errors.Is(err, errForeignName) {
		return errForeignName
	}
	if isTransient(err) {
		return status.Errorf(codes.Unavailable, "Nebius API unavailable: %s", method)
	}
	return status.Errorf(codes.Internal, "API Nebius: %s: %s", method, status.Code(err))
}

func (s *state) ours(instance *computepb.Instance) (string, bool) {
	labels := instance.GetMetadata().GetLabels()
	pool := labels[labelPool]
	known := slices.ContainsFunc(s.cfg.Pools, func(p PoolConfig) bool { return p.Name == pool })
	return pool, known && labels[labelCluster] == s.cfg.Cluster
}

func (s *state) ensureLoaded(ctx context.Context) error {
	if s.loaded {
		return nil
	}
	return s.sync(ctx)
}

// sync checks pending operations and rereads all pages of the server list.
func (s *state) sync(ctx context.Context) error {
	s.pollOperations(ctx)
	listed := map[string]*computepb.Instance{}
	request := &computepb.ListInstancesRequest{ParentId: s.cfg.Nebius.ParentID, PageSize: 100}
	for {
		response, err := call(ctx, s, func(ctx context.Context) (*computepb.ListInstancesResponse, error) {
			return s.api.List(ctx, request)
		})
		if err != nil {
			s.log.Warn("server list unavailable", "codes", errorCodes(err))
			return apiError("List", err)
		}
		for _, instance := range response.GetItems() {
			name := instance.GetMetadata().GetName()
			switch pool, ok := s.ours(instance); {
			case ok:
				listed[name] = instance
			case instance.GetMetadata().GetLabels()[labelCluster] == s.cfg.Cluster && !s.orphans[name]:
				s.orphans[name] = true
				s.log.Warn("server of a pool missing from the configuration is ignored", "server", name, "pool", pool)
			}
		}
		if response.GetNextPageToken() == "" {
			break
		}
		request.PageToken = response.GetNextPageToken()
	}
	s.listed, s.loaded = listed, true
	s.prune()
	return nil
}

func (s *state) prune() {
	for name := range s.deletes {
		if s.listed[name] == nil {
			delete(s.deletes, name)
		}
	}
	for name, pending := range s.creates {
		done := pending.op != nil && pending.op.Done()
		// A server accepted without an operation is forgotten if the list never shows it.
		stale := pending.op == nil && time.Since(pending.since) > s.cfg.ProvisionTimeout
		if done || stale || (pending.op == nil && s.listed[name] != nil) {
			delete(s.creates, name)
		}
	}
}

// finished returns the error of a completed operation; an unavailable operation is checked later.
func (s *state) finished(ctx context.Context, op operations.Operation) (bool, error) {
	if !op.Done() {
		limited, cancel := context.WithTimeout(ctx, s.perAttempt)
		defer cancel()
		if _, err := op.Poll(limited); err != nil || !op.Done() {
			return false, nil
		}
	}
	if op.Successful() {
		return true, nil
	}
	return true, serviceerror.FromError(op.Status().Err())
}

func (s *state) pollOperations(ctx context.Context) {
	for name, pending := range s.creates {
		if pending.op == nil {
			continue
		}
		if done, err := s.finished(ctx, pending.op); done && err != nil {
			s.fail(pending.pool, name, pending.id, err)
		}
	}
	for name, op := range s.updates {
		done, err := s.finished(ctx, op)
		if !done {
			continue
		}
		delete(s.updates, name)
		switch pool, ok := s.ours(s.listed[name]); {
		case err == nil || !ok:
		case isCapacity(err):
			s.fail(pool, name, s.listed[name].GetMetadata().GetId(), err)
		default:
			s.log.Warn("server start failed", "server", name, "codes", errorCodes(err))
		}
	}
	for name, op := range s.deletes {
		if op == nil {
			continue
		}
		if done, err := s.finished(ctx, op); done && err != nil {
			s.log.Warn("server deletion failed", "server", name, "codes", errorCodes(err))
			delete(s.deletes, name)
		}
	}
}

// fail remembers a failed order until autoscaler removes it.
func (s *state) fail(pool, name, id string, err error) {
	result := &failure{pool: pool, code: "CreateFailed", message: "server was not created", class: classOther}
	if isCapacity(err) {
		result.code, result.message, result.class = "OutOfResources", "no free servers or quota", classOutOfResources
	}
	if s.listed[name] != nil {
		id = s.listed[name].GetMetadata().GetId()
	}
	result.providerID = providerID(id)
	if id == "" {
		result.providerID = providerID("failed-" + name + "-" + uuid.NewString()[:8])
	}
	s.failures[name] = result
	delete(s.creates, name)
	s.log.Warn("server order was not fulfilled", "pool", pool, "server", name, "codes", errorCodes(err))
}

func (s *state) servers(pool string) []server {
	all := map[string]*server{}
	get := func(name, serverPool string) *server {
		if all[name] == nil {
			all[name] = &server{pool: serverPool, name: name}
		}
		return all[name]
	}
	for name, instance := range s.listed {
		serverPool, _ := s.ours(instance)
		entry := get(name, serverPool)
		entry.instance, entry.id = instance, instance.GetMetadata().GetId()
		entry.providerID = providerID(entry.id)
	}
	for name, pending := range s.creates {
		entry := get(name, pending.pool)
		if entry.instance == nil {
			entry.id, entry.providerID = pending.id, providerID(pending.id)
			if pending.id == "" {
				entry.providerID = providerID("pending-" + name)
			}
		}
	}
	for name, failed := range s.failures {
		entry := get(name, failed.pool)
		entry.failure, entry.providerID = failed, failed.providerID
	}
	var result []server
	for _, name := range slices.Sorted(maps.Keys(all)) {
		entry := all[name]
		_, deleting := s.deletes[name]
		entry.deleting = deleting || entry.instance.GetStatus().GetState() == computepb.InstanceStatus_DELETING
		if pool == "" || entry.pool == pool {
			result = append(result, *entry)
		}
	}
	return result
}

func (s *state) find(id string) (server, bool) {
	for _, entry := range s.servers("") {
		if id != "" && entry.providerID == id {
			return entry, true
		}
	}
	return server{}, false
}

func (s *state) targetSize(pool string) int {
	size := 0
	for _, entry := range s.servers(pool) {
		if !entry.deleting {
			size++
		}
	}
	return size
}

func (e server) status() *protos.InstanceStatus {
	result := &protos.InstanceStatus{InstanceState: protos.InstanceStatus_instanceCreating}
	configured := e.instance.GetMetadata().GetLabels()[labelConfigured] == "true"
	switch state := e.instance.GetStatus().GetState(); {
	case e.deleting:
		result.InstanceState = protos.InstanceStatus_instanceDeleting
	case e.failure != nil:
		result.ErrorInfo = &protos.InstanceErrorInfo{
			ErrorCode: e.failure.code, ErrorMessage: e.failure.message, InstanceErrorClass: e.failure.class,
		}
	case state == computepb.InstanceStatus_RUNNING:
		result.InstanceState = protos.InstanceStatus_instanceRunning
	case state == computepb.InstanceStatus_ERROR && !configured:
		result.ErrorInfo = &protos.InstanceErrorInfo{
			ErrorCode: "CreateFailed", ErrorMessage: "server is in the error state", InstanceErrorClass: classOther,
		}
	}
	return result
}

// freeName returns the smallest free number, so a repeated request after a restart gets the same name.
func (s *state) freeName(pool string) string {
	for slot := 0; ; slot++ {
		name := serverName(s.cfg.Cluster, pool, slot)
		if s.listed[name] == nil && s.creates[name] == nil && s.failures[name] == nil && !s.taken[name] {
			return name
		}
	}
}

// create orders a server, moving to the next number if the name is taken by a foreign server.
func (s *state) create(ctx context.Context, pool *PoolConfig) error {
	var err error
	for range nameAttempts {
		name := s.freeName(pool.Name)
		if err = s.createNamed(ctx, pool, name); !errors.Is(err, errForeignName) {
			return err
		}
		s.taken[name] = true
	}
	return err
}

// createNamed orders a stopped server: its id is needed in the node configuration before the first start.
func (s *state) createNamed(ctx context.Context, pool *PoolConfig, name string) error {
	labels := map[string]string{labelCluster: s.cfg.Cluster, labelPool: pool.Name}
	request := &computepb.CreateInstanceRequest{
		Metadata: &commonpb.ResourceMetadata{ParentId: s.cfg.Nebius.ParentID, Name: name, Labels: labels},
		Spec: &computepb.InstanceSpec{
			Stopped:  true,
			Hostname: name,
			Resources: &computepb.ResourcesSpec{
				Platform: pool.Platform,
				Size:     &computepb.ResourcesSpec_Preset{Preset: pool.Preset},
			},
			NetworkInterfaces: []*computepb.NetworkInterfaceSpec{
				{Name: "eth0", SubnetId: s.cfg.Nebius.SubnetID, IpAddress: &computepb.IPAddress{}, SecurityGroups: s.securityGroups()},
			},
			BootDisk: &computepb.AttachedDiskSpec{
				AttachMode: computepb.AttachedDiskSpec_READ_WRITE,
				Type: &computepb.AttachedDiskSpec_ManagedDisk{ManagedDisk: &computepb.ManagedDisk{
					Name:   name + "-boot",
					Labels: labels,
					Spec: &computepb.DiskSpec{
						Type:   computepb.DiskSpec_NETWORK_SSD,
						Size:   &computepb.DiskSpec_SizeGibibytes{SizeGibibytes: pool.BootDiskGiB},
						Source: &computepb.DiskSpec_SourceImageId{SourceImageId: s.cfg.Nebius.ImageID},
					},
				}},
			},
			Filesystems: s.filesystems(),
		},
	}
	if pool.Preemptible {
		// FAIL keeps Nebius from restarting a preempted server; the spot price is accepted as it is.
		request.Spec.Preemptible = &computepb.PreemptibleSpec{OnPreemption: computepb.PreemptibleSpec_STOP}
		request.Spec.RecoveryPolicy = computepb.InstanceRecoveryPolicy_FAIL
		request.Spec.PricingModel = &computepb.InstanceSpec_FollowsSpotPrice{FollowsSpotPrice: &computepb.FollowsSpotPriceSpec{}}
	}
	key := conn.WithIdempotencyKey(uuid.NewString())
	op, err := call(ctx, s, func(ctx context.Context) (operations.Operation, error) {
		return s.api.Create(ctx, request, key)
	})
	if isAlreadyExists(err) {
		return s.adopt(ctx, pool.Name, name)
	}
	if err != nil {
		s.log.Warn("server creation failed", "server", name, "codes", errorCodes(err))
		return err
	}
	delete(s.deletes, name)
	delete(s.updates, name)
	if op.Done() && !op.Successful() {
		failed := serviceerror.FromError(op.Status().Err())
		if isCapacity(failed) {
			return failed
		}
		s.fail(pool.Name, name, op.ResourceID(), failed)
		return nil
	}
	s.creates[name] = &pendingCreate{pool: pool.Name, id: op.ResourceID(), op: op, since: time.Now()}
	s.log.Info("server ordered", "pool", pool.Name, "server", name)
	return nil
}

func (s *state) securityGroups() []*computepb.SecurityGroup {
	groups := make([]*computepb.SecurityGroup, 0, len(s.cfg.Nebius.SecurityGroupIDs))
	for _, id := range s.cfg.Nebius.SecurityGroupIDs {
		groups = append(groups, &computepb.SecurityGroup{Id: id})
	}
	return groups
}

func (s *state) filesystems() []*computepb.AttachedFilesystemSpec {
	result := make([]*computepb.AttachedFilesystemSpec, 0, len(s.cfg.Nebius.Filesystems))
	for _, fs := range s.cfg.Nebius.Filesystems {
		result = append(result, &computepb.AttachedFilesystemSpec{
			AttachMode: computepb.AttachedFilesystemSpec_READ_WRITE,
			MountTag:   fs.MountTag,
			Type: &computepb.AttachedFilesystemSpec_ExistingFilesystem{
				ExistingFilesystem: &computepb.ExistingFilesystem{Id: fs.ID},
			},
		})
	}
	return result
}

// adopt accepts a server with the same name only if it belongs to this pool.
func (s *state) adopt(ctx context.Context, pool, name string) error {
	instance, err := call(ctx, s, func(ctx context.Context) (*computepb.Instance, error) {
		return s.api.GetByName(ctx, &commonpb.GetByNameRequest{ParentId: s.cfg.Nebius.ParentID, Name: name})
	})
	if err != nil {
		return err
	}
	if found, ok := s.ours(instance); !ok || found != pool {
		s.log.Warn("server name is taken by a foreign server", "server", name)
		return errForeignName
	}
	s.creates[name] = &pendingCreate{pool: pool, id: instance.GetMetadata().GetId(), since: time.Now()}
	return nil
}

func (s *state) configureAll(ctx context.Context) {
	for _, entry := range s.servers("") {
		instance := entry.instance
		if entry.deleting || entry.failure != nil || s.updates[entry.name] != nil ||
			!instance.GetSpec().GetStopped() || instance.GetStatus().GetReconciling() ||
			instance.GetStatus().GetState() != computepb.InstanceStatus_STOPPED ||
			instance.GetMetadata().GetLabels()[labelConfigured] == "true" {
			continue
		}
		s.configure(ctx, entry)
	}
}

// removePreempted deletes stopped temporary servers: they give no capacity, and their disks are still billed.
func (s *state) removePreempted(ctx context.Context) {
	for _, entry := range s.servers("") {
		instance := entry.instance
		if entry.deleting || entry.failure != nil || s.updates[entry.name] != nil ||
			instance.GetSpec().GetPreemptible() == nil || instance.GetStatus().GetReconciling() ||
			instance.GetStatus().GetState() != computepb.InstanceStatus_STOPPED ||
			instance.GetMetadata().GetLabels()[labelConfigured] != "true" {
			continue
		}
		s.log.Info("server was preempted", "pool", entry.pool, "server", entry.name)
		// A failed deletion is logged by remove and repeated on the next Refresh.
		_ = s.remove(ctx, entry)
	}
}

// configure passes the configuration with providerID and starts the server in one update.
func (s *state) configure(ctx context.Context, entry server) {
	index := slices.IndexFunc(s.cfg.Pools, func(p PoolConfig) bool { return p.Name == entry.pool })
	userData, err := s.cfg.Pools[index].machineConfig(entry.id, entry.name)
	if err != nil {
		s.log.Error("node configuration is unusable", "pool", entry.pool, "error", err.Error())
		return
	}
	request := &computepb.UpdateInstanceRequest{
		Metadata: proto.Clone(entry.instance.GetMetadata()).(*commonpb.ResourceMetadata),
		Spec:     proto.Clone(entry.instance.GetSpec()).(*computepb.InstanceSpec),
	}
	request.Metadata.Labels = maps.Clone(request.Metadata.Labels)
	request.Metadata.Labels[labelConfigured] = "true"
	request.Spec.CloudInitUserData = userData
	request.Spec.Stopped = false
	key := conn.WithIdempotencyKey(uuid.NewString())
	op, err := call(ctx, s, func(ctx context.Context) (operations.Operation, error) {
		return s.api.Update(ctx, request, key)
	})
	if err == nil && op.Done() && !op.Successful() {
		err = serviceerror.FromError(op.Status().Err())
	}
	switch {
	case isCapacity(err):
		s.fail(entry.pool, entry.name, entry.id, err)
	case err != nil:
		s.log.Warn("server start failed", "server", entry.name, "codes", errorCodes(err))
	case !op.Done():
		s.updates[entry.name] = op
	}
}

// remove deletes the server if it exists and forgets the order.
func (s *state) remove(ctx context.Context, entry server) error {
	id := entry.id
	if id != "" {
		request := &computepb.DeleteInstanceRequest{Id: id}
		key := conn.WithIdempotencyKey(uuid.NewString())
		op, err := call(ctx, s, func(ctx context.Context) (operations.Operation, error) {
			return s.api.Delete(ctx, request, key)
		})
		// An operation may fail immediately: then the server remains.
		if err == nil && op.Done() && !op.Successful() {
			err = serviceerror.FromError(op.Status().Err())
		}
		if err != nil && !isNotFound(err) {
			s.log.Warn("server deletion failed", "server", entry.name, "codes", errorCodes(err))
			return err
		}
		if s.listed[entry.name] != nil {
			if err != nil || op.Done() {
				op = nil
			}
			s.deletes[entry.name] = op
		}
		s.log.Info("server is being deleted", "pool", entry.pool, "server", entry.name)
	}
	delete(s.failures, entry.name)
	delete(s.creates, entry.name)
	delete(s.updates, entry.name)
	if !strings.HasPrefix(entry.providerID, providerPrefix+"pending-") {
		s.removed[entry.providerID] = true
	}
	return nil
}
