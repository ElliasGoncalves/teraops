// Package actions executes the allowlisted remote actions. Nothing outside this fixed list can run.
//
// Every action is first turned into a plan (a list of commands). In dry-run mode the plan is logged
// and reported as "would run" and nothing is executed.
package actions

import (
	"context"
	"fmt"
	"log/slog"
	"math"
	"strings"
	"time"
	"unicode/utf8"

	"teraops/agent/internal/config"
	"teraops/agent/internal/execx"
	"teraops/agent/internal/nvidia"
	"teraops/agent/internal/protocol"
	"teraops/agent/internal/updates"
)

// Step is one command of a plan.
type Step struct {
	Description string
	Name        string
	Args        []string
	Env         []string
	Timeout     time.Duration
	// ContinueOnError lets later steps run when this one fails (pre-stop steps).
	ContinueOnError bool
}

// Line renders the step as a command line for logs and results.
// Line renders the step like a shell command, with its extra environment first, so "would run" results and the
// audit log show exactly what a real run would execute.
func (s Step) Line() string {
	parts := append(append(append([]string{}, s.Env...), s.Name), s.Args...)
	return strings.TrimSpace(strings.Join(parts, " "))
}

// Executor runs actions for one device.
type Executor struct {
	Cfg         *config.Config
	Runner      execx.Runner
	GPU         *nvidia.Client
	Updates     *updates.Checker
	GOOS        string
	ForceDryRun bool
	Log         *slog.Logger
	// ProcStatus is the file the security-updates pre-flight reads capabilities from (default /proc/self/status).
	ProcStatus string
	// SetuidProbe checks that setuid bits can be set (default: on a temporary file). Overridable in tests.
	SetuidProbe func() error
}

// DryRun is true when either the config or the --dry-run flag asks for it.
func (e *Executor) DryRun() bool { return e.ForceDryRun || e.Cfg.DryRun }

// Supported reports whether an action can work on this OS.
func (e *Executor) Supported(action string) bool {
	switch action {
	case config.ActionApplySecurityUpdates:
		return e.GOOS == "linux"
	default:
		return true
	}
}

// Capabilities is what the agent announces to the server: enabled and supported actions only.
func (e *Executor) Capabilities() map[string]any {
	actions := []string{}
	for _, a := range e.Cfg.EnabledActions() {
		if e.Supported(a) {
			actions = append(actions, a)
		}
	}
	services := []map[string]string{}
	if e.Cfg.Enabled(config.ActionRestartService) {
		for _, s := range e.Cfg.Services {
			services = append(services, map[string]string{"name": s.Name, "kind": s.Kind})
		}
	}
	return map[string]any{"actions": actions, "services": services, "dry_run": e.DryRun()}
}

// Execute runs a verified command. The returned function (may be nil) must be called after the result
// has been sent: it performs the final shutdown or reboot so the server learns the outcome first.
func (e *Executor) Execute(ctx context.Context, cmd protocol.Command) (protocol.Result, func()) {
	res := protocol.Result{Type: "result", CommandID: cmd.ID, DryRun: e.DryRun()}
	if !e.Cfg.Enabled(cmd.Action) {
		res.Status, res.Message = "rejected", fmt.Sprintf("action %q is not enabled in agent.yaml", cmd.Action)
		return res, nil
	}
	if !e.Supported(cmd.Action) {
		res.Status, res.Message = "rejected", fmt.Sprintf("action %q is not supported on %s", cmd.Action, e.GOOS)
		return res, nil
	}
	checks := ""
	if cmd.Action == config.ActionApplySecurityUpdates {
		// Runs for dry-runs too, so a dry-run proves a real run can work (D-65).
		note, err := e.securityPreflight(ctx)
		if err != nil {
			res.Status, res.Message = "rejected", CapMessage(err.Error())
			res.Details = map[string]any{"checks": err.Error()}
			return res, nil
		}
		checks = note
	}
	plan, final, err := e.plan(ctx, cmd)
	if err != nil {
		res.Status, res.Message = "rejected", err.Error()
		return res, nil
	}
	lines := make([]string, 0, len(plan)+1)
	for _, s := range plan {
		lines = append(lines, s.Line())
	}
	if final != nil {
		lines = append(lines, final.Line())
	}
	if e.DryRun() {
		for _, l := range lines {
			e.Log.Info("dry-run: would run", "action", cmd.Action, "command", l)
		}
		res.Status = "succeeded"
		res.Message = withNote("would run: "+strings.Join(lines, " ; "), checks)
		res.Details = map[string]any{"commands": lines}
		if checks != "" {
			res.Details["checks"] = checks
		}
		return res, nil
	}
	outputs, failed := e.run(ctx, plan)
	res.Details = map[string]any{"commands": lines, "steps": outputs}
	if checks != "" {
		res.Details["checks"] = checks
	}
	if failed != "" {
		res.Status, res.Message = "failed", failed
		return res, nil
	}
	res.Status, res.Message = "succeeded", "done"
	if final == nil {
		return res, nil
	}
	res.Message = fmt.Sprintf("%s initiated", cmd.Action)
	step := *final
	return res, func() {
		e.Log.Warn("running final step", "command", step.Line())
		if _, err := e.runStep(context.Background(), step); err != nil {
			e.Log.Error("final step failed", "command", step.Line(), "error", err)
		}
	}
}

