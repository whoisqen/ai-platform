package provider

import (
	"context"
	"log/slog"
	"time"

	"github.com/nebius/gosdk/operations"
	commonpb "github.com/nebius/gosdk/proto/nebius/common/v1"
	computepb "github.com/nebius/gosdk/proto/nebius/compute/v1"
	"google.golang.org/grpc"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
)

// InstanceAPI є частиною сервісу серверів із Nebius SDK.
type InstanceAPI interface {
	List(context.Context, *computepb.ListInstancesRequest, ...grpc.CallOption) (*computepb.ListInstancesResponse, error)
	GetByName(context.Context, *commonpb.GetByNameRequest, ...grpc.CallOption) (*computepb.Instance, error)
	Create(context.Context, *computepb.CreateInstanceRequest, ...grpc.CallOption) (operations.Operation, error)
	Update(context.Context, *computepb.UpdateInstanceRequest, ...grpc.CallOption) (operations.Operation, error)
	Delete(context.Context, *computepb.DeleteInstanceRequest, ...grpc.CallOption) (operations.Operation, error)
}

// Provider реалізує CloudProvider із externalgrpc.
type Provider struct {
	protos.UnimplementedCloudProviderServer
}

// Option змінює параметри Provider.
type Option func(*Provider)

// WithLogger задає журнал.
func WithLogger(*slog.Logger) Option { return func(*Provider) {} }

// WithRetry задає першу паузу між спробами та межу однієї спроби.
func WithRetry(_, _ time.Duration) Option { return func(*Provider) {} }

// New створює Provider.
func New(*Config, InstanceAPI, ...Option) *Provider { return &Provider{} }
