// Package collect gathers host metrics: CPU, memory, disks, network, temperatures, RAPL power and GPUs.
package collect

import (
	"context"
	"log/slog"
	"os"
	"runtime"
	"sort"
	"strings"
	"time"

	"github.com/shirou/gopsutil/v4/cpu"
	"github.com/shirou/gopsutil/v4/disk"
	"github.com/shirou/gopsutil/v4/host"
	"github.com/shirou/gopsutil/v4/mem"
	"github.com/shirou/gopsutil/v4/net"
	"github.com/shirou/gopsutil/v4/sensors"

	"teraops/agent/internal/config"
	"teraops/agent/internal/disks"
	"teraops/agent/internal/execx"
	"teraops/agent/internal/nvidia"
)

// Sample matches the API's metrics schema.
type Sample struct {
	CPU           CPU             `json:"cpu"`
	Memory        Memory          `json:"memory"`
	Disks         []Disk          `json:"disks"`
	Network       Network         `json:"network"`
	GPUs          []nvidia.GPU    `json:"gpus"`
	Services      []ServiceStatus `json:"services"`
	UptimeSeconds uint64          `json:"uptime_seconds"`

	// Physical disks (Linux): inventory, temperature, SMART and live I/O, plus who is doing the I/O.
	PhysicalDisks []disks.Disk        `json:"physical_disks"`
	DiskTop       []disks.User        `json:"disk_top"`
	ContainerIO   []disks.ContainerIO `json:"container_io"`
	DiskMonitor   disks.Status        `json:"disk_monitor"`
}

// CPU metrics.
type CPU struct {
	UsagePercent  float64  `json:"usage_percent"`
	TemperatureC  *float64 `json:"temperature_c"`
	PackagePowerW *float64 `json:"package_power_w"`
	Cores         int      `json:"cores"`
	Load1         *float64 `json:"load1,omitempty"`
}

// Memory metrics.
type Memory struct {
	TotalBytes  uint64  `json:"total_bytes"`
	UsedBytes   uint64  `json:"used_bytes"`
	UsedPercent float64 `json:"used_percent"`
}

// Disk metrics for one mount.
type Disk struct {
	Mount       string  `json:"mount"`
	TotalBytes  uint64  `json:"total_bytes"`
	UsedBytes   uint64  `json:"used_bytes"`
	UsedPercent float64 `json:"used_percent"`
}

// Network rates summed over physical interfaces.
type Network struct {
	RxBytesPerS float64 `json:"rx_bytes_per_s"`
	TxBytesPerS float64 `json:"tx_bytes_per_s"`
}

// ServiceStatus reports whether a configured service is running.
type ServiceStatus struct {
	Name string `json:"name"`
	Up   bool   `json:"up"`
}

// Collector keeps the state needed for rates (network, RAPL).
type Collector struct {
	Cfg    *config.Config
	Runner execx.Runner
	GPU    *nvidia.Client
	Disks  *disks.Monitor
	Log    *slog.Logger
	GOOS   string

	lastNet  *net.IOCountersStat
	lastTime time.Time
	rapl     *raplReader
	gpuWarn  bool
}

// New creates a collector for this OS.
func New(cfg *config.Config, runner execx.Runner, log *slog.Logger) *Collector {
	c := &Collector{Cfg: cfg, Runner: runner, Log: log, GOOS: runtime.GOOS,
		GPU: &nvidia.Client{Runner: runner, Binary: cfg.NvidiaSMI}}
	if c.GOOS == "linux" {
		c.rapl = newRAPL("/sys/class/powercap")
	}
	c.Disks = disks.New(disks.Options{
		GOOS: c.GOOS, Runner: runner, Smartctl: cfg.Disks.Smartctl, SMARTInterval: cfg.Disks.SMARTInterval.Duration,
		TopUsers: cfg.Disks.TopUsersEnabled(), IsRoot: os.Geteuid() == 0, Log: log,
	})
	if !cfg.Disks.Enabled() {
		c.Disks = nil
	}
	// Prime CPU usage so the first sample has a meaningful value.
	_, _ = cpu.Percent(0, false)
	return c
}

// Collect takes one sample. Missing sources are skipped, never fatal.
func (c *Collector) Collect(ctx context.Context) Sample {
	s := Sample{Disks: []Disk{}, GPUs: []nvidia.GPU{}, Services: []ServiceStatus{}}
	if p, err := cpu.PercentWithContext(ctx, 0, false); err == nil && len(p) > 0 {
		s.CPU.UsagePercent = clamp(p[0], 0, 100)
	}
	if n, err := cpu.CountsWithContext(ctx, true); err == nil {
		s.CPU.Cores = n
	}
	s.CPU.TemperatureC = c.cpuTemperature(ctx)
	if c.rapl != nil {
		s.CPU.PackagePowerW = c.rapl.watts(time.Now())
	}
	if vm, err := mem.VirtualMemoryWithContext(ctx); err == nil {
		s.Memory = Memory{TotalBytes: vm.Total, UsedBytes: vm.Used, UsedPercent: clamp(vm.UsedPercent, 0, 100)}
	}
	s.Disks = c.disks(ctx)
	s.Network = c.network(ctx)
	if up, err := host.UptimeWithContext(ctx); err == nil {
		s.UptimeSeconds = up
	}
	gpus, err := c.GPU.Query(ctx)
	switch {
	case err == nil:
		s.GPUs = gpus
	case err == nvidia.ErrNotAvailable:
	default:
		if !c.gpuWarn {
			c.Log.Warn("GPU query failed", "error", err)
			c.gpuWarn = true
		}
	}
	s.Services = c.services(ctx)
	s.PhysicalDisks, s.DiskTop, s.ContainerIO = []disks.Disk{}, []disks.User{}, []disks.ContainerIO{}
	if c.Disks != nil {
		snap := c.Disks.Collect(ctx)
		s.PhysicalDisks, s.DiskTop, s.ContainerIO, s.DiskMonitor = snap.Disks, snap.Top, snap.Containers, snap.Status
	} else {
		s.DiskMonitor = disks.Status{Supported: false, Note: "disabled"}
	}
	return s
}

