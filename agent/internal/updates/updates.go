// Package updates lists pending OS updates (read-only) and applies Linux security updates on request.
package updates

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"regexp"
	"sort"
	"strings"
	"time"

	"teraops/agent/internal/execx"
)

// Item is one pending update.
type Item struct {
	Name        string `json:"name"`
	Category    string `json:"category"` // security, driver, feature, other
	Description string `json:"description"`
	Version     string `json:"version"`
	Held        bool   `json:"held"` // on hold or protected: never installed by TeraOps
}

// Report is the result of a check.
type Report struct {
	Source         string `json:"source"`
	Items          []Item `json:"items"`
	Error          string `json:"error,omitempty"`
	RebootRequired bool   `json:"reboot_required"`
}

// Checker finds pending updates for one OS.
type Checker struct {
	Runner       execx.Runner
	GOOS         string
	NeverUpgrade []string
	// RebootFlag is the Debian/Ubuntu reboot-required marker (overridable in tests).
	RebootFlag string
}

// Check returns the pending updates. Errors are reported inside the Report.
func (c *Checker) Check(ctx context.Context) Report {
	switch c.GOOS {
	case "linux":
		return c.checkApt(ctx)
	case "windows":
		return c.checkWindows(ctx)
	default:
		return Report{Source: "none", Items: []Item{}, Error: "update check not supported on " + c.GOOS}
	}
}

// --- Linux (apt) ---

var aptLine = regexp.MustCompile(`^(\S+?)/(\S+)\s+(\S+)\s+\S+(?:\s+\[upgradable from:\s*([^\]]+)\])?`)
var driverName = regexp.MustCompile(`(?i)(nvidia|firmware|microcode)`)

