package actions

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"strings"
	"unicode/utf8"

	"teraops/agent/internal/updates"
)

// Pre-flight checks for apply_security_updates (D-65). They run for dry-runs too, so a dry-run proves that a real
// run can work instead of only listing the commands.

// Capabilities apt and dpkg need as root: _apt privilege drop (SETUID, SETGID) and unpacking files with their
// owners and modes (CHOWN, DAC_OVERRIDE, FOWNER).
var aptCaps = []struct {
	bit  uint
	name string
}{{7, "CAP_SETUID"}, {6, "CAP_SETGID"}, {0, "CAP_CHOWN"}, {1, "CAP_DAC_OVERRIDE"}, {3, "CAP_FOWNER"}}

// MissingCaps lists the apt capabilities absent from the CapEff line of /proc/<pid>/status.
func MissingCaps(status string) ([]string, error) {
	for _, line := range strings.Split(status, "\n") {
		if !strings.HasPrefix(line, "CapEff:") {
			continue
		}
		eff, err := strconv.ParseUint(strings.TrimSpace(strings.TrimPrefix(line, "CapEff:")), 16, 64)
		if err != nil {
			return nil, fmt.Errorf("unreadable CapEff: %w", err)
		}
		missing := []string{}
		for _, c := range aptCaps {
			if eff&(1<<c.bit) == 0 {
				missing = append(missing, c.name)
			}
		}
		return missing, nil
	}
	return nil, fmt.Errorf("no CapEff line")
}

// setuidProbe sets the setuid bit on a temporary file, as dpkg does when it unpacks login, sudo or passwd. A
// systemd unit with RestrictSUIDSGID=true makes this fail with "operation not permitted".
func setuidProbe() error {
	f, err := os.CreateTemp("", "teraops-setuid-probe-")
	if err != nil {
		return err
	}
	name := f.Name()
	_ = f.Close()
	defer os.Remove(name)
	return os.Chmod(name, 0o700|os.ModeSetuid)
}

func (e *Executor) securityPreflight(ctx context.Context) (string, error) {
	statusPath := e.ProcStatus
	if statusPath == "" {
		statusPath = "/proc/self/status"
	}
	raw, err := os.ReadFile(statusPath)
	if err != nil {
		return "", fmt.Errorf("cannot read the agent's capabilities: %v", err)
	}
	missing, err := MissingCaps(string(raw))
	if err != nil {
		return "", fmt.Errorf("cannot read the agent's capabilities: %v", err)
	}
	if len(missing) > 0 {
		return "", fmt.Errorf("apt cannot run from this agent: it lacks %s (apt drops to the _apt user for "+
			"downloads). The systemd unit probably sets both User=root and NoNewPrivileges=true: remove User=root, "+
			"see docs/agent.md", strings.Join(missing, ", "))
	}
	probe := e.SetuidProbe
	if probe == nil {
		probe = setuidProbe
	}
	if err := probe(); err != nil {
		return "", fmt.Errorf("dpkg cannot set setuid bits from this agent (%v): packages such as login, sudo or "+
			"passwd would fail half-way. The systemd unit probably sets RestrictSUIDSGID=true: remove it, see "+
			"docs/agent.md", err)
	}
	installed, err := e.Updates.Installed(ctx)
	if err != nil {
		return "", fmt.Errorf("cannot list installed packages (dpkg-query failed): %v", err)
	}
	holds := e.Updates.Holds(ctx)
	if notHeld := updates.NotHeld(installed, holds); len(notHeld) > 0 {
		return "", fmt.Errorf("kernel/NVIDIA packages are not held — hold them first: sudo apt-mark hold %s",
			strings.Join(notHeld, " "))
	}
	guarded, nvidia := 0, false
	for _, name := range installed {
		if updates.MustHold(name) {
			guarded++
			nvidia = nvidia || strings.Contains(name, "nvidia")
		}
	}
	held := fmt.Sprintf("kernel and NVIDIA packages held (%d)", guarded)
	if !nvidia {
		held = fmt.Sprintf("kernel packages held (%d; no NVIDIA driver installed)", guarded)
	}
	return "checks passed: " + held + ", apt can drop privileges, setuid bits allowed", nil
}

// failureMessage is "<step> failed: <error>" followed by the last lines of the step's output, shortened from the
// start so the header and the most recent lines fit in MaxMessage.
func failureMessage(header, output string, lines int) string {
	output = strings.TrimSpace(output)
	if output == "" {
		return CapMessage(header)
	}
	all := strings.Split(output, "\n")
	if len(all) > lines {
		all = all[len(all)-lines:]
	}
	body := strings.Join(all, "\n")
	budget := MaxMessage - len(header) - 1
	if budget <= 0 {
		return CapMessage(header)
	}
	if len(body) > budget {
		const more = "…"
		cut := len(body) - (budget - len(more))
		for cut < len(body) && !utf8.RuneStart(body[cut]) {
			cut++
		}
		body = more + body[cut:]
	}
	return header + "\n" + body
}

// withNote appends a line (the pre-flight result) after a message, shortening the message so the note survives.
func withNote(msg, note string) string {
	if note == "" {
		return CapMessage(msg)
	}
	tail := "\n" + note
	if len(tail) >= MaxMessage {
		return CapMessage(note)
	}
	return capTo(msg, MaxMessage-len(tail)) + tail
}