// --- CPU temperature ---

// Preferred sensor keys, best first. Board sensors such as acpitz often report fixed or fake values.
var cpuSensorPrefixes = []string{
	"coretemp_package_id_0", "k10temp_tctl", "k10temp_tdie", "zenpower_tdie", "zenpower_tctl",
	"cpu_thermal", "coretemp_core_0", "k10temp",
}

func (c *Collector) cpuTemperature(ctx context.Context) *float64 {
	if c.GOOS != "linux" {
		// Windows exposes CPU temperature only through admin-only, often fake ACPI zones: skip it.
		return nil
	}
	temps, err := sensors.TemperaturesWithContext(ctx)
	if err != nil && len(temps) == 0 {
		return nil
	}
	return pickCPUTemperature(temps)
}

func pickCPUTemperature(temps []sensors.TemperatureStat) *float64 {
	for _, prefix := range cpuSensorPrefixes {
		for _, t := range temps {
			key := strings.ToLower(t.SensorKey)
			if strings.HasPrefix(key, prefix) && ValidTemperature(t.Temperature) {
				v := t.Temperature
				return &v
			}
		}
	}
	return nil
}

// ValidTemperature filters impossible readings (0, negative, or above 125 °C).
func ValidTemperature(v float64) bool { return v > 1 && v < 125 }

// --- Disks ---

var diskFSTypes = map[string]bool{
	"ext4": true, "ext3": true, "xfs": true, "btrfs": true, "zfs": true, "f2fs": true,
	"ntfs": true, "refs": true, "exfat": true, "fat32": true, "apfs": true,
}

func (c *Collector) disks(ctx context.Context) []Disk {
	parts, err := disk.PartitionsWithContext(ctx, false)
	if err != nil {
		return []Disk{}
	}
	out := []Disk{}
	seen := map[string]bool{}
	for _, p := range parts {
		fs := strings.ToLower(p.Fstype)
		if !diskFSTypes[fs] || skipMount(p.Mountpoint) || seen[p.Device] {
			continue
		}
		u, err := disk.UsageWithContext(ctx, p.Mountpoint)
		if err != nil || u.Total == 0 {
			continue
		}
		seen[p.Device] = true
		out = append(out, Disk{Mount: p.Mountpoint, TotalBytes: u.Total, UsedBytes: u.Used,
			UsedPercent: clamp(u.UsedPercent, 0, 100)})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Mount < out[j].Mount })
	if len(out) > 32 {
		out = out[:32]
	}
	return out
}

func skipMount(m string) bool {
	for _, prefix := range []string{"/snap/", "/boot/efi", "/var/lib/docker/", "/run/", "/proc", "/sys"} {
		if strings.HasPrefix(m, prefix) {
			return true
		}
	}
	return false
}

// --- Network ---

func physicalInterface(name string) bool {
	n := strings.ToLower(name)
	for _, prefix := range []string{"lo", "docker", "veth", "br-", "virbr", "tailscale", "zt", "vethernet",
		"loopback", "isatap", "teredo", "wg", "tun", "tap", "cni", "flannel", "kube"} {
		if strings.HasPrefix(n, prefix) {
			return false
		}
	}
	return true
}

func (c *Collector) network(ctx context.Context) Network {
	stats, err := net.IOCountersWithContext(ctx, true)
	if err != nil {
		return Network{}
	}
	var total net.IOCountersStat
	for _, s := range stats {
		if physicalInterface(s.Name) {
			total.BytesRecv += s.BytesRecv
			total.BytesSent += s.BytesSent
		}
	}
	now := time.Now()
	defer func() { c.lastNet, c.lastTime = &total, now }()
	if c.lastNet == nil {
		return Network{}
	}
	dt := now.Sub(c.lastTime).Seconds()
	if dt <= 0 || total.BytesRecv < c.lastNet.BytesRecv || total.BytesSent < c.lastNet.BytesSent {
		return Network{}
	}
	return Network{
		RxBytesPerS: float64(total.BytesRecv-c.lastNet.BytesRecv) / dt,
		TxBytesPerS: float64(total.BytesSent-c.lastNet.BytesSent) / dt,
	}
}

// --- Services ---

func (c *Collector) services(ctx context.Context) []ServiceStatus {
	out := []ServiceStatus{}
	for _, s := range c.Cfg.Services {
		cctx, cancel := context.WithTimeout(ctx, 5*time.Second)
		var up bool
		switch s.Kind {
		case "systemd":
			res, err := c.Runner.Run(cctx, nil, "systemctl", "is-active", s.Target)
			up = err == nil && strings.TrimSpace(res.Stdout) == "active"
		case "docker":
			res, err := c.Runner.Run(cctx, nil, "docker", "inspect", "-f", "{{.State.Running}}", s.Target)
			up = err == nil && strings.TrimSpace(res.Stdout) == "true"
		case "windows":
			res, err := c.Runner.Run(cctx, nil, "sc.exe", "query", s.Target)
			up = err == nil && strings.Contains(res.Stdout, "RUNNING")
		}
		cancel()
		out = append(out, ServiceStatus{Name: s.Name, Up: up})
	}
	return out
}

func clamp(v, lo, hi float64) float64 {
	if v < lo {
		return lo
	}
	if v > hi {
		return hi
	}
	return v
}
