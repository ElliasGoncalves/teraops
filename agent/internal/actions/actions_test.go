package actions

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"teraops/agent/internal/config"
	"teraops/agent/internal/execx"
	"teraops/agent/internal/nvidia"
	"teraops/agent/internal/protocol"
	"teraops/agent/internal/updates"
)

const gpuCSV = `0, GPU-aaaa, NVIDIA GeForce RTX 3070, 70, 109, 110, 100, 240, 220, 98, 7000, 8192, 50, 550.1
1, GPU-bbbb, NVIDIA GeForce GTX 1660 SUPER, 60, 78, 80, 70, 140, 125, 99, 5000, 6144, 40, 550.1
`

const aptList = `openssl/noble-updates,noble-security 3.0.13-0ubuntu3.5 amd64 [upgradable from: 3.0.13-0ubuntu3.4]
linux-image-generic/noble-security 6.8.0-51.52 amd64 [upgradable from: 6.8.0-50.51]
vim/noble-updates 2:9.1-7.6 amd64 [upgradable from: 2:9.1-7.5]
`

func newExec(t *testing.T, goos string, dryRun bool, enabled ...string) (*Executor, *execx.Fake) {
	t.Helper()
	cfg := config.Default()
	cfg.DryRun = dryRun
	for _, a := range enabled {
		cfg.Actions[a] = true
	}
	cfg.Services = []config.Service{{Name: "ollama", Kind: "docker", Target: "ollama"},
		{Name: "web", Kind: "systemd", Target: "nginx.service"}, {Name: "spooler", Kind: "windows"}}
	cfg.PreStop = []config.Step{
		{Name: "ai stack", Command: []string{"docker", "compose", "-f", "/opt/ai/compose.yml", "stop"},
			Timeout: config.Duration{Duration: 50 * time.Millisecond}},
		{Name: "flush", Command: []string{"sync"}},
	}
	if err := cfg.Validate(); err != nil {
		t.Fatal(err)
	}
	fake := execx.NewFake()
	fake.Responses["nvidia-smi --query-gpu"] = execx.Result{Stdout: gpuCSV}
	fake.Responses["apt list --upgradable"] = execx.Result{Stdout: aptList}
	fake.Responses["dpkg-query -W"] = execx.Result{Stdout: "ii  openssl\nii  vim\n"}
	return &Executor{
		Cfg: cfg, Runner: fake, GOOS: goos,
		GPU:         &nvidia.Client{Runner: fake, Binary: "nvidia-smi"},
		Updates:     &updates.Checker{Runner: fake, GOOS: goos, NeverUpgrade: cfg.Updates.NeverUpgrade},
		Log:         slog.New(slog.NewTextHandler(io.Discard, nil)),
		ProcStatus:  procStatus(t, fullCaps),
		SetuidProbe: func() error { return nil },
	}, fake
}

func cmd(action string, params map[string]any) protocol.Command {
	return protocol.Command{V: 1, ID: "cmd_1", DeviceID: "dev_1", Action: action, Params: params, Nonce: "n"}
}

// Capability sets as /proc/<pid>/status shows them: everything, and what the agent had under the old unit
// (User=root + NoNewPrivileges=true: CAP_SETUID, bit 7, missing).
const (
	fullCaps   = "000001ffffffffff"
	brokenCaps = "000001ffffffff7f"
)

func procStatus(t *testing.T, capEff string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "status")
	body := "Name:\tteraops-agent\nCapInh:\t0000000000200100\nCapPrm:\t" + capEff + "\nCapEff:\t" + capEff + "\nNoNewPrivs:\t1\n"
	if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

func mutating(lines []string) []string {
	out := []string{}
	for _, l := range lines {
		// Read-only queries: GPU state, pending updates, holds and cached package descriptions.
		if !strings.HasPrefix(l, "nvidia-smi --query-gpu") && !strings.HasPrefix(l, "apt list") &&
			!strings.HasPrefix(l, "apt-mark showhold") && !strings.HasPrefix(l, "apt-cache show ") &&
			!strings.HasPrefix(l, "dpkg-query ") {
			out = append(out, l)
		}
	}
	return out
}

func TestDisabledActionIsRejected(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionReboot)
	res, after := e.Execute(context.Background(), cmd(config.ActionShutdown, nil))
	if res.Status != "rejected" || after != nil || len(fake.Lines()) != 0 {
		t.Fatalf("got %+v calls=%v", res, fake.Lines())
	}
}

