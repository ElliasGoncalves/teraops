package collect

import (
	"context"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/shirou/gopsutil/v4/sensors"

	"teraops/agent/internal/config"
	"teraops/agent/internal/execx"
)

func TestPickCPUTemperatureSkipsInvalidAndBoardSensors(t *testing.T) {
	temps := []sensors.TemperatureStat{
		{SensorKey: "acpitz", Temperature: 27.8},
		{SensorKey: "nvme_composite", Temperature: 40},
		{SensorKey: "k10temp_tctl", Temperature: 0},
		{SensorKey: "k10temp_tdie", Temperature: 54.5},
	}
	got := pickCPUTemperature(temps)
	if got == nil || *got != 54.5 {
		t.Fatalf("got %v", got)
	}
	if pickCPUTemperature([]sensors.TemperatureStat{{SensorKey: "acpitz", Temperature: 27.8}}) != nil {
		t.Fatal("acpitz alone must not be used")
	}
	if ValidTemperature(127) || ValidTemperature(-1) || !ValidTemperature(80) {
		t.Fatal("validity bounds")
	}
}

func TestPhysicalInterfaces(t *testing.T) {
	for _, name := range []string{"eth0", "enp5s0", "wlan0", "Ethernet", "Wi-Fi"} {
		if !physicalInterface(name) {
			t.Fatalf("%s should count", name)
		}
	}
	for _, name := range []string{"lo", "docker0", "veth12ab", "br-1234", "tailscale0", "vEthernet (WSL)"} {
		if physicalInterface(name) {
			t.Fatalf("%s should not count", name)
		}
	}
}

func TestRAPLComputesWattsAndWraparound(t *testing.T) {
	root := t.TempDir()
	zone := filepath.Join(root, "intel-rapl:0")
	sub := filepath.Join(root, "intel-rapl:0:0")
	_ = os.MkdirAll(zone, 0o755)
	_ = os.MkdirAll(sub, 0o755)
	write := func(dir, name, value string) { _ = os.WriteFile(filepath.Join(dir, name), []byte(value), 0o644) }
	write(zone, "name", "package-0\n")
	write(zone, "max_energy_range_uj", "1000000000\n")
	write(zone, "energy_uj", "500000000\n")
	write(sub, "name", "core\n")
	r := newRAPL(root)
	if r == nil || len(r.zones) != 1 {
		t.Fatalf("zones: %+v", r)
	}
	t0 := time.Unix(1000, 0)
	if r.watts(t0) != nil {
		t.Fatal("first reading has no rate")
	}
	write(zone, "energy_uj", "530000000\n") // +30 J in 1 s
	if w := r.watts(t0.Add(time.Second)); w == nil || *w != 30 {
		t.Fatalf("watts %v", w)
	}
	write(zone, "energy_uj", "10000000\n") // wrapped: (1000-530) + 10 = 480 J in 10 s
	if w := r.watts(t0.Add(11 * time.Second)); w == nil || *w != 48 {
		t.Fatalf("wrapped watts %v", w)
	}
	if newRAPL(t.TempDir()) != nil {
		t.Fatal("no zones means no reader")
	}
}

func TestCollectWorksWithoutGPU(t *testing.T) {
	fake := execx.NewFake()
	fake.Missing["nvidia-smi"] = true
	cfg := config.Default()
	cfg.Services = []config.Service{{Name: "web", Kind: "systemd", Target: "nginx"}}
	fake.Responses["systemctl is-active nginx"] = execx.Result{Stdout: "active\n"}
	c := New(cfg, fake, slog.New(slog.NewTextHandler(io.Discard, nil)))
	s := c.Collect(context.Background())
	if s.Memory.TotalBytes == 0 || s.CPU.Cores == 0 {
		t.Fatalf("host metrics missing: %+v", s)
	}
	if len(s.GPUs) != 0 {
		t.Fatal("no GPUs expected")
	}
	if len(s.Services) != 1 || !s.Services[0].Up {
		t.Fatalf("services %+v", s.Services)
	}
}
