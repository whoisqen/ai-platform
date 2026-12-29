// Command nebius-autoscaler runs an externalgrpc gRPC server with mutual TLS.
package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/nebius/gosdk"
	"github.com/nebius/gosdk/auth"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/provider"
)

type tlsFiles struct{ cert, key, clientCA string }

type options struct {
	listen, config, credentials string
	tls                         tlsFiles
}

func newServer(files tlsFiles, service protos.CloudProviderServer) (*grpc.Server, error) {
	if files.cert == "" || files.key == "" || files.clientCA == "" {
		return nil, errors.New("certificate, key and client CA certificate are required")
	}
	// Certificates are reread on every connection, so rotation needs no restart.
	load := func() (*tls.Config, error) {
		certificate, err := tls.LoadX509KeyPair(files.cert, files.key)
		if err != nil {
			return nil, fmt.Errorf("server certificate: %w", err)
		}
		pem, err := os.ReadFile(files.clientCA)
		if err != nil {
			return nil, fmt.Errorf("client CA: %w", err)
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return nil, errors.New("client CA: no certificates")
		}
		return &tls.Config{
			Certificates: []tls.Certificate{certificate},
			ClientCAs:    pool,
			ClientAuth:   tls.RequireAndVerifyClientCert,
			MinVersion:   tls.VersionTLS13,
			NextProtos:   []string{"h2"},
		}, nil
	}
	if _, err := load(); err != nil {
		return nil, err
	}
	config := &tls.Config{
		MinVersion:         tls.VersionTLS13,
		GetConfigForClient: func(*tls.ClientHelloInfo) (*tls.Config, error) { return load() },
	}
	server := grpc.NewServer(grpc.Creds(credentials.NewTLS(config)))
	protos.RegisterCloudProviderServer(server, service)
	return server, nil
}

// nebiusCredentials takes a service account key from a file or a temporary token from the environment.
func nebiusCredentials(path string) (gosdk.Credentials, error) {
	if path != "" {
		return gosdk.ServiceAccountReader(auth.NewServiceAccountCredentialsFileParser(nil, path)), nil
	}
	if token := os.Getenv("NEBIUS_IAM_TOKEN"); token != "" {
		return gosdk.IAMToken(token), nil
	}
	return nil, errors.New("set --credentials-file or NEBIUS_IAM_TOKEN")
}

func run(ctx context.Context, opts options, log *slog.Logger) error {
	cfg, err := provider.LoadConfig(opts.config)
	if err != nil {
		return err
	}
	creds, err := nebiusCredentials(opts.credentials)
	if err != nil {
		return err
	}
	sdk, err := provider.NewSDK(ctx, gosdk.WithCredentials(creds))
	if err != nil {
		return fmt.Errorf("Nebius client: %w", err)
	}
	defer func() { _ = sdk.Close() }()

	server, err := newServer(opts.tls, provider.New(cfg, sdk.Services().Compute().V1().Instance(), provider.WithLogger(log)))
	if err != nil {
		return err
	}
	listener, err := net.Listen("tcp", opts.listen)
	if err != nil {
		return err
	}
	failed := make(chan error, 1)
	go func() { failed <- server.Serve(listener) }()
	log.Info("server started", "address", listener.Addr().String())

	select {
	case err := <-failed:
		return err
	case <-ctx.Done():
	}
	// In-flight calls get a limited time, then connections are closed forcibly.
	force := time.AfterFunc(20*time.Second, server.Stop)
	defer force.Stop()
	server.GracefulStop()
	return nil
}

func main() {
	var opts options
	flag.StringVar(&opts.listen, "listen", ":8086", "gRPC server address")
	flag.StringVar(&opts.config, "config", "config.yaml", "pools file")
	flag.StringVar(&opts.credentials, "credentials-file", "", "Nebius service account key file")
	flag.StringVar(&opts.tls.cert, "tls-cert", "", "server certificate")
	flag.StringVar(&opts.tls.key, "tls-key", "", "server key")
	flag.StringVar(&opts.tls.clientCA, "tls-client-ca", "", "client CA certificate")
	flag.Parse()

	log := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, opts, log); err != nil {
		log.Error("adapter stopped", "error", err.Error())
		stop()
		os.Exit(1)
	}
}