func (c *Checker) checkApt(ctx context.Context) Report {
	rep := Report{Source: "apt", Items: []Item{}}
	if _, err := c.Runner.LookPath("apt"); err != nil {
		rep.Source, rep.Error = "none", "apt not found (only Debian/Ubuntu are supported)"
		return rep
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	res, err := c.Runner.Run(ctx, []string{"LC_ALL=C"}, "apt", "list", "--upgradable")
	if err != nil {
		rep.Error = "apt list failed"
		return rep
	}
	holds := c.holds(ctx)
	rep.Items = ParseAptList(res.Stdout, holds, c.NeverUpgrade)
	flag := c.RebootFlag
	if flag == "" {
		flag = "/var/run/reboot-required"
	}
	if _, err := os.Stat(flag); err == nil {
		rep.RebootRequired = true
	}
	return rep
}

func (c *Checker) holds(ctx context.Context) map[string]bool {
	out := map[string]bool{}
	res, err := c.Runner.Run(ctx, []string{"LC_ALL=C"}, "apt-mark", "showhold")
	if err != nil {
		return out
	}
	for _, line := range strings.Split(res.Stdout, "\n") {
		if name := strings.TrimSpace(line); name != "" {
			out[name] = true
		}
	}
	return out
}

// ParseAptList parses `apt list --upgradable` output.
func ParseAptList(output string, holds map[string]bool, never []string) []Item {
	items := []Item{}
	for _, line := range strings.Split(output, "\n") {
		line = strings.TrimSpace(line)
		m := aptLine.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		name, suites, version, from := m[1], m[2], m[3], strings.TrimSpace(m[4])
		category := "other"
		switch {
		case strings.Contains(suites, "-security") || strings.Contains(suites, "/security"):
			category = "security"
		case driverName.MatchString(name):
			category = "driver"
		case strings.Contains(suites, "backports"):
			category = "feature"
		}
		desc := fmt.Sprintf("%s %s from %s", name, version, suites)
		if from != "" {
			desc = fmt.Sprintf("%s %s -> %s (%s)", name, from, version, suites)
		}
		items = append(items, Item{
			Name: name, Category: category, Description: truncate(desc, 380), Version: version,
			Held: holds[name] || Protected(name, never),
		})
	}
	sort.Slice(items, func(i, j int) bool { return items[i].Name < items[j].Name })
	return items
}

// Protected reports whether a package matches a never-upgrade pattern.
func Protected(name string, patterns []string) bool {
	for _, p := range patterns {
		if ok, _ := path.Match(p, name); ok {
			return true
		}
	}
	return false
}

// SecurityPackages returns the security updates that may be installed (not held, not protected).
func SecurityPackages(items []Item) []string {
	out := []string{}
	for _, it := range items {
		if it.Category == "security" && !it.Held {
			out = append(out, it.Name)
		}
	}
	return out
}

// --- Windows (Windows Update Agent, read-only search) ---

// WindowsScript searches Windows Update without installing anything. It works without admin rights.
const WindowsScript = `$ErrorActionPreference = 'Stop'
$session = New-Object -ComObject Microsoft.Update.Session
$searcher = $session.CreateUpdateSearcher()
$result = $searcher.Search("IsInstalled=0 and IsHidden=0")
$items = @()
foreach ($u in $result.Updates) {
  $items += [pscustomobject]@{
    title = [string]$u.Title
    categories = @($u.Categories | ForEach-Object { [string]$_.Name })
    severity = [string]$u.MsrcSeverity
    kb = @($u.KBArticleIDs | ForEach-Object { [string]$_ })
    type = [int]$u.Type
  }
}
$reboot = $false
try { $reboot = [bool](New-Object -ComObject Microsoft.Update.SystemInfo).RebootRequired } catch {}
ConvertTo-Json -InputObject ([pscustomobject]@{ updates = $items; reboot_required = $reboot }) -Depth 4 -Compress`

type winUpdate struct {
	Title      string   `json:"title"`
	Categories []string `json:"categories"`
	Severity   string   `json:"severity"`
	KB         []string `json:"kb"`
	Type       int      `json:"type"`
}

type winResult struct {
	Updates        []winUpdate `json:"updates"`
	RebootRequired bool        `json:"reboot_required"`
}

func (c *Checker) checkWindows(ctx context.Context) Report {
	rep := Report{Source: "windows_update", Items: []Item{}}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Minute)
	defer cancel()
	res, err := c.Runner.Run(ctx, nil, "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
		"Bypass", "-Command", WindowsScript)
	if err != nil {
		rep.Error = "Windows Update search failed"
		if strings.TrimSpace(res.Stderr) != "" {
			rep.Error += ": " + truncate(firstLine(res.Stderr), 200)
		}
		return rep
	}
	items, reboot, err := ParseWindows(res.Stdout)
	if err != nil {
		rep.Error = "could not read Windows Update result"
		return rep
	}
	rep.Items, rep.RebootRequired = items, reboot
	return rep
}

// ParseWindows converts the script output into items.
func ParseWindows(output string) ([]Item, bool, error) {
	var r winResult
	text := strings.TrimSpace(output)
	if text == "" {
		return []Item{}, false, nil
	}
	if err := json.Unmarshal([]byte(text), &r); err != nil {
		return nil, false, err
	}
	items := []Item{}
	for _, u := range r.Updates {
		category := "other"
		cats := strings.ToLower(strings.Join(u.Categories, "|"))
		switch {
		case strings.Contains(cats, "security") || u.Severity != "":
			category = "security"
		case strings.Contains(cats, "driver") || u.Type == 2:
			category = "driver"
		case strings.Contains(cats, "feature") || strings.Contains(cats, "upgrade"):
			category = "feature"
		}
		name := u.Title
		if len(u.KB) > 0 {
			name = "KB" + u.KB[0]
		}
		desc := u.Title
		if u.Severity != "" {
			desc = fmt.Sprintf("%s (severity: %s)", u.Title, u.Severity)
		}
		items = append(items, Item{Name: truncate(name, 190), Category: category, Description: truncate(desc, 380)})
	}
	return items, r.RebootRequired, nil
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n]
}

func firstLine(s string) string {
	s = strings.TrimSpace(s)
	if i := strings.IndexByte(s, '\n'); i >= 0 {
		return strings.TrimSpace(s[:i])
	}
	return s
}
