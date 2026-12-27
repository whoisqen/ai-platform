// Package provider реалізує протокол externalgrpc для пулів серверів Nebius.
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
	// Межа cloud_init_user_data з опису API Nebius.
	maxUserDataBytes    = 32768
	providerIDVariable  = "${PROVIDER_ID}"
	nodeNameVariable    = "${NODE_NAME}"
	maxServerNameLength = 63
)

var namePattern = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]*[a-z0-9])?$`)

// Config описує пули серверів і параметри Nebius.
type Config struct {
	Cluster          string        `json:"cluster"`
	GPULabel         string        `json:"gpuLabel"`
	GPUResourceName  string        `json:"gpuResourceName"`
	ProvisionTimeout time.Duration `json:"-"`
	Nebius           NebiusConfig  `json:"nebius"`
	Pools            []PoolConfig  `json:"pools"`
}

// NebiusConfig містить спільні для пулів ідентифікатори Nebius.
type NebiusConfig struct {
	ParentID string `json:"parentID"`
	SubnetID string `json:"subnetID"`
	ImageID  string `json:"imageID"`
	// Без явних груп інтерфейс отримує типову групу мережі, яка дозволяє все.
	SecurityGroupIDs []string `json:"securityGroupIDs"`
	// Без диска ваг під із томом weights писав би на локальний диск вузла.
	Filesystems []FilesystemConfig `json:"filesystems"`
}

// FilesystemConfig описує спільну файлову систему, яку отримує кожен сервер пулів.
type FilesystemConfig struct {
	MountTag string `json:"mountTag"`
	ID       string `json:"id"`
}

// PoolConfig описує один пул серверів.
type PoolConfig struct {
	Name              string         `json:"name"`
	MinSize           int            `json:"minSize"`
	MaxSize           int            `json:"maxSize"`
	Platform          string         `json:"platform"`
	Preset            string         `json:"preset"`
	BootDiskGiB       int64          `json:"bootDiskGiB"`
	MachineConfigFile string         `json:"machineConfigFile"`
	GPUType           string         `json:"gpuType"`
	Template          TemplateConfig `json:"template"`
}

// TemplateConfig описує порожній вузол пулу.
type TemplateConfig struct {
	CPU       string            `json:"cpu"`
	Memory    string            `json:"memory"`
	Pods      int64             `json:"pods"`
	GPUs      int64             `json:"gpus"`
	GPUShares int64             `json:"gpuShares"`
	Labels    map[string]string `json:"labels"`
	Taints    []TaintConfig     `json:"taints"`
}

// TaintConfig описує taint вузла пулу.
type TaintConfig struct {
	Key    string `json:"key"`
	Value  string `json:"value"`
	Effect string `json:"effect"`
}

// LoadConfig читає й перевіряє config.yaml.
func LoadConfig(path string) (*Config, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("читання конфігурації: %w", err)
	}
	var file struct {
		Config
		ProvisionTimeout string `json:"provisionTimeout"`
	}
	if err := yaml.UnmarshalStrict(data, &file); err != nil {
		return nil, fmt.Errorf("розбір конфігурації: %w", err)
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
		return nil, fmt.Errorf("конфігурація: %w", err)
	}
	return cfg, nil
}

func (c *Config) validate() error {
	if !namePattern.MatchString(c.Cluster) {
		return errors.New("cluster: потрібні малі літери, цифри й дефіси")
	}
	if c.GPULabel == "" || c.ProvisionTimeout <= 0 {
		return errors.New("потрібні gpuLabel і додатний provisionTimeout")
	}
	if c.Nebius.ParentID == "" || c.Nebius.SubnetID == "" || c.Nebius.ImageID == "" {
		return errors.New("nebius: потрібні parentID, subnetID та imageID")
	}
	if len(c.Nebius.SecurityGroupIDs) == 0 || slices.Contains(c.Nebius.SecurityGroupIDs, "") {
		return errors.New("nebius: потрібен непорожній список securityGroupIDs")
	}
	if len(c.Nebius.Filesystems) == 0 {
		return errors.New("nebius: потрібен непорожній список filesystems")
	}
	tags := map[string]bool{}
	for _, fs := range c.Nebius.Filesystems {
		if fs.MountTag == "" || fs.ID == "" || tags[fs.MountTag] {
			return errors.New("nebius.filesystems: потрібні непорожні id і унікальні mountTag")
		}
		tags[fs.MountTag] = true
	}
	if len(c.Pools) == 0 {
		return errors.New("немає жодного пулу")
	}
	seen := map[string]bool{}
	for i := range c.Pools {
		pool := &c.Pools[i]
		if seen[pool.Name] {
			return fmt.Errorf("пул %q описано двічі", pool.Name)
		}
		seen[pool.Name] = true
		if err := pool.validate(); err != nil {
			return fmt.Errorf("пул %q: %w", pool.Name, err)
		}
		if len(serverName(c.Cluster, pool.Name, pool.MaxSize)) > maxServerNameLength {
			return fmt.Errorf("пул %q: назва сервера довша за %d символи", pool.Name, maxServerNameLength)
		}
	}
	return nil
}

func (p *PoolConfig) validate() error {
	switch {
	case !namePattern.MatchString(p.Name):
		return errors.New("назва: потрібні малі літери, цифри й дефіси")
	case p.MinSize < 0 || p.MaxSize < p.MinSize || p.MaxSize == 0:
		return errors.New("хибні minSize або maxSize")
	case p.Platform == "" || p.Preset == "" || p.GPUType == "" || p.BootDiskGiB <= 0:
		return errors.New("потрібні platform, preset, gpuType і bootDiskGiB")
	case p.Template.GPUs < 1 || p.Template.GPUShares < 1 || p.Template.Pods < 1:
		return errors.New("template: gpus, gpuShares і pods мають бути додатними")
	}
	for field, value := range map[string]string{"cpu": p.Template.CPU, "memory": p.Template.Memory} {
		if quantity, err := resource.ParseQuantity(value); err != nil || quantity.Sign() <= 0 {
			return fmt.Errorf("template.%s: хибна кількість", field)
		}
	}
	for _, taint := range p.Template.Taints {
		switch taint.Effect {
		case "NoSchedule", "PreferNoSchedule", "NoExecute":
		default:
			return fmt.Errorf("taint %q: хибний effect", taint.Key)
		}
	}
	_, err := p.machineConfig("computeinstance-00000000000000000000", p.Name)
	return err
}

// machineConfig читає конфігурацію вузла щоразу, бо External Secrets оновлює файл.
func (p *PoolConfig) machineConfig(instanceID, name string) (string, error) {
	data, err := os.ReadFile(p.MachineConfigFile)
	if err != nil {
		return "", fmt.Errorf("читання конфігурації вузла: %w", err)
	}
	// Помилки не містять вмісту файлу.
	if !strings.Contains(string(data), providerIDVariable) {
		return "", fmt.Errorf("конфігурація вузла без %s", providerIDVariable)
	}
	rendered := strings.NewReplacer(providerIDVariable, providerID(instanceID), nodeNameVariable, name).Replace(string(data))
	if len(rendered) > maxUserDataBytes {
		return "", fmt.Errorf("конфігурація вузла перевищує %d байтів", maxUserDataBytes)
	}
	return rendered, nil
}
