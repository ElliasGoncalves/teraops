package disks

import (
	"context"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"teraops/agent/internal/execx"
)

func fixture(t *testing.T, name string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("testdata", name))
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

func write(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func link(t *testing.T, target, path string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
}

// fakeDisk lays out one disk the way the kernel does: the real directory under /sys/devices,
// a /sys/block symlink to it and a "device" symlink to the parent SCSI or NVMe device.
type fakeDisk struct {
	name, devPath, parent string // devPath under sys/devices; parent = device dir relative to devices
	sizeSectors           string
	rotational            string
	devNum                string
	partitions            []string
	hwmon                 string // "", "drivetemp" or "nvme"
	tempMilli             string
	files                 map[string]string // extra files relative to the block dir
}

type fakeHost struct {
	root string
	sys  string
	proc string
	run  string
	dev  string
}

func newFakeHost(t *testing.T) *fakeHost {
	root := t.TempDir()
	h := &fakeHost{root: root, sys: filepath.Join(root, "sys"), proc: filepath.Join(root, "proc"),
		run: filepath.Join(root, "run"), dev: filepath.Join(root, "dev")}
	for _, d := range []string{h.sys, h.proc, h.run, h.dev} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	return h
}

func (h *fakeHost) addDisk(t *testing.T, d fakeDisk) {
	t.Helper()
	parentDir := filepath.Join(h.sys, "devices", d.parent)
	blockDir := filepath.Join(h.sys, "devices", d.devPath)
	if err := os.MkdirAll(parentDir, 0o755); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(blockDir, "size"), d.sizeSectors)
	write(t, filepath.Join(blockDir, "dev"), d.devNum)
	write(t, filepath.Join(blockDir, "queue", "rotational"), d.rotational)
	for _, p := range d.partitions {
		write(t, filepath.Join(blockDir, p, "partition"), "1")
	}
	rel, _ := filepath.Rel(blockDir, parentDir)
	link(t, rel, filepath.Join(blockDir, "device"))
	relBlock, _ := filepath.Rel(filepath.Join(h.sys, "block"), blockDir)
	link(t, relBlock, filepath.Join(h.sys, "block", d.name))
	// Extra files go in after the links, so "device/model" lands in the parent device directory.
	for k, v := range d.files {
		write(t, filepath.Join(blockDir, k), v)
	}
	switch d.hwmon {
	case "drivetemp":
		write(t, filepath.Join(parentDir, "hwmon", "hwmon3", "name"), "drivetemp")
		write(t, filepath.Join(parentDir, "hwmon", "hwmon3", "temp1_input"), d.tempMilli)
	case "nvme":
		write(t, filepath.Join(parentDir, "hwmon2", "name"), "nvme")
		write(t, filepath.Join(parentDir, "hwmon2", "temp1_input"), d.tempMilli)
	}
}

func (h *fakeHost) udev(t *testing.T, devNum string, props ...string) {
	var b strings.Builder
	b.WriteString("S:disk/by-id/fake\n")
	for _, p := range props {
		b.WriteString("E:" + p + "\n")
	}
	write(t, filepath.Join(h.run, "udev", "data", "b"+devNum), b.String())
}