func TestDryRunExecutesNothing(t *testing.T) {
	e, fake := newExec(t, "linux", true, config.AllActions...)
	for _, c := range []protocol.Command{
		cmd(config.ActionShutdown, nil),
		cmd(config.ActionReboot, nil),
		cmd(config.ActionRestartService, map[string]any{"name": "ollama"}),
		cmd(config.ActionSetPowerLimit, map[string]any{"gpu_uuid": "GPU-aaaa", "watts": float64(150)}),
		cmd(config.ActionReduceAllGPUs, map[string]any{"percent": float64(70)}),
		cmd(config.ActionApplySecurityUpdates, nil),
	} {
		res, after := e.Execute(context.Background(), c)
		if res.Status != "succeeded" || !res.DryRun || after != nil || !strings.HasPrefix(res.Message, "would run: ") {
			t.Fatalf("%s: %+v", c.Action, res)
		}
	}
	if m := mutating(fake.Lines()); len(m) != 0 {
		t.Fatalf("dry run executed commands: %v", m)
	}
}

func TestForceDryRunOverridesConfig(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionShutdown)
	e.ForceDryRun = true
	res, after := e.Execute(context.Background(), cmd(config.ActionShutdown, nil))
	if !res.DryRun || after != nil || len(fake.Lines()) != 0 {
		t.Fatalf("got %+v %v", res, fake.Lines())
	}
	if e.Capabilities()["dry_run"] != true {
		t.Fatal("capabilities must report dry run")
	}
}

func TestShutdownRunsPreStopThenPowerOffAfterResult(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionShutdown)
	fake.Delay["docker compose"] = time.Second // longer than its 50 ms timeout
	fake.Errors["docker compose"] = errors.New("timeout")
	res, after := e.Execute(context.Background(), cmd(config.ActionShutdown, nil))
	if res.Status != "succeeded" || after == nil {
		t.Fatalf("got %+v", res)
	}
	// Pre-stop steps ran (the timed-out one did not block the next) but the machine is not off yet.
	want := []string{"docker compose -f /opt/ai/compose.yml stop", "sync"}
	if !reflect.DeepEqual(fake.Lines(), want) {
		t.Fatalf("calls before result: %v", fake.Lines())
	}
	after()
	want = append(want, "systemctl poweroff")
	if !reflect.DeepEqual(fake.Lines(), want) {
		t.Fatalf("calls after result: %v", fake.Lines())
	}
}

func TestWindowsRebootUsesShutdownExe(t *testing.T) {
	e, fake := newExec(t, "windows", false, config.ActionReboot)
	e.Cfg.PreStop = nil
	_, after := e.Execute(context.Background(), cmd(config.ActionReboot, nil))
	after()
	if got := fake.Lines(); len(got) != 1 || got[0] != "shutdown.exe /r /t 30 /c TeraOps remote reboot" {
		t.Fatalf("got %v", got)
	}
}

func TestRestartServiceOnlyConfigured(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionRestartService)
	res, _ := e.Execute(context.Background(), cmd(config.ActionRestartService, map[string]any{"name": "sshd"}))
	if res.Status != "rejected" {
		t.Fatalf("unknown service must be rejected: %+v", res)
	}
	res, _ = e.Execute(context.Background(), cmd(config.ActionRestartService, map[string]any{"name": "web"}))
	res2, _ := e.Execute(context.Background(), cmd(config.ActionRestartService, map[string]any{"name": "ollama"}))
	if res.Status != "succeeded" || res2.Status != "succeeded" {
		t.Fatalf("%+v %+v", res, res2)
	}
	want := []string{"systemctl restart nginx.service", "docker restart ollama"}
	if !reflect.DeepEqual(fake.Lines(), want) {
		t.Fatalf("got %v", fake.Lines())
	}
}

func TestPowerLimitValidatedAgainstCard(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionSetPowerLimit)
	res, _ := e.Execute(context.Background(), cmd(config.ActionSetPowerLimit,
		map[string]any{"gpu_uuid": "GPU-aaaa", "watts": float64(300)}))
	if res.Status != "rejected" || !strings.Contains(res.Message, "outside 100-240") {
		t.Fatalf("got %+v", res)
	}
	res, _ = e.Execute(context.Background(), cmd(config.ActionSetPowerLimit,
		map[string]any{"gpu_uuid": "GPU-zzzz", "watts": float64(150)}))
	if res.Status != "rejected" {
		t.Fatalf("unknown GPU: %+v", res)
	}
	res, _ = e.Execute(context.Background(), cmd(config.ActionSetPowerLimit,
		map[string]any{"gpu_uuid": "GPU-aaaa", "watts": 150.5}))
	if res.Status != "rejected" {
		t.Fatalf("fractional watts: %+v", res)
	}
	res, _ = e.Execute(context.Background(), cmd(config.ActionSetPowerLimit,
		map[string]any{"gpu_uuid": "GPU-aaaa", "watts": float64(150)}))
	if res.Status != "succeeded" {
		t.Fatalf("got %+v", res)
	}
	if m := mutating(fake.Lines()); !reflect.DeepEqual(m, []string{"nvidia-smi -i GPU-aaaa -pl 150"}) {
		t.Fatalf("got %v", m)
	}
}

