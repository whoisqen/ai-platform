package provider

import (
	"context"

	"github.com/grpc-ecosystem/go-grpc-middleware/v2/interceptors/retry"
	"github.com/nebius/gosdk"
)

// NewSDK creates a Nebius SDK client without its own retries, so the adapter controls the attempt count.
func NewSDK(ctx context.Context, opts ...gosdk.Option) (*gosdk.SDK, error) {
	base := []gosdk.Option{
		gosdk.WithUserAgentPrefix("ai-platform-nebius-autoscaler"),
		gosdk.WithRetryOptions(retry.WithMax(0)),
	}
	return gosdk.New(ctx, append(base, opts...)...)
}
