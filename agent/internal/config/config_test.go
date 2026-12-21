package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func write(t *testing.T, content string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "agent.yaml")
	if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestExampleConfigIsValidAndSafe(t *testing.T) {
	cfg, err := Load("../../deploy/agent.example.yaml")
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.DryRun {
		t.Fatal("the example config must enable dry_run")
	}
	for _, a := range []string{ActionShutdown, ActionReboot, ActionApplySecurityUpdates} {
		if cfg.Enabled(a) {
			t.Fatalf("the example must not enable %s", a)
		}
	}
	if cfg.MetricsInterval.Duration != 15*time.Second || cfg.ReportInterval.Duration != 6*time.Hour {
		t.Fatalf("intervals %v %v", cfg.MetricsInterval, cfg.ReportInterval)
	}
	if !strings.HasSuffix(cfg.StatePath(), "state.json") {
		t.Fatalf("state path %s", cfg.StatePath())
	}
}

func TestDefaultsAreSafe(t *testing.T) {
	cfg, err := Load(write(t, "server: http://127.0.0.1:7951\n"))
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.DryRun || len(cfg.EnabledActions()) != 0 {
		t.Fatalf("defaults must be dry-run with no actions: %+v", cfg)
	}
	if len(cfg.Updates.NeverUpgrade) == 0 {
		t.Fatal("kernel and NVIDIA driver must be protected by default")
	}
}

func TestValidationErrors(t *testing.T) {
	cases := map[string]string{
		"bad server":     "server: ftp://host\n",
		"unknown action": "actions:\n  run_shell: true\n",
		"bad service":    "services:\n  - name: \"x'; rm -rf /\"\n    kind: systemd\n",
		"bad kind":       "services:\n  - name: web\n    kind: cron\n",
		"duplicate":      "services:\n  - name: web\n    kind: systemd\n  - name: web\n    kind: docker\n",
		"empty step":     "pre_stop:\n  - name: x\n    command: []\n",
		"fast metrics":   "metrics_interval: 1s\n",
		"bad duration":   "metrics_interval: soon\n",
	}
	for name, content := range cases {
		if _, err := Load(write(t, content)); err == nil {
			t.Errorf("%s: expected an error", name)
		}
	}
}

func TestServiceTargetDefaultsToName(t *testing.T) {
	cfg, err := Load(write(t, "services:\n  - name: ollama\n    kind: docker\n"))
	if err != nil {
		t.Fatal(err)
	}
	s, ok := cfg.Service("ollama")
	if !ok || s.Target != "ollama" {
		t.Fatalf("service %+v", s)
	}
}

func TestDiskMonitorDefaultsAndLimits(t *testing.T) {
	cfg, err := Load(write(t, "server: http://example.invalid:7951\n"))
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.Disks.Enabled() || !cfg.Disks.TopUsersEnabled() || cfg.Disks.Smartctl != "smartctl" ||
		cfg.Disks.SMARTInterval.Duration != 10*time.Minute {
		t.Fatalf("defaults: %+v", cfg.Disks)
	}
	cfg, err = Load(write(t, "disks:\n  enabled: false\n  top_users: false\n  smart_interval: 30m\n"))
	if err != nil || cfg.Disks.Enabled() || cfg.Disks.TopUsersEnabled() || cfg.Disks.SMARTInterval.Duration != 30*time.Minute {
		t.Fatalf("overrides: %v %+v", err, cfg)
	}
	if _, err := Load(write(t, "disks:\n  smart_interval: 10s\n")); err == nil || !strings.Contains(err.Error(), "smart_interval") {
		t.Fatalf("a 10 s SMART interval must be refused: %v", err)
	}
}
