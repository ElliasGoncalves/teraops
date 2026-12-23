package updates

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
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
	// "held" means a real apt hold; never_upgrade patterns only mark a package protected (D-65).
	if n := byName["nvidia-driver-550"]; n.Category != "driver" || n.Held || !n.Protected {
		t.Fatalf("nvidia driver must be protected, not held: %+v", n)
	}
	if k := byName["linux-image-generic"]; k.Held || !k.Protected {
		t.Fatalf("kernel must be protected, not held: %+v", k)
	}
	if c := byName["curl"]; !c.Held || c.Protected {
		t.Fatalf("apt hold must be reported as held: %+v", c)
	}
	if got := strings.Join(SecurityPackages(items), " "); got != "libssl3t64 openssl" {
		t.Fatalf("security packages %v: held (curl) and protected (kernel) never install", got)
	}
	if byName["docker-ce"].Category != "other" {
		t.Fatalf("docker-ce: %+v", byName["docker-ce"])
	}
	o := byName["openssl"]
	if o.Description != "" || o.CurrentVersion != "3.0.13-0ubuntu3.4" || o.Version != "3.0.13-0ubuntu3.5" ||
		o.Source != "noble-updates,noble-security" {
		t.Fatalf("openssl %+v", o)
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
	fake.Responses["apt-cache show --no-all-versions"] = execx.Result{Stdout: aptCacheOutput}
	c := &Checker{Runner: fake, GOOS: "linux", NeverUpgrade: config.DefaultNeverUpgrade, RebootFlag: flag}
	rep := c.Check(context.Background())
	if rep.Source != "apt" || rep.Error != "" || len(rep.Items) != 6 || !rep.RebootRequired {
		t.Fatalf("report %+v", rep)
	}
	byName := map[string]Item{}
	for _, it := range rep.Items {
		byName[it.Name] = it
	}
	if byName["openssl"].Description != "Secure Sockets Layer toolkit - cryptographic utility" {
		t.Fatalf("openssl description %q", byName["openssl"].Description)
	}
	if byName["docker-ce"].Description != "" {
		t.Fatalf("a package without cached metadata keeps an empty description: %q", byName["docker-ce"].Description)
	}
	// Descriptions come from the local cache only: no apt-get update or other network command.
	for _, line := range fake.Lines() {
		if strings.Contains(line, "update") && !strings.Contains(line, "--upgradable") {
			t.Fatalf("unexpected command %q", line)
		}
	}
	var show string
	for _, line := range fake.Lines() {
		if strings.HasPrefix(line, "apt-cache show --no-all-versions ") {
			show = line
		}
	}
	if !strings.Contains(show, " openssl") || !strings.Contains(show, " curl") {
		t.Fatalf("apt-cache must be asked for every pending package: %q", show)
	}
}

const aptCacheOutput = `Package: openssl
Architecture: amd64
Version: 3.0.13-0ubuntu3.5
Description: Secure Sockets Layer toolkit - cryptographic utility
 This package is part of the OpenSSL project's implementation of the SSL
 and TLS cryptographic protocols.

Package: libssl3t64
Version: 3.0.13-0ubuntu3.5
Description-en: Secure Sockets Layer toolkit - shared libraries
 This package is part of the OpenSSL project's implementation.

Package: curl
Description: command line tool for transferring data with URL syntax

Package: curl
Description: a second stanza must not replace the first
`

func TestParseAptCacheShow(t *testing.T) {
	got := ParseAptCacheShow(aptCacheOutput)
	want := map[string]string{
		"openssl":    "Secure Sockets Layer toolkit - cryptographic utility",
		"libssl3t64": "Secure Sockets Layer toolkit - shared libraries",
		"curl":       "command line tool for transferring data with URL syntax",
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v", got)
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
	if items[0].Name != "KB5050001" || items[0].Description != "2026-12 Cumulative Update for Windows 11 (KB5050001)" ||
		items[0].Source != "Security Updates" {
		t.Fatalf("item 0 %+v", items[0])
	}
	if items[1].Source != "Drivers" || items[1].Description != "NVIDIA - Display - 32.0.15.6614" {
		t.Fatalf("item 1 %+v", items[1])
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

func contains(s, sub string) bool {
	return len(s) >= len(sub) && (len(sub) == 0 || indexOf(s, sub) >= 0)
}

func indexOf(s, sub string) int {
	for i := 0; i+len(sub) <= len(s); i++ {
		if s[i:i+len(sub)] == sub {
			return i
		}
	}
	return -1
}

func TestInstalledParsesDpkgQuery(t *testing.T) {
	fake := execx.NewFake()
	fake.Responses["dpkg-query -W"] = execx.Result{Stdout: "ii  linux-generic\nhi  nvidia-driver-550\nrc  old-package\nii  libc6:amd64\n"}
	c := &Checker{Runner: fake, GOOS: "linux"}
	got, err := c.Installed(context.Background())
	if err != nil || strings.Join(got, ",") != "linux-generic,nvidia-driver-550,libc6" {
		t.Fatalf("got %v %v", got, err)
	}
}

func TestMustHoldCoversKernelMetapackagesAndTheNvidiaStack(t *testing.T) {
	for _, name := range []string{"linux-generic", "linux-image-generic", "linux-headers-generic",
		"linux-generic-hwe-24.04", "nvidia-driver-550", "nvidia-driver-550-server", "nvidia-dkms-550",
		"nvidia-utils-550", "libnvidia-compute-550", "linux-modules-nvidia-550-generic", "nvidia-container-toolkit",
		"libnvidia-container1"} {
		if !MustHold(name) {
			t.Errorf("%s must be held", name)
		}
	}
	for _, name := range []string{"linux-image-6.8.0-51-generic", "linux-firmware", "nvidia-settings", "nvidia-prime",
		"openssl", "docker-ce", "screen-resolution-extra"} {
		if MustHold(name) {
			t.Errorf("%s must not be required to be held", name)
		}
	}
	got := NotHeld([]string{"linux-generic", "nvidia-driver-550", "openssl", "linux-headers-generic"},
		map[string]bool{"nvidia-driver-550": true})
	if strings.Join(got, " ") != "linux-generic linux-headers-generic" {
		t.Fatalf("got %v", got)
	}
}