func (e *Executor) run(ctx context.Context, plan []Step) ([]map[string]any, string) {
	outputs := []map[string]any{}
	for _, s := range plan {
		out, err := e.runStep(ctx, s)
		entry := map[string]any{"command": s.Line(), "ok": err == nil}
		if out != "" {
			entry["output"] = tail(out, 800)
		}
		outputs = append(outputs, entry)
		if err != nil {
			e.Log.Warn("step failed", "command", s.Line(), "error", err)
			if !s.ContinueOnError {
				// The last lines of output say why ("E: ..."), not only "exit status 100".
				return outputs, failureMessage(fmt.Sprintf("%s failed: %v", s.Description, err), out, failureLines)
			}
		}
	}
	return outputs, ""
}

func (e *Executor) runStep(ctx context.Context, s Step) (string, error) {
	timeout := s.Timeout
	if timeout == 0 {
		timeout = 2 * time.Minute
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	e.Log.Info("running", "command", s.Line())
	res, err := e.Runner.Run(ctx, s.Env, s.Name, s.Args...)
	return strings.TrimSpace(res.Stdout + "\n" + res.Stderr), err
}

func (e *Executor) plan(ctx context.Context, cmd protocol.Command) ([]Step, *Step, error) {
	switch cmd.Action {
	case config.ActionShutdown, config.ActionReboot:
		return e.preStop(), e.powerStep(cmd.Action == config.ActionReboot), nil
	case config.ActionRestartService:
		name, _ := cmd.Params["name"].(string)
		svc, ok := e.Cfg.Service(name)
		if !ok {
			return nil, nil, fmt.Errorf("service %q is not listed in agent.yaml", name)
		}
		return []Step{e.restartStep(svc)}, nil, nil
	case config.ActionSetPowerLimit:
		return e.powerLimitPlan(ctx, cmd.Params)
	case config.ActionReduceAllGPUs:
		return e.reducePlan(ctx, cmd.Params)
	case config.ActionApplySecurityUpdates:
		return e.updatesPlan(ctx)
	default:
		return nil, nil, fmt.Errorf("unknown action %q", cmd.Action)
	}
}

func (e *Executor) preStop() []Step {
	steps := []Step{}
	for _, p := range e.Cfg.PreStop {
		steps = append(steps, Step{
			Description: "pre-stop " + p.Name, Name: p.Command[0], Args: p.Command[1:],
			Timeout: p.Timeout.Duration, ContinueOnError: true,
		})
	}
	return steps
}

func (e *Executor) powerStep(reboot bool) *Step {
	if e.GOOS == "windows" {
		flag, what := "/s", "shutdown"
		if reboot {
			flag, what = "/r", "reboot"
		}
		return &Step{Description: what, Name: "shutdown.exe",
			Args: []string{flag, "/t", "30", "/c", "TeraOps remote " + what}}
	}
	verb := "poweroff"
	if reboot {
		verb = "reboot"
	}
	return &Step{Description: verb, Name: "systemctl", Args: []string{verb}}
}

func (e *Executor) restartStep(s config.Service) Step {
	switch s.Kind {
	case "docker":
		return Step{Description: "restart container " + s.Name, Name: "docker", Args: []string{"restart", s.Target},
			Timeout: 3 * time.Minute}
	case "windows":
		// Target is validated in config (letters, digits, . _ @ -), so it cannot break out of the quotes.
		return Step{Description: "restart service " + s.Name, Name: "powershell.exe",
			Args:    []string{"-NoProfile", "-NonInteractive", "-Command", fmt.Sprintf("Restart-Service -Name '%s' -Force", s.Target)},
			Timeout: 3 * time.Minute}
	default:
		return Step{Description: "restart service " + s.Name, Name: "systemctl", Args: []string{"restart", s.Target},
			Timeout: 3 * time.Minute}
	}
}

func (e *Executor) gpus(ctx context.Context) ([]nvidia.GPU, error) {
	gpus, err := e.GPU.Query(ctx)
	if err != nil {
		return nil, fmt.Errorf("cannot read GPUs: %v", err)
	}
	if len(gpus) == 0 {
		return nil, fmt.Errorf("no NVIDIA GPU found")
	}
	return gpus, nil
}

func (e *Executor) powerLimitPlan(ctx context.Context, params map[string]any) ([]Step, *Step, error) {
	uuid, _ := params["gpu_uuid"].(string)
	wattsF, ok := params["watts"].(float64)
	if uuid == "" || !ok || wattsF != math.Trunc(wattsF) {
		return nil, nil, fmt.Errorf("gpu_uuid and integer watts are required")
	}
	watts := int(wattsF)
	gpus, err := e.gpus(ctx)
	if err != nil {
		return nil, nil, err
	}
	g, found := nvidia.FindByUUID(gpus, uuid)
	if !found {
		return nil, nil, fmt.Errorf("GPU %s not found on this device", uuid)
	}
	if err := nvidia.ValidateLimit(g, watts); err != nil {
		return nil, nil, err
	}
	return []Step{{Description: "set power limit", Name: e.GPU.Binary, Args: e.GPU.SetLimitArgs(uuid, watts)}}, nil, nil
}

func (e *Executor) reducePlan(ctx context.Context, params map[string]any) ([]Step, *Step, error) {
	pf, ok := params["percent"].(float64)
	if !ok || pf != math.Trunc(pf) || pf < 50 || pf > 100 {
		return nil, nil, fmt.Errorf("percent must be an integer between 50 and 100")
	}
	gpus, err := e.gpus(ctx)
	if err != nil {
		return nil, nil, err
	}
	steps := []Step{}
	for _, g := range gpus {
		watts, err := nvidia.ReducedLimit(g, int(pf))
		if err != nil {
			return nil, nil, err
		}
		steps = append(steps, Step{Description: "set power limit " + g.UUID, Name: e.GPU.Binary,
			Args: e.GPU.SetLimitArgs(g.UUID, watts)})
	}
	return steps, nil, nil
}

// aptEnv is added to the agent's environment for every apt-get step. NEEDRESTART_MODE=l makes needrestart (run by
// dpkg after upgrades on Ubuntu 22.04 and later) only list what needs a restart: in non-interactive mode it would
// otherwise restart services itself, including docker and containerd, taking every container down (D-64).
var aptEnv = []string{"DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=l", "LC_ALL=C"}

func (e *Executor) updatesPlan(ctx context.Context) ([]Step, *Step, error) {
	rep := e.Updates.Check(ctx)
	if rep.Error != "" {
		return nil, nil, fmt.Errorf("update check failed: %s", rep.Error)
	}
	pkgs := updates.SecurityPackages(rep.Items)
	steps := []Step{{Description: "refresh package lists", Name: "apt-get", Args: []string{"update", "-q"},
		Env: aptEnv, Timeout: 5 * time.Minute}}
	if len(pkgs) == 0 {
		return steps, nil, nil
	}
	args := []string{"install", "--only-upgrade", "-y", "-q", "-o", "Dpkg::Options::=--force-confdef",
		"-o", "Dpkg::Options::=--force-confold"}
	args = append(args, pkgs...)
	steps = append(steps, Step{Description: "install security updates", Name: "apt-get", Args: args, Env: aptEnv,
		Timeout: 30 * time.Minute})
	return steps, nil, nil
}

// MaxMessage is the longest result message the server accepts; a longer result would be dropped whole.
const MaxMessage = 1000

// failureLines is how many output lines of a failed step go into the result message.
const failureLines = 20

// CapMessage shortens a result message to MaxMessage. The full command lines stay in Details["commands"], which
// the server keeps with the command and in the audit log.
func CapMessage(s string) string { return capTo(s, MaxMessage) }

func capTo(s string, n int) string {
	if len(s) <= n {
		return s
	}
	const note = " … (shortened; full commands in the command details)"
	cut := n - len(note)
	if cut < 0 {
		cut = 0
	}
	for cut > 0 && !utf8.RuneStart(s[cut]) {
		cut--
	}
	return s[:cut] + note
}

func tail(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[len(s)-n:]
}
