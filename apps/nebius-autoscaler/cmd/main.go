package main

import (
	"errors"

	"google.golang.org/grpc"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
)

type tlsFiles struct{ cert, key, clientCA string }

func newServer(tlsFiles, protos.CloudProviderServer) (*grpc.Server, error) {
	return nil, errors.New("не реалізовано")
}

func main() {}