func TestReduceAllGPUs(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionReduceAllGPUs)
	res, _ := e.Execute(context.Background(), cmd(config.ActionReduceAllGPUs, map[string]any{"percent": float64(70)}))
	if res.Status != "succeeded" {
		t.Fatalf("got %+v", res)
	}
	want := []string{"nvidia-smi -i GPU-aaaa -pl 154", "nvidia-smi -i GPU-bbbb -pl 88"}
	if m := mutating(fake.Lines()); !reflect.DeepEqual(m, want) {
		t.Fatalf("got %v", m)
	}
	res, _ = e.Execute(context.Background(), cmd(config.ActionReduceAllGPUs, map[string]any{"percent": float64(20)}))
	if res.Status != "rejected" {
		t.Fatalf("percent below 50 must be rejected: %+v", res)
	}
}

func TestNoGPUIsGraceful(t *testing.T) {
	e, fake := newExec(t, "linux", true, config.ActionReduceAllGPUs)
	fake.Missing["nvidia-smi"] = true
	res, _ := e.Execute(context.Background(), cmd(config.ActionReduceAllGPUs, map[string]any{"percent": float64(80)}))
	if res.Status != "rejected" || !strings.Contains(res.Message, "cannot read GPUs") {
		t.Fatalf("got %+v", res)
	}
}

func TestSecurityUpdatesOnlySecurityAndNeverKernel(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionApplySecurityUpdates)
	res, _ := e.Execute(context.Background(), cmd(config.ActionApplySecurityUpdates, nil))
	if res.Status != "succeeded" {
		t.Fatalf("got %+v", res)
	}
	m := mutating(fake.Lines())
	if len(m) != 2 || m[0] != "apt-get update -q" {
		t.Fatalf("got %v", m)
	}
	// The result details list each command with its environment, exactly as it ran.
	cmds, _ := res.Details["commands"].([]string)
	if len(cmds) != 2 || !strings.HasPrefix(cmds[1], "DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l LC_ALL=C apt-get install") {
		t.Fatalf("commands %v", res.Details["commands"])
	}
	if !strings.HasSuffix(m[1], "--force-confold openssl") || strings.Contains(m[1], "linux-image") || strings.Contains(m[1], "vim") {
		t.Fatalf("install line %q", m[1])
	}
	for _, c := range fake.Calls {
		if c.Name == "apt-get" && !reflect.DeepEqual(c.Env, []string{"DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=l", "LC_ALL=C"}) {
			t.Fatalf("apt-get env %v", c.Env)
		}
	}
}

// needrestart must only list services: a real run must never restart docker or containerd (D-64).
func TestSecurityUpdatesDryRunShowsTheEnvironment(t *testing.T) {
	e, fake := newExec(t, "linux", true, config.ActionApplySecurityUpdates)
	res, _ := e.Execute(context.Background(), cmd(config.ActionApplySecurityUpdates, nil))
	env := "DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l LC_ALL=C "
	want := "would run: " + env + "apt-get update -q ; " + env +
		"apt-get install --only-upgrade -y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold openssl"
	want += "\nchecks passed: kernel packages held (0; no NVIDIA driver installed), apt can drop privileges, setuid bits allowed"
	if res.Status != "succeeded" || res.Message != want {
		t.Fatalf("got %q\nwant %q", res.Message, want)
	}
	if m := mutating(fake.Lines()); len(m) != 0 {
		t.Fatalf("dry run ran %v", m)
	}
	cmds, _ := res.Details["commands"].([]string)
	if len(cmds) != 2 || !strings.HasPrefix(cmds[1], env+"apt-get install") {
		t.Fatalf("details %v", res.Details)
	}
}

func TestLongResultMessagesAreCappedForTheServer(t *testing.T) {
	long := "would run: " + strings.Repeat("libexample-package ", 80)
	got := CapMessage(long)
	if len(got) > MaxMessage || !strings.HasSuffix(got, "full commands in the command details)") || !strings.HasPrefix(got, "would run: ") {
		t.Fatalf("len %d: %q", len(got), got)
	}
	if CapMessage("would run: x") != "would run: x" {
		t.Fatal("short messages must stay as they are")
	}
	// Never cut inside a multi-byte character.
	if !utf8.ValidString(CapMessage(strings.Repeat("é", 900))) {
		t.Fatal("invalid UTF-8")
	}
}