// standardHost: a SATA SSD (sda), a SATA HDD (sdb) holding a LUKS volume, an NVMe drive, a USB disk,
// plus a loop device and the dm device that must not show up as disks.
func standardHost(t *testing.T) *fakeHost {
	h := newFakeHost(t)
	h.addDisk(t, fakeDisk{name: "sda", parent: "pci0000:00/0000:00:17.0/ata1/host0/target0:0:0/0:0:0:0",
		devPath:     "pci0000:00/0000:00:17.0/ata1/host0/target0:0:0/0:0:0:0/block/sda",
		sizeSectors: "1953525168", rotational: "0", devNum: "8:0", partitions: []string{"sda1", "sda2"},
		hwmon: "drivetemp", tempMilli: "34000",
		files: map[string]string{"device/model": "Samsung SSD 870 "}})
	h.udev(t, "8:0", `ID_MODEL_ENC=Samsung\x20SSD\x20870\x20EVO\x201TB`, "ID_MODEL=Samsung_SSD_870_EVO_1TB",
		"ID_SERIAL_SHORT=TESTSERIAL0001", "ID_WWN=0x5002538f40000001", "ID_BUS=ata", "ID_PATH=pci-0000:00:17.0-ata-1")
	h.addDisk(t, fakeDisk{name: "sdb", parent: "pci0000:00/0000:00:17.0/ata2/host1/target1:0:0/1:0:0:0",
		devPath:     "pci0000:00/0000:00:17.0/ata2/host1/target1:0:0/1:0:0:0/block/sdb",
		sizeSectors: "7814037168", rotational: "1", devNum: "8:16", partitions: []string{"sdb1"},
		hwmon: "drivetemp", tempMilli: "36000"})
	h.udev(t, "8:16", "ID_MODEL=WDC_WD40EFRX-68N32N0", "ID_SERIAL_SHORT=WD-TESTSERIAL0002", "ID_BUS=ata")
	h.addDisk(t, fakeDisk{name: "nvme0n1", parent: "pci0000:00/0000:00:1d.0/0000:3d:00.0/nvme/nvme0",
		devPath:     "pci0000:00/0000:00:1d.0/0000:3d:00.0/nvme/nvme0/nvme0n1",
		sizeSectors: "1953525168", rotational: "0", devNum: "259:0", partitions: []string{"nvme0n1p1"},
		hwmon: "nvme", tempMilli: "41850",
		files: map[string]string{"wwid": "eui.0025385a11b2c3d4", "device/model": "Samsung SSD 980 PRO 1TB ",
			"device/serial": "TESTSERIAL0003"}})
	h.addDisk(t, fakeDisk{name: "sdc", parent: "pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0/host6/target6:0:0/6:0:0:0",
		devPath:     "pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0/host6/target6:0:0/6:0:0:0/block/sdc",
		sizeSectors: "976773168", rotational: "1", devNum: "8:32", partitions: []string{"sdc1"}})
	h.udev(t, "8:32", "ID_MODEL=USB3.0_Disk", "ID_SERIAL_SHORT=TESTSERIAL0004", "ID_BUS=usb")
	// Virtual devices: never physical disks.
	write(t, filepath.Join(h.sys, "devices", "virtual", "block", "loop0", "size"), "2048")
	link(t, "../devices/virtual/block/loop0", filepath.Join(h.sys, "block", "loop0"))
	dm := filepath.Join(h.sys, "devices", "virtual", "block", "dm-0")
	write(t, filepath.Join(dm, "size"), "7814000000")
	write(t, filepath.Join(dm, "dm", "name"), "backup-crypt")
	write(t, filepath.Join(dm, "slaves", "sdb1"), "")
	link(t, "../devices/virtual/block/dm-0", filepath.Join(h.sys, "block", "dm-0"))
	write(t, filepath.Join(h.proc, "self", "mounts"), strings.Join([]string{
		"/dev/sda2 / ext4 rw,relatime 0 0",
		"/dev/sda1 /boot/efi vfat rw 0 0",
		"/dev/nvme0n1p1 /data xfs rw 0 0",
		"/dev/mapper/backup-crypt /backup ext4 rw 0 0",
		`/dev/sdc1 /media/usb\040disk exfat rw 0 0`,
		"overlay /var/lib/docker/overlay2/abc/merged overlay rw 0 0",
		"tmpfs /run tmpfs rw 0 0",
		"/dev/sda2 /var/lib/docker/volumes ext4 rw 0 0",
		"proc /proc proc rw 0 0",
	}, "\n")+"\n")
	write(t, filepath.Join(h.proc, "diskstats"), fixture(t, "diskstats_t0.txt"))
	return h
}

func smartFake() *execx.Fake {
	f := execx.NewFake()
	f.Responses["smartctl --json -a -n standby /dev/sda"] = execx.Result{Stdout: fixtureRaw("smartctl_sata_ssd.json")}
	f.Responses["smartctl --json -a -n standby /dev/sdb"] = execx.Result{Stdout: fixtureRaw("smartctl_hdd.json"), ExitCode: 64}
	f.Responses["smartctl --json -a -n standby /dev/nvme0n1"] = execx.Result{Stdout: fixtureRaw("smartctl_nvme.json")}
	f.Responses["smartctl --json -a -n standby /dev/sdc"] = execx.Result{Stdout: fixtureRaw("smartctl_usb_refused.json"), ExitCode: 1}
	f.Responses["smartctl --json -a -n standby -d sat /dev/sdc"] = execx.Result{Stdout: fixtureRaw("smartctl_usb_refused.json"), ExitCode: 1}
	return f
}

