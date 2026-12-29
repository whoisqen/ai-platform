package connectors

import (
	"context"
	"io"
	"net"
	"path/filepath"
	"testing"
	"time"
)

func TestGitTimeoutBoundsAHungRemote(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	closed := make(chan struct{})
	accepted := make(chan net.Conn, 1)
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		accepted <- conn
		// Read the request and never answer; EOF means the whole git process tree is gone.
		_, _ = io.Copy(io.Discard, conn)
		close(closed)
		_ = conn.Close()
	}()
	// Hanging up after a while lets a broken implementation return and fail instead of hanging the run.
	release := time.AfterFunc(12*time.Second, func() { _ = (<-accepted).Close() })
	defer release.Stop()
	repo := &Git{URL: "http://" + listener.Addr().String() + "/r.git", Branch: "main", Dir: filepath.Join(t.TempDir(), "mirror")}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	started := time.Now()
	if _, err := repo.List(ctx); err == nil {
		t.Fatal("hung remote listed")
	}
	if took := time.Since(started); took > 5*time.Second {
		t.Fatalf("List returned after %s", took)
	}
	select {
	case <-closed:
	case <-time.After(3 * time.Second):
		t.Fatal("a git child still holds the connection")
	}
}