// The production bug: apt's download method could not drop to _apt and the result only said "exit status 100".
func TestFailedStepReportsTheLastLinesOfOutput(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionApplySecurityUpdates)
	var stderr strings.Builder
	for i := 1; i <= 30; i++ {
		fmt.Fprintf(&stderr, "Get:%d http://archive.example.com noble-security InRelease\n", i)
	}
	stderr.WriteString("E: seteuid 42 failed - seteuid (1: Operation not permitted)\n" +
		"E: Method https has died unexpectedly!\nE: Sub-process https returned an error code (112)")
	fake.Responses["apt-get update"] = execx.Result{Stderr: stderr.String(), ExitCode: 100}
	fake.Errors["apt-get update"] = errors.New("exit status 100")
	res, _ := e.Execute(context.Background(), cmd(config.ActionApplySecurityUpdates, nil))
	if res.Status != "failed" || !strings.HasPrefix(res.Message, "refresh package lists failed: exit status 100\n") {
		t.Fatalf("got %+v", res)
	}
	if !strings.HasSuffix(res.Message, "E: Sub-process https returned an error code (112)") ||
		!strings.Contains(res.Message, "E: seteuid 42 failed") {
		t.Fatalf("message %q", res.Message)
	}
	// At most the last 20 lines, shortened from the start to fit the server's limit.
	if n := strings.Count(res.Message, "\n"); n < 10 || n > 20 || len(res.Message) > MaxMessage {
		t.Fatalf("want header + up to 20 lines within %d bytes, got %d lines, %d bytes", MaxMessage, n, len(res.Message))
	}
	if strings.Contains(res.Message, "Get:1 ") {
		t.Fatal("old lines must be dropped first")
	}
	if m := mutating(fake.Lines()); len(m) != 1 {
		t.Fatalf("must stop after the failed step, ran %v", m)
	}
}

func TestFailureMessageKeepsTheNewestLinesWithinTheLimit(t *testing.T) {
	long := strings.Repeat("x", 300)
	out := strings.Repeat(long+"\n", 10) + "E: the real reason"
	got := failureMessage("install security updates failed: exit status 100", out, 20)
	if len(got) > MaxMessage || !strings.HasPrefix(got, "install security updates failed: exit status 100\n…") ||
		!strings.HasSuffix(got, "E: the real reason") {
		t.Fatalf("len %d: %q", len(got), got)
	}
	if failureMessage("x failed: boom", "  ", 20) != "x failed: boom" {
		t.Fatal("no output: header only")
	}
}

func TestPreflightRefusesWithoutCapSetuid(t *testing.T) {
	for _, dry := range []bool{true, false} {
		e, fake := newExec(t, "linux", dry, config.ActionApplySecurityUpdates)
		e.ProcStatus = procStatus(t, brokenCaps)
		res, _ := e.Execute(context.Background(), cmd(config.ActionApplySecurityUpdates, nil))
		if res.Status != "rejected" || !strings.Contains(res.Message, "lacks CAP_SETUID") ||
			!strings.Contains(res.Message, "remove User=root") {
			t.Fatalf("dry=%v got %+v", dry, res)
		}
		if m := mutating(fake.Lines()); len(m) != 0 {
			t.Fatalf("ran %v", m)
		}
	}
	missing, err := MissingCaps("CapEff:\t000001ffffffff7f\n")
	if err != nil || strings.Join(missing, ",") != "CAP_SETUID" {
		t.Fatalf("got %v %v", missing, err)
	}
}

func TestPreflightRefusesWhenSetuidBitsAreBlocked(t *testing.T) {
	e, _ := newExec(t, "linux", true, config.ActionApplySecurityUpdates)
	e.SetuidProbe = func() error { return errors.New("operation not permitted") }
	res, _ := e.Execute(context.Background(), cmd(config.ActionApplySecurityUpdates, nil))
	if res.Status != "rejected" || !strings.Contains(res.Message, "RestrictSUIDSGID") {
		t.Fatalf("got %+v", res)
	}
}