func fixtureRaw(name string) string {
	raw, err := os.ReadFile(filepath.Join("testdata", name))
	if err != nil {
		panic(err)
	}
	return string(raw)
}

type clock struct{ t time.Time }

func (c *clock) now() time.Time { return c.t }

func newMonitor(h *fakeHost, runner execx.Runner, c *clock) *Monitor {
	return New(Options{GOOS: "linux", SysRoot: h.sys, ProcRoot: h.proc, RunRoot: h.run, DevRoot: h.dev,
		DockerRoot: filepath.Join(h.root, "docker"), Runner: runner, IsRoot: true, SyncSMART: true,
		Now: c.now, TopUsers: false})
}

func byName(snap Snapshot) map[string]Disk {
	out := map[string]Disk{}
	for _, d := range snap.Disks {
		out[d.Name] = d
	}
	return out
}

func TestInventoryFindsPhysicalDisksWithStableIDs(t *testing.T) {
	h := standardHost(t)
	c := &clock{time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)}
	snap := newMonitor(h, smartFake(), c).Collect(context.Background())
	disks := byName(snap)
	if len(snap.Disks) != 4 {
		t.Fatalf("want 4 physical disks (no loop, no dm), got %v", snap.Disks)
	}
	sda, sdb, nvme, usb := disks["sda"], disks["sdb"], disks["nvme0n1"], disks["sdc"]

	wantID, _ := StableID("5002538f40000001", "", "", "")
	if sda.ID != wantID || sda.IDSource != "wwn" || sda.WWN != "5002538f40000001" {
		t.Fatalf("sda id: %+v", sda)
	}
	if sdb.IDSource != "serial" || nvme.IDSource != "wwn" || usb.IDSource != "serial" {
		t.Fatalf("id sources: sdb %s nvme %s usb %s", sdb.IDSource, nvme.IDSource, usb.IDSource)
	}
	for _, d := range snap.Disks {
		if !strings.HasPrefix(d.ID, "dsk_") || len(d.ID) != 20 || strings.Contains(d.ID, d.Serial) {
			t.Fatalf("id must be an opaque hash: %q", d.ID)
		}
	}
	// Model: full name from SMART (sysfs truncates SATA models to 16 characters), udev underscores decoded.
	if sda.Model != "Samsung SSD 870 EVO 1TB" || sdb.Model != "WDC WD40EFRX-68N32N0" || usb.Model != "USB3.0 Disk" {
		t.Fatalf("models: %q %q %q", sda.Model, sdb.Model, usb.Model)
	}
	if sda.Type != "ssd" || sda.Transport != "sata" || sdb.Type != "hdd" || sdb.Transport != "sata" ||
		nvme.Type != "nvme" || nvme.Transport != "nvme" || usb.Transport != "usb" {
		t.Fatalf("types: sda %s/%s sdb %s/%s nvme %s/%s usb %s", sda.Type, sda.Transport, sdb.Type, sdb.Transport,
			nvme.Type, nvme.Transport, usb.Transport)
	}
	if sda.SizeBytes != 1953525168*512 {
		t.Fatalf("size %d", sda.SizeBytes)
	}
	// Partitions, LUKS on a partition and escaped mount points map to the parent disk.
	if strings.Join(sda.Mounts, ",") != "/,/boot/efi" || strings.Join(sdb.Mounts, ",") != "/backup" ||
		strings.Join(nvme.Mounts, ",") != "/data" || strings.Join(usb.Mounts, ",") != "/media/usb disk" {
		t.Fatalf("mounts: sda %v sdb %v nvme %v usb %v", sda.Mounts, sdb.Mounts, nvme.Mounts, usb.Mounts)
	}
}

