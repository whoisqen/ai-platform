package main

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/status"

	"github.com/whoisqen/ai-platform/apps/nebius-autoscaler/internal/protos"
)

type authority struct {
	cert *x509.Certificate
	key  *ecdsa.PrivateKey
}

func certificate(t *testing.T, parent *authority, usage x509.ExtKeyUsage) (*authority, tls.Certificate) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	template := &x509.Certificate{
		SerialNumber: big.NewInt(time.Now().UnixNano()),
		Subject:      pkix.Name{CommonName: "test"},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(time.Hour),
		IPAddresses:  []net.IP{net.IPv4(127, 0, 0, 1)},
		ExtKeyUsage:  []x509.ExtKeyUsage{usage},
	}
	signer, signerKey := template, key
	if parent == nil {
		template.IsCA, template.BasicConstraintsValid = true, true
		template.KeyUsage, template.ExtKeyUsage = x509.KeyUsageCertSign, nil
	} else {
		signer, signerKey = parent.cert, parent.key
	}
	der, err := x509.CreateCertificate(rand.Reader, template, signer, &key.PublicKey, signerKey)
	if err != nil {
		t.Fatal(err)
	}
	cert, err := x509.ParseCertificate(der)
	if err != nil {
		t.Fatal(err)
	}
	return &authority{cert, key}, tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
}

func writePEM(t *testing.T, path, kind string, der []byte) string {
	t.Helper()
	if err := os.WriteFile(path, pem.EncodeToMemory(&pem.Block{Type: kind, Bytes: der}), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestServerRequiresClientCertificate(t *testing.T) {
	ca, caCert := certificate(t, nil, 0)
	_, serverCert := certificate(t, ca, x509.ExtKeyUsageServerAuth)
	_, clientCert := certificate(t, ca, x509.ExtKeyUsageClientAuth)
	otherCA, _ := certificate(t, nil, 0)
	_, strangerCert := certificate(t, otherCA, x509.ExtKeyUsageClientAuth)

	dir := t.TempDir()
	keyDER, err := x509.MarshalECPrivateKey(serverCert.PrivateKey.(*ecdsa.PrivateKey))
	if err != nil {
		t.Fatal(err)
	}
	files := tlsFiles{
		cert:     writePEM(t, filepath.Join(dir, "tls.crt"), "CERTIFICATE", serverCert.Certificate[0]),
		key:      writePEM(t, filepath.Join(dir, "tls.key"), "EC PRIVATE KEY", keyDER),
		clientCA: writePEM(t, filepath.Join(dir, "ca.crt"), "CERTIFICATE", caCert.Certificate[0]),
	}
	server, err := newServer(files, protos.UnimplementedCloudProviderServer{})
	if err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	go func() { _ = server.Serve(listener) }()
	defer server.Stop()

	roots := x509.NewCertPool()
	roots.AddCert(ca.cert)
	call := func(certificates ...tls.Certificate) codes.Code {
		creds := credentials.NewTLS(&tls.Config{RootCAs: roots, Certificates: certificates, MinVersion: tls.VersionTLS12})
		connection, err := grpc.NewClient(listener.Addr().String(), grpc.WithTransportCredentials(creds))
		if err != nil {
			t.Fatal(err)
		}
		defer connection.Close()
		timeout, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_, err = protos.NewCloudProviderClient(connection).GPULabel(timeout, &protos.GPULabelRequest{})
		return status.Code(err)
	}
	if code := call(clientCert); code != codes.Unimplemented {
		t.Fatalf("client with a certificate: %s", code)
	}
	if code := call(); code != codes.Unavailable {
		t.Fatalf("client without a certificate: %s", code)
	}
	if code := call(strangerCert); code != codes.Unavailable {
		t.Fatalf("certificate from a foreign CA: %s", code)
	}
}

func TestServerNeedsAllTLSFiles(t *testing.T) {
	if _, err := newServer(tlsFiles{}, protos.UnimplementedCloudProviderServer{}); err == nil {
		t.Fatal("a server without TLS must not be created")
	}
}
