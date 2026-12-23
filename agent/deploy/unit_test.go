// Package deploy holds the files shipped next to the agent binary. This test pins the systemd unit's directives
// that decide whether apt and dpkg can work from the agent (D-65).
package deploy

import (
	"os"
	"strings"
	"testing"
)

func directives(t *testing.T) map[string]string {
	t.Helper()
	raw, err := os.ReadFile("teraops-agent.service")
	if err != nil {
		t.Fatal(err)
	}
	out := map[string]string{}
	for _, line := range strings.Split(strings.ReplaceAll(string(raw), "\r\n", "\n"), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") || strings.HasPrefix(line, "[") {
			continue
		}
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			t.Fatalf("not a directive: %q", line)
		}
		if _, dup := out[k]; dup {
			t.Fatalf("duplicate directive %s", k)
		}
		out[k] = v
	}
	return out
}

func TestUnitKeepsTheCapabilitiesAptNeeds(t *testing.T) {
	d := directives(t)
	// User=root together with NoNewPrivileges=true leaves the agent without CAP_SETUID: apt cannot drop to _apt.
	if _, ok := d["User"]; ok {
		t.Fatal("User= must not be set: the agent runs as root by default, and User=root + NoNewPrivileges drops CAP_SETUID")
	}
	// Anything that shrinks the capability sets or filters syscalls breaks apt, dpkg or SMART.
	for _, k := range []string{"CapabilityBoundingSet", "AmbientCapabilities", "SecureBits", "SystemCallFilter",
		"RestrictNamespaces", "PrivateDevices", "PrivateUsers", "DynamicUser", "ProtectSystem", "Group",
		"RestrictSUIDSGID", "ProtectKernelModules"} {
		if v, ok := d[k]; ok {
			t.Errorf("%s=%s must not be set (apt, dpkg and SMART need root with full capabilities)", k, v)
		}
	}
}

func TestUnitKeepsTheHardeningThatIsSafeForApt(t *testing.T) {
	d := directives(t)
	want := map[string]string{
		"NoNewPrivileges": "true", "ProtectHome": "read-only", "PrivateTmp": "true",
		"ProtectKernelTunables": "true", "ProtectControlGroups": "true", "LockPersonality": "true",
		"ExecStart": "/usr/local/bin/teraops-agent run --config /etc/teraops/agent.yaml", "Restart": "always",
	}
	for k, v := range want {
		if d[k] != v {
			t.Errorf("%s=%q, want %q", k, d[k], v)
		}
	}
}