func TestStableIDDoesNotDependOnKernelName(t *testing.T) {
	a := standardHost(t)
	idA := byName(newMonitor(a, smartFake(), &clock{time.Unix(1_800_000_000, 0)}).Collect(context.Background()))["sda"].ID

	// The same disk enumerated as sdd after a reboot.
	b := newFakeHost(t)
	b.addDisk(t, fakeDisk{name: "sdd", parent: "pci0000:00/0000:00:17.0/ata4/host3/target3:0:0/3:0:0:0",
		devPath:     "pci0000:00/0000:00:17.0/ata4/host3/target3:0:0/3:0:0:0/block/sdd",
		sizeSectors: "1953525168", rotational: "0", devNum: "8:48"})
	b.udev(t, "8:48", `ID_MODEL_ENC=Samsung\x20SSD\x20870\x20EVO\x201TB`, "ID_SERIAL_SHORT=TESTSERIAL0001",
		"ID_WWN=0x5002538f40000001", "ID_BUS=ata")
	idB := byName(newMonitor(b, execx.NewFake(), &clock{time.Unix(1_800_000_000, 0)}).Collect(context.Background()))["sdd"].ID
	if idA != idB {
		t.Fatalf("same disk, different id: %s vs %s", idA, idB)
	}
	// Same model and serial without a WWN also give one id, but not the WWN one.
	s1, _ := StableID("", "WDC WD40EFRX", "WD-TESTSERIAL0002", "")
	s2, _ := StableID("", "WDC WD40EFRX", "WD-TESTSERIAL0002", "pci-other")
	if s1 != s2 || s1 == idA {
		t.Fatalf("serial ids: %s %s", s1, s2)
	}
}

