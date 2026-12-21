// Package config loads and validates agent.yaml: the server address and the local allowlist of actions.
//
// The allowlist is the device owner's decision. The server can only request actions enabled here.
package config

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"time"

	"gopkg.in/yaml.v3"
)

// Action names understood by the agent.
const (
	ActionShutdown             = "shutdown"
	ActionReboot               = "reboot"
	ActionRestartService       = "restart_service"
	ActionSetPowerLimit        = "set_power_limit"
	ActionReduceAllGPUs        = "reduce_all_gpus"
	ActionApplySecurityUpdates = "apply_security_updates"
)

// AllActions lists every action in a stable order.
var AllActions = []string{
	ActionShutdown, ActionReboot, ActionRestartService,
	ActionSetPowerLimit, ActionReduceAllGPUs, ActionApplySecurityUpdates,
}

var safeName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}$`)

// Duration is a time.Duration that reads "15s", "6h" from YAML.
type Duration struct{ time.Duration }

// UnmarshalYAML parses a Go duration string.
func (d *Duration) UnmarshalYAML(node *yaml.Node) error {
	var s string
	if err := node.Decode(&s); err != nil {
		return err
	}
	v, err := time.ParseDuration(s)
	if err != nil {
		return fmt.Errorf("invalid duration %q: %w", s, err)
	}
	d.Duration = v
	return nil
}

// MarshalYAML writes the duration as a string.
func (d Duration) MarshalYAML() (any, error) { return d.String(), nil }

// Service is a service or container the server may ask to restart.
type Service struct {
	Name   string `yaml:"name"`   // name shown in TeraOps
	Kind   string `yaml:"kind"`   // systemd, docker or windows
	Target string `yaml:"target"` // unit, container or Windows service name (defaults to name)
}

// Step is a pre-stop command run before shutdown or reboot.
type Step struct {
	Name    string   `yaml:"name"`
	Command []string `yaml:"command"`
	Timeout Duration `yaml:"timeout"`
}

// Updates controls security update installation (Linux).
type Updates struct {
	// Package name patterns never upgraded by TeraOps (path.Match syntax), on top of apt holds.
	NeverUpgrade []string `yaml:"never_upgrade"`
}

// Disks controls the physical disk monitor (Linux). It only reads: sysfs, /proc, udev data and smartctl.
type Disks struct {
	// Enable is on by default; set false to switch the disk monitor off.
	Enable *bool `yaml:"enabled"`
	// Smartctl is the smartctl binary (smartmontools 7.x for JSON output).
	Smartctl string `yaml:"smartctl"`
	// SMARTInterval between SMART reads. Each read uses -n standby, so sleeping disks stay asleep.
	SMARTInterval Duration `yaml:"smart_interval"`
	// TopUsers reads /proc/<pid>/io to show which containers and processes do the I/O (default on).
	TopUsers *bool `yaml:"top_users"`
}

// Enabled reports whether the disk monitor runs.
func (d Disks) Enabled() bool { return d.Enable == nil || *d.Enable }

// TopUsersEnabled reports whether per-process I/O is read.
func (d Disks) TopUsersEnabled() bool { return d.TopUsers == nil || *d.TopUsers }

// Config is the content of agent.yaml.
type Config struct {
	Server          string          `yaml:"server"`
	StateFile       string          `yaml:"state_file"`
	DryRun          bool            `yaml:"dry_run"`
	MetricsInterval Duration        `yaml:"metrics_interval"`
	ReportInterval  Duration        `yaml:"report_interval"`
	Actions         map[string]bool `yaml:"actions"`
	Services        []Service       `yaml:"services"`
	PreStop         []Step          `yaml:"pre_stop"`
	Updates         Updates         `yaml:"updates"`
	NvidiaSMI       string          `yaml:"nvidia_smi"`
	Disks           Disks           `yaml:"disks"`

	path string
}

// DefaultNeverUpgrade protects the kernel and the NVIDIA driver stack.
var DefaultNeverUpgrade = []string{
	"linux-image-*", "linux-headers-*", "linux-modules-*", "linux-generic*", "linux-signed-*",
	"nvidia-*", "libnvidia-*", "xserver-xorg-video-nvidia*", "cuda-*",
}

// Default returns a configuration with safe defaults: dry run on, every action off.
func Default() *Config {
	return &Config{
		DryRun:          true,
		MetricsInterval: Duration{15 * time.Second},
		ReportInterval:  Duration{6 * time.Hour},
		Actions:         map[string]bool{},
		Updates:         Updates{NeverUpgrade: append([]string(nil), DefaultNeverUpgrade...)},
		NvidiaSMI:       "nvidia-smi",
		Disks:           Disks{Smartctl: "smartctl", SMARTInterval: Duration{10 * time.Minute}},
	}
}

// Load reads and validates a config file.
func Load(path string) (*Config, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	cfg := Default()
	if err := yaml.Unmarshal(raw, cfg); err != nil {
		return nil, fmt.Errorf("parse %s: %w", path, err)
	}
	cfg.path = path
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	return cfg, nil
}

// Path is where the config was loaded from.
func (c *Config) Path() string { return c.path }

// StatePath returns the state file location (defaults to state.json next to the config).
func (c *Config) StatePath() string {
	if c.StateFile != "" {
		return c.StateFile
	}
	return filepath.Join(filepath.Dir(c.path), "state.json")
}

// Validate checks values that could be dangerous or nonsensical.
func (c *Config) Validate() error {
	var errs []error
	if c.Server != "" {
		u, err := url.Parse(c.Server)
		if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
			errs = append(errs, fmt.Errorf("server must be an http(s) URL"))
		}
	}
	if c.MetricsInterval.Duration < 5*time.Second {
		errs = append(errs, fmt.Errorf("metrics_interval must be at least 5s"))
	}
	if c.ReportInterval.Duration < 10*time.Minute {
		errs = append(errs, fmt.Errorf("report_interval must be at least 10m"))
	}
	for name := range c.Actions {
		if !known(name) {
			errs = append(errs, fmt.Errorf("unknown action %q", name))
		}
	}
	seen := map[string]bool{}
	for i := range c.Services {
		s := &c.Services[i]
		if s.Target == "" {
			s.Target = s.Name
		}
		if !safeName.MatchString(s.Name) || !safeName.MatchString(s.Target) {
			errs = append(errs, fmt.Errorf("service %q: name and target may only use letters, digits, . _ @ -", s.Name))
		}
		if s.Kind != "systemd" && s.Kind != "docker" && s.Kind != "windows" {
			errs = append(errs, fmt.Errorf("service %q: kind must be systemd, docker or windows", s.Name))
		}
		if seen[s.Name] {
			errs = append(errs, fmt.Errorf("service %q listed twice", s.Name))
		}
		seen[s.Name] = true
	}
	for i := range c.PreStop {
		p := &c.PreStop[i]
		if len(p.Command) == 0 {
			errs = append(errs, fmt.Errorf("pre_stop %q: command is empty", p.Name))
		}
		if p.Timeout.Duration == 0 {
			p.Timeout.Duration = 2 * time.Minute
		}
		if p.Timeout.Duration > 30*time.Minute {
			errs = append(errs, fmt.Errorf("pre_stop %q: timeout above 30m", p.Name))
		}
	}
	if c.Disks.Smartctl == "" {
		c.Disks.Smartctl = "smartctl"
	}
	if c.Disks.SMARTInterval.Duration == 0 {
		c.Disks.SMARTInterval.Duration = 10 * time.Minute
	}
	if c.Disks.SMARTInterval.Duration < time.Minute || c.Disks.SMARTInterval.Duration > 24*time.Hour {
		errs = append(errs, fmt.Errorf("disks.smart_interval must be between 1m and 24h"))
	}
	if c.NvidiaSMI == "" {
		c.NvidiaSMI = "nvidia-smi"
	}
	return errors.Join(errs...)
}

// Enabled reports whether an action is allowed by this device.
func (c *Config) Enabled(action string) bool { return c.Actions[action] }

// EnabledActions lists the allowed actions, in a stable order.
func (c *Config) EnabledActions() []string {
	out := []string{}
	for _, a := range AllActions {
		if c.Actions[a] {
			out = append(out, a)
		}
	}
	return out
}

// Service returns the configured service with that name.
func (c *Config) Service(name string) (Service, bool) {
	for _, s := range c.Services {
		if s.Name == name {
			return s, true
		}
	}
	return Service{}, false
}

func known(action string) bool {
	for _, a := range AllActions {
		if a == action {
			return true
		}
	}
	return false
}

// Save writes the config with owner-only permissions.
func (c *Config) Save(path string) error {
	raw, err := yaml.Marshal(c)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, raw, 0o600)
}