func TestHoldGuard(t *testing.T) {
	installed := "ii  linux-generic\nii  linux-image-generic\nii  linux-headers-generic\nii  nvidia-driver-550\n" +
		"ii  libnvidia-compute-550\nii  nvidia-container-toolkit\nii  openssl\n"
	all := "linux-generic\nlinux-image-generic\nlinux-headers-generic\nnvidia-driver-550\nlibnvidia-compute-550\nnvidia-container-toolkit\n"
	cases := []struct {
		name, installed, holds, status, text string
	}{
		{"everything held", installed, all, "succeeded", "checks passed: kernel and NVIDIA packages held (6)"},
		{"driver not held", installed, "linux-generic\nlinux-image-generic\nlinux-headers-generic\n", "rejected",
			"kernel/NVIDIA packages are not held — hold them first: sudo apt-mark hold libnvidia-compute-550 nvidia-container-toolkit nvidia-driver-550"},
		{"kernel not held", installed, "nvidia-driver-550\nlibnvidia-compute-550\nnvidia-container-toolkit\n", "rejected",
			"hold them first: sudo apt-mark hold linux-generic linux-headers-generic linux-image-generic"},
		{"no NVIDIA installed", "ii  linux-generic\nii  openssl\n", "linux-generic\n", "succeeded",
			"checks passed: kernel packages held (1; no NVIDIA driver installed)"},
	}
	for _, c := range cases {
		for _, dry := range []bool{true, false} {
			e, fake := newExec(t, "linux", dry, config.ActionApplySecurityUpdates)
			fake.Responses["dpkg-query -W"] = execx.Result{Stdout: c.installed}
			fake.Responses["apt-mark showhold"] = execx.Result{Stdout: c.holds}
			res, _ := e.Execute(context.Background(), cmd(config.ActionApplySecurityUpdates, nil))
			if res.Status != c.status {
				t.Fatalf("%s dry=%v: got %+v", c.name, dry, res)
			}
			text := res.Message
			if res.Status == "succeeded" {
				text, _ = res.Details["checks"].(string)
			}
			if !strings.Contains(text, c.text) {
				t.Fatalf("%s dry=%v: %q does not contain %q", c.name, dry, text, c.text)
			}
			if res.Status == "rejected" && len(mutating(fake.Lines())) != 0 {
				t.Fatalf("%s: refused runs must not run apt-get", c.name)
			}
			if dry && res.Status == "succeeded" && !strings.Contains(res.Message, "\n"+c.text) {
				t.Fatalf("%s: the dry-run text must include the checks: %q", c.name, res.Message)
			}
		}
	}
}

func TestStepLineWithoutEnvironmentIsUnchanged(t *testing.T) {
	s := Step{Name: "nvidia-smi", Args: []string{"-i", "GPU-x", "-pl", "105"}}
	if s.Line() != "nvidia-smi -i GPU-x -pl 105" {
		t.Fatalf("got %q", s.Line())
	}
}

func TestSecurityUpdatesNotOnWindows(t *testing.T) {
	e, _ := newExec(t, "windows", false, config.ActionApplySecurityUpdates)
	res, _ := e.Execute(context.Background(), cmd(config.ActionApplySecurityUpdates, nil))
	if res.Status != "rejected" {
		t.Fatalf("got %+v", res)
	}
	caps := e.Capabilities()["actions"].([]string)
	if len(caps) != 0 {
		t.Fatalf("windows must not announce apply_security_updates: %v", caps)
	}
}

func TestFailedStepReportsFailure(t *testing.T) {
	e, fake := newExec(t, "linux", false, config.ActionRestartService)
	fake.Errors["docker restart"] = errors.New("exit status 1")
	fake.Responses["docker restart"] = execx.Result{Stderr: "No such container: ollama"}
	res, _ := e.Execute(context.Background(), cmd(config.ActionRestartService, map[string]any{"name": "ollama"}))
	if res.Status != "failed" || !strings.Contains(res.Message, "restart container ollama failed") {
		t.Fatalf("got %+v", res)
	}
}

// TestRealPreflight runs the capability and setuid checks against the real process, for checking a systemd unit
// by hand: TERAOPS_REAL_PREFLIGHT=1 ./actions.test -test.run TestRealPreflight -test.v
func TestRealPreflight(t *testing.T) {
	if os.Getenv("TERAOPS_REAL_PREFLIGHT") == "" {
		t.Skip("set TERAOPS_REAL_PREFLIGHT=1 to check the real process")
	}
	e, _ := newExec(t, "linux", true, config.ActionApplySecurityUpdates)
	e.ProcStatus, e.SetuidProbe = "", nil // the defaults: /proc/self/status and a real chmod u+s
	note, err := e.securityPreflight(context.Background())
	t.Logf("preflight: note=%q err=%v", note, err)
	if err != nil {
		t.Fail()
	}
}