func TestNormalizeWWN(t *testing.T) {
	cases := map[string]string{
		"0x5002538f40000001":             "5002538f40000001",
		"naa.5002538F40000001":           "5002538f40000001",
		"eui.0025385a11b2c3d4":           "0025385a11b2c3d4",
		"t10.ATA     Samsung SSD 870":    "",
		"nvme.144d-5445535453455249414c": "",
		"0x0000000000000000":             "",
		"":                               "",
	}
	for in, want := range cases {
		if got := normalizeWWN(in); got != want {
			t.Errorf("normalizeWWN(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestTemperatureFromHwmonAndSMARTFallback(t *testing.T) {
	h := standardHost(t)
	c := &clock{time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)}
	m := newMonitor(h, smartFake(), c)
	m.Collect(context.Background())
	c.t = c.t.Add(15 * time.Second)
	write(t, filepath.Join(h.proc, "diskstats"), fixture(t, "diskstats_t1.txt"))
	disks := byName(m.Collect(context.Background()))
	if d := disks["sda"]; d.TemperatureC == nil || *d.TemperatureC != 34 || d.TemperatureSource != "drivetemp" {
		t.Fatalf("sda temperature: %+v", d)
	}
	if d := disks["nvme0n1"]; d.TemperatureC == nil || *d.TemperatureC != 41.85 || d.TemperatureSource != "nvme" {
		t.Fatalf("nvme temperature: %+v", d)
	}
	// The USB disk has no sensor and no SMART: "not available", never a guess.
	if d := disks["sdc"]; d.TemperatureC != nil || d.TemperatureSource != "none" {
		t.Fatalf("usb temperature must be unavailable: %+v", d)
	}
	// The idle HDD's sensor is not read; with no earlier reading the SMART value is used, dated.
	d := disks["sdb"]
	if d.TemperatureC == nil || *d.TemperatureC != 36 || d.TemperatureSource != "smart" || d.TemperatureAt == "" {
		t.Fatalf("idle hdd temperature: %+v", d)
	}
}

func TestIdleHDDSensorIsNotReadAgain(t *testing.T) {
	h := standardHost(t)
	c := &clock{time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)}
	m := newMonitor(h, smartFake(), c)
	// Make sdb busy between pass 1 and 2 so its sensor is read once.
	m.Collect(context.Background())
	c.t = c.t.Add(15 * time.Second)
	busy := strings.Replace(fixture(t, "diskstats_t0.txt"), "sdb 5000 10", "sdb 5100 10", 1)
	write(t, filepath.Join(h.proc, "diskstats"), busy)
	if d := byName(m.Collect(context.Background()))["sdb"]; d.TemperatureSource != "drivetemp" || *d.TemperatureC != 36 {
		t.Fatalf("active hdd: %+v", d)
	}
	// Now idle: the sensor changes, but the agent must keep the last reading and date it.
	write(t, filepath.Join(h.sys, "devices", "pci0000:00/0000:00:17.0/ata2/host1/target1:0:0/1:0:0:0", "hwmon", "hwmon3", "temp1_input"), "45000")
	c.t = c.t.Add(15 * time.Second)
	d := byName(m.Collect(context.Background()))["sdb"]
	if *d.TemperatureC != 36 || d.TemperatureAt != "2026-12-21T10:00:15Z" {
		t.Fatalf("idle hdd must keep the last value: %+v", d)
	}
}

func TestSMARTValuesAndHints(t *testing.T) {
	h := standardHost(t)
	fake := smartFake()
	c := &clock{time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)}
	disks := byName(newMonitor(h, fake, c).Collect(context.Background()))

	ssd := disks["sda"].SMART
	if ssd.State != "ok" || ssd.Passed == nil || !*ssd.Passed || *ssd.PowerOnHours != 8123 ||
		*ssd.ReallocatedSectors != 0 || *ssd.UDMACRCErrors != 0 || ssd.PendingSectors != nil {
		t.Fatalf("ssd smart: %+v", ssd)
	}
	hdd := disks["sdb"].SMART
	if hdd.State != "ok" || *hdd.ReallocatedSectors != 8 || *hdd.PendingSectors != 1 || *hdd.OfflineUncorrectable != 0 ||
		*hdd.UDMACRCErrors != 17 || *hdd.PowerOnHours != 33917 || *hdd.TemperatureC != 36 {
		t.Fatalf("hdd smart: %+v", hdd)
	}
	nv := disks["nvme0n1"].SMART
	if nv.State != "ok" || *nv.CriticalWarning != 0 || *nv.MediaErrors != 0 || *nv.PercentageUsed != 3 ||
		*nv.PowerOnHours != 6120 || *nv.UnsafeShutdowns != 27 || nv.ReallocatedSectors != nil {
		t.Fatalf("nvme smart: %+v", nv)
	}
	usb := disks["sdc"].SMART
	if usb.State != "unavailable" || usb.Reason != "usb_bridge" || usb.Hint != HintUSBBridge {
		t.Fatalf("usb smart: %+v", usb)
	}
	if ssd.CheckedAt != "2026-12-21T10:00:00Z" || ssd.CollectedAt != ssd.CheckedAt {
		t.Fatalf("timestamps: %+v", ssd)
	}
	// Read-only: only smartctl reads with -n standby, and the -d sat retry for the USB bridge.
	for _, line := range fake.Lines() {
		if !strings.HasPrefix(line, "smartctl --json -a -n standby ") {
			t.Fatalf("unexpected command %q", line)
		}
	}
}

func TestSMARTStandbyKeepsLastValuesAndPollsEveryTenMinutes(t *testing.T) {
	h := standardHost(t)
	fake := smartFake()
	c := &clock{time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)}
	m := newMonitor(h, fake, c)
	m.Collect(context.Background())
	calls := len(fake.Lines())

	// Within ten minutes nothing is polled again.
	for i := 0; i < 39; i++ {
		c.t = c.t.Add(15 * time.Second)
		m.Collect(context.Background())
	}
	if len(fake.Lines()) != calls {
		t.Fatalf("SMART polled before 10 minutes: %v", fake.Lines()[calls:])
	}
	// At ten minutes the HDD is asleep.
	fake.Responses["smartctl --json -a -n standby /dev/sdb"] = execx.Result{Stdout: fixtureRaw("smartctl_standby.json"), ExitCode: 2}
	c.t = time.Date(2026, 12, 21, 10, 10, 0, 0, time.UTC)
	hdd := byName(m.Collect(context.Background()))["sdb"].SMART
	if hdd.State != "standby" || hdd.CollectedAt != "2026-12-21T10:00:00Z" || hdd.CheckedAt != "2026-12-21T10:10:00Z" ||
		hdd.ReallocatedSectors == nil || *hdd.ReallocatedSectors != 8 {
		t.Fatalf("standby must keep the last values with their time: %+v", hdd)
	}
}

