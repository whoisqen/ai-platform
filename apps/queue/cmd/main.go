// Command queue is the fair queue between departments in front of the model gateway.
package main

import (
	"context"
	"errors"
	"net"
	"time"
)

type duration time.Duration

type config struct {
	Departments                         []string
	MaxWaiting, MaxWaitingPerDepartment int
	MaxWait                             duration
	MaxBodyBytes, MaxBufferedBytes      int64
}

func loadConfig(string) (config, error) { return config{}, errors.New("not implemented") }

func run(context.Context, config, net.Listener, net.Listener) error {
	return errors.New("not implemented")
}

func main() {}
