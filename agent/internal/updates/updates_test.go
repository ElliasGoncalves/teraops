package updates

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"testing"

	"teraops/agent/internal/config"
	"teraops/agent/internal/execx"
)

const aptOutput = `Listing... Done
openssl/noble-updates,noble-security 3.0.13-0ubuntu3.5 amd64 [upgradable from: 3.0.13-0ubuntu3.4]
libssl3t64/noble-updates,noble-security 3.0.13-0ubuntu3.5 amd64 [upgradable from: 3.0.13-0ubuntu3.4]
linux-image-generic/noble-updates,noble-security 6.8.0-51.52 amd64 [upgradable from: 6.8.0-50.51]
nvidia-driver-550/noble-updates 550.127.05-0ubuntu1 amd64 [upgradable from: 550.120-0ubuntu1]
docker-ce/noble 5:27.4.1-1~ubuntu.24.04~noble amd64 [upgradable from: 5:27.4.0-1~ubuntu.24.04~noble]
curl/noble-updates,noble-security 8.5.0-2ubuntu10.6 amd64 [upgradable from: 8.5.0-2ubuntu10.5]
`

func TestParseAptList(t *testing.T) {
	items := ParseAptList(aptOutput, map[string]bool{"curl": true}, config.DefaultNeverUpgrade)
	if len(items) != 6 {
		t.Fatalf("want 6 items, got %d", len(items))
	}
	byName := map[string]Item{}
	for _, it := range items {
		byName[it.Name] = it
	}
	if byName["openssl"].Category != "security" || byName["openssl"].Held {
		t.Fatalf("openssl: %+v", byName["openssl"])
	}
	if byName["nvidia-driver-550"].Category != "driver" || !byName["nvidia-driver-550"].Held {
		t.Fatalf("nvidia driver must be a protected driver update: %+v", byName["nvidia-driver-550"])
	}
	if !byName["linux-image-generic"].Held {
		t.Fatal("kernel must be protected")
	}
	if !byName["curl"].Held {
		t.Fatal("apt hold must be respected")
	}
	if byName["docker-ce"].Category != "other" {
		t.Fatalf("docker-ce: %+v", byName["docker-ce"])
	}
	if byName["openssl"].Description != "openssl 3.0.13-0ubuntu3.4 -> 3.0.13-0ubuntu3.5 (noble-updates,noble-security)" {
		t.Fatalf("description %q", byName["openssl"].Description)
	}
	got := SecurityPackages(items)
	if !reflect.DeepEqual(got, []string{"libssl3t64", "openssl"}) {
		t.Fatalf("security packages %v", got)
	}
}

func TestCheckAptUsesHoldsAndRebootFlag(t *testing.T) {
	fake := execx.NewFake()
	fake.Responses["apt list --upgradable"] = execx.Result{Stdout: aptOutput}
	fake.Responses["apt-mark showhold"] = execx.Result{Stdout: "curl\n"}
	flag := filepath.Join(t.TempDir(), "reboot-required")
	_ = os.WriteFile(flag, []byte("*** System restart required ***"), 0o600)
	c := &Checker{Runner: fake, GOOS: "linux", NeverUpgrade: config.DefaultNeverUpgrade, RebootFlag: flag}
	rep := c.Check(context.Background())
	if rep.Source != "apt" || rep.Error != "" || len(rep.Items) != 6 || !rep.RebootRequired {
		t.Fatalf("report %+v", rep)
	}
}

func TestCheckAptMissing(t *testing.T) {
	fake := execx.NewFake()
	fake.Missing["apt"] = true
	rep := (&Checker{Runner: fake, GOOS: "linux"}).Check(context.Background())
	if rep.Error == "" || len(rep.Items) != 0 {
		t.Fatalf("report %+v", rep)
	}
}

const winOutput = `{"updates":[
 {"title":"2026-12 Cumulative Update for Windows 11 (KB5050001)","categories":["Security Updates","Windows 11"],"severity":"Critical","kb":["5050001"],"type":1},
 {"title":"NVIDIA - Display - 32.0.15.6614","categories":["Drivers"],"severity":"","kb":[],"type":2},
 {"title":"Windows 11, version 25H2","categories":["Upgrades"],"severity":"","kb":["5000002"],"type":1},
 {"title":"Security Intelligence Update for Microsoft Defender","categories":["Definition Updates"],"severity":"","kb":["2267602"],"type":1}
],"reboot_required":true}`

func TestParseWindows(t *testing.T) {
	items, reboot, err := ParseWindows(winOutput)
	if err != nil {
		t.Fatal(err)
	}
	if !reboot || len(items) != 4 {
		t.Fatalf("reboot=%v items=%d", reboot, len(items))
	}
	want := []string{"security", "driver", "feature", "other"}
	for i, it := range items {
		if it.Category != want[i] {
			t.Fatalf("item %d (%s): want %s got %s", i, it.Name, want[i], it.Category)
		}
	}
	if items[0].Name != "KB5050001" || items[0].Description != "2026-12 Cumulative Update for Windows 11 (KB5050001) (severity: Critical)" {
		t.Fatalf("item 0 %+v", items[0])
	}
}

func TestCheckWindowsReadOnlyAndErrors(t *testing.T) {
	fake := execx.NewFake()
	fake.Responses["powershell.exe"] = execx.Result{Stdout: winOutput}
	rep := (&Checker{Runner: fake, GOOS: "windows"}).Check(context.Background())
	if rep.Source != "windows_update" || len(rep.Items) != 4 {
		t.Fatalf("report %+v", rep)
	}
	// The script only searches: it never creates an installer or downloader.
	for _, bad := range []string{"CreateUpdateInstaller", "CreateUpdateDownloader", ".Install(", ".Download("} {
		if contains(WindowsScript, bad) {
			t.Fatalf("script must be read-only, found %s", bad)
		}
	}
	fake = execx.NewFake()
	fake.Errors["powershell.exe"] = errors.New("exit status 1")
	fake.Responses["powershell.exe"] = execx.Result{Stderr: "Exception from HRESULT: 0x80072EE2\nmore"}
	rep = (&Checker{Runner: fake, GOOS: "windows"}).Check(context.Background())
	if rep.Error != "Windows Update search failed: Exception from HRESULT: 0x80072EE2" {
		t.Fatalf("error %q", rep.Error)
	}
}

func contains(s, sub string) bool { return len(s) >= len(sub) && (len(sub) == 0 || indexOf(s, sub) >= 0) }

func indexOf(s, sub string) int {
	for i := 0; i+len(sub) <= len(s); i++ {
		if s[i:i+len(sub)] == sub {
			return i
		}
	}
	return -1
}
