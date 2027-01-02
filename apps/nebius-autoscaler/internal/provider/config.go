// Package provider implements the externalgrpc protocol for Nebius server pools.
package provider

import (
	"errors"
	"fmt"
	"os"
	"regexp"
	"slices"
	"strings"
	"time"

	"k8s.io/apimachinery/pkg/api/resource"
	"sigs.k8s.io/yaml"
)

const (
	defaultProvisionTimeout = 15 * time.Minute
	defaultGPUResource      = "nvidia.com/gpu"
	defaultPods             = 110
	// cloud_init_user_data limit from the Nebius API description.
	maxUserDataBytes    = 32768
	providerIDVariable  = "${PROVIDER_ID}"
	nodeNameVariable    = "${NODE_NAME}"
	maxServerNameLength = 63
)

var namePattern = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]*[a-z0-9])?$`)

// Config describes server pools and Nebius parameters.
type Config struct {
	Cluster          string        `json:"cluster"`
	GPULabel         string        `json:"gpuLabel"`
	GPUResourceName  string        `json:"gpuResourceName"`
	ProvisionTimeout time.Duration `json:"-"`
	Nebius           NebiusConfig  `json:"nebius"`
	Pools            []PoolConfig  `json:"pools"`
}

// NebiusConfig holds the Nebius identifiers shared by all pools.
type NebiusConfig struct {
	ParentID string `json:"parentID"`
	SubnetID string `json:"subnetID"`
	ImageID  string `json:"imageID"`
	// Without explicit groups the interface gets the network default group, which allows everything.
	SecurityGroupIDs []string `json:"securityGroupIDs"`
	// Without the weights disk a pod with the weights volume would write to the node's local disk.
	Filesystems []FilesystemConfig `json:"filesystems"`
}

// FilesystemConfig describes a shared filesystem attached to every server of the pools.
type FilesystemConfig struct {
	MountTag string `json:"mountTag"`
	ID       string `json:"id"`
}

// PoolConfig describes one server pool.
type PoolConfig struct {
	Name              string `json:"name"`
	MinSize           int    `json:"minSize"`
	MaxSize           int    `json:"maxSize"`
	Platform          string `json:"platform"`
	Preset            string `json:"preset"`
	BootDiskGiB       int64  `json:"bootDiskGiB"`
	MachineConfigFile string `json:"machineConfigFile"`
	// Preemptible orders temporary servers, which Nebius may stop at any time.
	Preemptible bool           `json:"preemptible"`
	GPUType     string         `json:"gpuType"`
	Template    TemplateConfig `json:"template"`
}

// TemplateConfig describes an empty node of a pool.
type TemplateConfig struct {
	CPU       string            `json:"cpu"`
	Memory    string            `json:"memory"`
	Pods      int64             `json:"pods"`
	GPUs      int64             `json:"gpus"`
	GPUShares int64             `json:"gpuShares"`
	Labels    map[string]string `json:"labels"`
	Taints    []TaintConfig     `json:"taints"`
}

// TaintConfig describes a taint of a pool node.
type TaintConfig struct {
	Key    string `json:"key"`
	Value  string `json:"value"`
	Effect string `json:"effect"`
}

// LoadConfig reads and validates config.yaml.
func LoadConfig(path string) (*Config, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("reading configuration: %w", err)
	}
	var file struct {
		Config
		ProvisionTimeout string `json:"provisionTimeout"`
	}
	if err := yaml.UnmarshalStrict(data, &file); err != nil {
		return nil, fmt.Errorf("parsing configuration: %w", err)
	}
	cfg := &file.Config
	cfg.ProvisionTimeout = defaultProvisionTimeout
	if file.ProvisionTimeout != "" {
		if cfg.ProvisionTimeout, err = time.ParseDuration(file.ProvisionTimeout); err != nil {
			return nil, fmt.Errorf("provisionTimeout: %w", err)
		}
	}
	if cfg.GPUResourceName == "" {
		cfg.GPUResourceName = defaultGPUResource
	}
	for i := range cfg.Pools {
		if cfg.Pools[i].Template.Pods == 0 {
			cfg.Pools[i].Template.Pods = defaultPods
		}
	}
	if err := cfg.validate(); err != nil {
		return nil, fmt.Errorf("configuration: %w", err)
	}
	return cfg, nil
}

func (c *Config) validate() error {
	if !namePattern.MatchString(c.Cluster) {
		return errors.New("cluster: lowercase letters, digits and hyphens are required")
	}
	if c.GPULabel == "" || c.ProvisionTimeout <= 0 {
		return errors.New("gpuLabel and a positive provisionTimeout are required")
	}
	if c.Nebius.ParentID == "" || c.Nebius.SubnetID == "" || c.Nebius.ImageID == "" {
		return errors.New("nebius: parentID, subnetID and imageID are required")
	}
	if len(c.Nebius.SecurityGroupIDs) == 0 || slices.Contains(c.Nebius.SecurityGroupIDs, "") {
		return errors.New("nebius: a non-empty securityGroupIDs list is required")
	}
	if len(c.Nebius.Filesystems) == 0 {
		return errors.New("nebius: a non-empty filesystems list is required")
	}
	tags := map[string]bool{}
	for _, fs := range c.Nebius.Filesystems {
		if fs.MountTag == "" || fs.ID == "" || tags[fs.MountTag] {
			return errors.New("nebius.filesystems: non-empty id and unique mountTag are required")
		}
		tags[fs.MountTag] = true
	}
	if len(c.Pools) == 0 {
		return errors.New("no pools defined")
	}
	seen := map[string]bool{}
	for i := range c.Pools {
		pool := &c.Pools[i]
		if seen[pool.Name] {
			return fmt.Errorf("pool %q is defined twice", pool.Name)
		}
		seen[pool.Name] = true
		if err := pool.validate(); err != nil {
			return fmt.Errorf("pool %q: %w", pool.Name, err)
		}
		if len(serverName(c.Cluster, pool.Name, pool.MaxSize)) > maxServerNameLength {
			return fmt.Errorf("pool %q: server name is longer than %d characters", pool.Name, maxServerNameLength)
		}
	}
	return nil
}

func (p *PoolConfig) validate() error {
	switch {
	case !namePattern.MatchString(p.Name):
		return errors.New("name: lowercase letters, digits and hyphens are required")
	case p.MinSize < 0 || p.MaxSize < p.MinSize || p.MaxSize == 0:
		return errors.New("invalid minSize or maxSize")
	case p.Platform == "" || p.Preset == "" || p.GPUType == "" || p.BootDiskGiB <= 0:
		return errors.New("platform, preset, gpuType and bootDiskGiB are required")
	case p.Template.GPUs < 1 || p.Template.GPUShares < 1 || p.Template.Pods < 1:
		return errors.New("template: gpus, gpuShares and pods must be positive")
	}
	for field, value := range map[string]string{"cpu": p.Template.CPU, "memory": p.Template.Memory} {
		if quantity, err := resource.ParseQuantity(value); err != nil || quantity.Sign() <= 0 {
			return fmt.Errorf("template.%s: invalid quantity", field)
		}
	}
	for _, taint := range p.Template.Taints {
		switch taint.Effect {
		case "NoSchedule", "PreferNoSchedule", "NoExecute":
		default:
			return fmt.Errorf("taint %q: invalid effect", taint.Key)
		}
	}
	_, err := p.machineConfig("computeinstance-00000000000000000000", p.Name)
	return err
}

// machineConfig rereads the node configuration every time because External Secrets updates the file.
func (p *PoolConfig) machineConfig(instanceID, name string) (string, error) {
	data, err := os.ReadFile(p.MachineConfigFile)
	if err != nil {
		return "", fmt.Errorf("reading node configuration: %w", err)
	}
	// Errors never include file contents.
	if !strings.Contains(string(data), providerIDVariable) {
		return "", fmt.Errorf("node configuration lacks %s", providerIDVariable)
	}
	rendered := strings.NewReplacer(providerIDVariable, providerID(instanceID), nodeNameVariable, name).Replace(string(data))
	if len(rendered) > maxUserDataBytes {
		return "", fmt.Errorf("node configuration exceeds %d bytes", maxUserDataBytes)
	}
	return rendered, nil
}
