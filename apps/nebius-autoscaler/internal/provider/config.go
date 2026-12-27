// Package provider реалізує протокол externalgrpc для пулів серверів Nebius.
package provider

import (
	"errors"
	"time"
)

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
func LoadConfig(string) (*Config, error) { return nil, errors.New("не реалізовано") }