func TestParseSmartctlRefusals(t *testing.T) {
	cases := []struct {
		file, transport, state, reason string
	}{
		{"smartctl_usb_refused.json", "usb", "unavailable", "usb_bridge"},
		{"smartctl_standby.json", "sata", "standby", ""},
		{"smartctl_permission.json", "sata", "unavailable", "permission"},
	}
	for _, c := range cases {
		s := ParseSmartctl([]byte(fixture(t, c.file)), c.transport)
		if s.State != c.state || s.Reason != c.reason {
			t.Errorf("%s: got %s/%s", c.file, s.State, s.Reason)
		}
	}
	if s := ParseSmartctl([]byte("not json"), "sata"); s.State != "unavailable" || s.Reason != "error" {
		t.Fatalf("garbage: %+v", s)
	}
	// A virtual disk without SMART data on a non-USB bus.
	if s := ParseSmartctl([]byte(`{"smartctl":{"exit_status":4}}`), "virtio"); s.Reason != "unsupported" {
		t.Fatalf("no smart: %+v", s)
	}
}

func TestMissingSmartctlLeavesEverythingElseWorking(t *testing.T) {
	h := standardHost(t)
	fake := execx.NewFake()
	fake.Missing["smartctl"] = true
	c := &clock{time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)}
	m := newMonitor(h, fake, c)
	m.Collect(context.Background())
	c.t = c.t.Add(15 * time.Second)
	write(t, filepath.Join(h.proc, "diskstats"), fixture(t, "diskstats_t1.txt"))
	snap := m.Collect(context.Background())
	if snap.Status.SmartHint != HintMissing {
		t.Fatalf("hint: %+v", snap.Status)
	}
	d := byName(snap)["sda"]
	if d.SMART.State != "unavailable" || d.SMART.Reason != "missing" || d.IO == nil || d.TemperatureC == nil {
		t.Fatalf("rest must still work: %+v", d)
	}
	if len(fake.Lines()) != 0 {
		t.Fatalf("no commands expected: %v", fake.Lines())
	}
}

func TestPermissionHintWhenNotRoot(t *testing.T) {
	h := standardHost(t)
	fake := execx.NewFake()
	for _, dev := range []string{"sda", "sdb", "nvme0n1", "sdc"} {
		fake.Responses["smartctl --json -a -n standby /dev/"+dev] = execx.Result{Stdout: fixtureRaw("smartctl_permission.json"), ExitCode: 2}
	}
	m := New(Options{GOOS: "linux", SysRoot: h.sys, ProcRoot: h.proc, RunRoot: h.run, DevRoot: h.dev, Runner: fake,
		IsRoot: false, SyncSMART: true, Now: (&clock{time.Unix(1_800_000_000, 0)}).now})
	snap := m.Collect(context.Background())
	if snap.Status.SmartHint != HintPermission || byName(snap)["sda"].SMART.Reason != "permission" {
		t.Fatalf("permission: %+v", snap.Status)
	}
}

func TestDiskstatsRates(t *testing.T) {
	t0 := ParseDiskstats(strings.NewReader(fixture(t, "diskstats_t0.txt")))
	t1 := ParseDiskstats(strings.NewReader(fixture(t, "diskstats_t1.txt")))
	io := rates(t0["sda"], t1["sda"], 15*time.Second)
	approx := func(name string, got, want float64) {
		if math.Abs(got-want) > 1e-6 {
			t.Errorf("%s = %v, want %v", name, got, want)
		}
	}
	approx("read B/s", io.ReadBytesPerS, 61440*512/15.0)
	approx("write B/s", io.WriteBytesPerS, 92160*512/15.0)
	approx("read IOPS", io.ReadIOPS, 20)
	approx("write IOPS", io.WriteIOPS, 30)
	approx("busy", io.BusyPercent, 10)
	approx("latency", *io.LatencyMs, 1.6)
	idle := rates(t0["sdb"], t1["sdb"], 15*time.Second)
	if idle.BusyPercent != 0 || idle.LatencyMs != nil || active(t0["sdb"], t1["sdb"]) {
		t.Fatalf("idle disk: %+v", idle)
	}
	// Counters going backwards (device re-added) give no rate instead of a spike.
	if rates(t1["sda"], t0["sda"], 15*time.Second) != nil {
		t.Fatal("backwards counters must give nil")
	}
	// Busy is capped at 100 %.
	over := t1["nvme0n1"]
	over.ioTicksMs = t0["nvme0n1"].ioTicksMs + 20000
	if r := rates(t0["nvme0n1"], over, 15*time.Second); r.BusyPercent != 100 {
		t.Fatalf("busy cap: %v", r.BusyPercent)
	}
}

func TestLiveIOPerPhysicalDiskInCollect(t *testing.T) {
	h := standardHost(t)
	c := &clock{time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)}
	m := newMonitor(h, smartFake(), c)
	if d := byName(m.Collect(context.Background()))["sda"]; d.IO != nil {
		t.Fatalf("first pass has no rate yet: %+v", d.IO)
	}
	c.t = c.t.Add(15 * time.Second)
	write(t, filepath.Join(h.proc, "diskstats"), fixture(t, "diskstats_t1.txt"))
	d := byName(m.Collect(context.Background()))["nvme0n1"]
	if d.IO == nil || d.IO.ReadIOPS != 200 || d.IO.WriteIOPS != 100 || d.IO.BusyPercent != 10 {
		t.Fatalf("nvme io: %+v", d.IO)
	}
}

func TestWindowsIsLinuxOnly(t *testing.T) {
	snap := New(Options{GOOS: "windows", Runner: execx.NewFake()}).Collect(context.Background())
	if snap.Status.Supported || snap.Status.Note != "linux_only" || len(snap.Disks) != 0 {
		t.Fatalf("windows: %+v", snap)
	}
}

// --- Top users ---

const (
	ctrA = "3f8a9c0d1e2b4a5f6c7d8e9f0a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b"
	ctrB = "9b8a7f6e5d4c3b2a1f0e9d8c7b6a5f4e3d2c1b0a9f8e7d6c5b4a3f2e1d0c9b8a"
)

func TestContainerIDFromCgroup(t *testing.T) {
	if got := ContainerIDFromCgroup(fixture(t, "cgroup_docker_systemd.txt")); got != ctrA {
		t.Fatalf("systemd driver: %q", got)
	}
	if got := ContainerIDFromCgroup(fixture(t, "cgroup_docker_cgroupfs.txt")); got != ctrB {
		t.Fatalf("cgroupfs driver: %q", got)
	}
	if got := ContainerIDFromCgroup(fixture(t, "cgroup_host.txt")); got != "" {
		t.Fatalf("host process: %q", got)
	}
}

func TestParseProcIO(t *testing.T) {
	r, w, ok := ParseProcIO(fixture(t, "proc_io.txt"))
	if !ok || r != 4194304 || w != 1048576 {
		t.Fatalf("got %d %d %v", r, w, ok)
	}
	if _, _, ok := ParseProcIO("rchar: 1\n"); ok {
		t.Fatal("missing fields must not parse")
	}
}

type proc struct {
	pid          string
	comm, cgroup string
	read, write  int
	start        string
}

func writeProcs(t *testing.T, root string, procs []proc) {
	t.Helper()
	for _, p := range procs {
		dir := filepath.Join(root, p.pid)
		write(t, filepath.Join(dir, "stat"), p.pid+" ("+p.comm+") S 1 1 1 0 -1 4194560 100 0 0 0 1 1 0 0 20 0 1 0 "+p.start+" 1000 100")
		write(t, filepath.Join(dir, "comm"), p.comm+"\n")
		write(t, filepath.Join(dir, "cgroup"), p.cgroup)
		write(t, filepath.Join(dir, "io"), "rchar: 0\nwchar: 0\nread_bytes: "+itoa(p.read)+"\nwrite_bytes: "+itoa(p.write)+"\n")
	}
}

func itoa(n int) string { return strconv.Itoa(n) }

func TestTopUsersAggregatesContainersAndProcesses(t *testing.T) {
	root := t.TempDir()
	procDir := filepath.Join(root, "proc")
	docker := filepath.Join(root, "docker")
	write(t, filepath.Join(docker, "containers", ctrA, "config.v2.json"), `{"ID":"`+ctrA+`","Name":"/teraops-postgres-1"}`)
	sysA := fixture(t, "cgroup_docker_systemd.txt")
	fsB := fixture(t, "cgroup_docker_cgroupfs.txt")
	host := fixture(t, "cgroup_host.txt")
	MB := 1 << 20
	writeProcs(t, procDir, []proc{
		{"100", "postgres", sysA, 0, 0, "500"},
		{"101", "postgres", sysA, 0, 0, "501"},
		{"200", "python", fsB, 0, 0, "600"},
		{"300", "rsync", host, 0, 0, "700"},
		{"400", "sshd", host, 0, 0, "800"},
	})
	ts := newTopScanner(procDir, docker)
	t0 := time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)
	if top, _, _ := ts.scan(t0); len(top) != 0 {
		t.Fatalf("first scan has no rates: %v", top)
	}
	writeProcs(t, procDir, []proc{
		{"100", "postgres", sysA, 15 * MB, 30 * MB, "500"},
		{"101", "postgres", sysA, 0, 15 * MB, "501"},
		{"200", "python", fsB, 0, 3 * MB, "600"},
		{"300", "rsync", host, 150 * MB, 0, "700"},
		{"400", "sshd", host, 0, 0, "800"},
		{"500", "new", host, 999 * MB, 0, "900"}, // started after the first scan: no rate yet
	})
	top, containers, hint := ts.scan(t0.Add(15 * time.Second))
	if hint != "" {
		t.Fatalf("hint as root: %q", hint)
	}
	if len(top) != 3 {
		t.Fatalf("want rsync, postgres container, python container: %+v", top)
	}
	if top[0].Kind != "process" || top[0].Name != "rsync" || top[0].PID != 300 || top[0].ReadBytesPerS != 10*float64(MB) {
		t.Fatalf("top[0]: %+v", top[0])
	}
	if top[1].Kind != "container" || top[1].Name != "teraops-postgres-1" || top[1].ReadBytesPerS != float64(MB) ||
		top[1].WriteBytesPerS != 3*float64(MB) || top[1].Processes != 2 {
		t.Fatalf("top[1]: %+v", top[1])
	}
	// No config file readable: the short container id stands in for the name.
	if top[2].Name != ctrB[:12] || math.Abs(top[2].WriteBytesPerS-0.2*float64(MB)) > 1e-6 {
		t.Fatalf("top[2]: %+v", top[2])
	}
	if len(containers) != 2 || containers[0].Name != ctrB[:12] || containers[1].Name != "teraops-postgres-1" {
		t.Fatalf("containers: %+v", containers)
	}
	// A reused pid (different start time) gets no rate from the old process's counters.
	writeProcs(t, procDir, []proc{{"300", "other", host, 200 * MB, 0, "999"}})
	top, _, _ = ts.scan(t0.Add(30 * time.Second))
	for _, u := range top {
		if u.PID == 300 {
			t.Fatalf("pid reuse produced a rate: %+v", u)
		}
	}
}

func TestTopUsersKeepsOnlyTen(t *testing.T) {
	procDir := filepath.Join(t.TempDir(), "proc")
	var first, second []proc
	for i := 0; i < 15; i++ {
		pid := itoa(1000 + i)
		first = append(first, proc{pid, "worker", "0::/system.slice/x.service", 0, 0, "1"})
		second = append(second, proc{pid, "worker", "0::/system.slice/x.service", (i + 1) << 20, 0, "1"})
	}
	writeProcs(t, procDir, first)
	ts := newTopScanner(procDir, "")
	ts.scan(time.Unix(0, 0))
	writeProcs(t, procDir, second)
	top, _, _ := ts.scan(time.Unix(15, 0))
	if len(top) != topLimit || top[0].PID != 1014 {
		t.Fatalf("want the 10 busiest, busiest first: %d %+v", len(top), top[0])
	}
}

func TestStableIDMatchesTheSimulator(t *testing.T) {
	// simulator/tests/test_sim.py derives the same id for this made-up WWN.
	if id, src := StableID("5000c0de0000a001", "", "", ""); id != "dsk_df211157c0d83138" || src != "wwn" {
		t.Fatalf("got %s %s", id, src)
	}
}
