// Package disks monitors physical disks on Linux: inventory with stable IDs, mount mapping, temperature,
// SMART health, live I/O and the processes or containers doing the I/O. Everything here only reads.
package disks

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// Disk is one physical disk as sent to the server.
type Disk struct {
	// ID is stable across reboots and renames: a hash of the WWN, else of model + serial.
	ID       string `json:"id"`
	IDSource string `json:"id_source"` // wwn, serial or path
	// Name is the current kernel name (sda, nvme0n1). It can change between boots: display only.
	Name              string   `json:"name"`
	Model             string   `json:"model"`
	Serial            string   `json:"serial"`
	WWN               string   `json:"wwn"`
	SizeBytes         uint64   `json:"size_bytes"`
	Type              string   `json:"type"`      // hdd, ssd, nvme
	Transport         string   `json:"transport"` // sata, nvme, usb, sas, virtio, other
	Mounts            []string `json:"mounts"`
	TemperatureC      *float64 `json:"temperature_c"`
	TemperatureSource string   `json:"temperature_source"` // drivetemp, nvme, smart or none
	TemperatureAt     string   `json:"temperature_at,omitempty"`
	IO                *IO      `json:"io"`
	SMART             SMART    `json:"smart"`
}

// skipPrefixes are block devices that are never physical disks.
var skipPrefixes = []string{"loop", "ram", "zram", "dm-", "md", "sr", "fd", "nbd", "zd", "rbd", "drbd"}

// blockDev is what the inventory scan finds in sysfs before live data is added.
type blockDev struct {
	Disk
	devNum     string // major:minor
	rotational bool
}

func readTrim(path string) string {
	raw, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(raw))
}

// udevProps reads the udev database entry of a block device (E:KEY=VALUE lines).
func udevProps(runRoot, devNum string) map[string]string {
	out := map[string]string{}
	if devNum == "" {
		return out
	}
	f, err := os.Open(filepath.Join(runRoot, "udev", "data", "b"+devNum))
	if err != nil {
		return out
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		line := sc.Text()
		if !strings.HasPrefix(line, "E:") {
			continue
		}
		if k, v, ok := strings.Cut(line[2:], "="); ok {
			out[k] = v
		}
	}
	return out
}

var udevEscape = regexp.MustCompile(`\\x([0-9a-fA-F]{2})`)

// decodeUdev turns ID_MODEL_ENC values ("Samsung\x20SSD") into plain text.
func decodeUdev(s string) string {
	return udevEscape.ReplaceAllStringFunc(s, func(m string) string {
		b, err := strconv.ParseUint(m[2:], 16, 8)
		if err != nil {
			return m
		}
		return string(rune(b))
	})
}

var nonHex = regexp.MustCompile(`[^0-9a-f]`)

// normalizeWWN returns lower-case hex digits for a real world wide name, or "" for none.
// Accepts udev ("0x5002538e..."), SCSI ("naa.5002538e...") and NVMe EUI ("eui.0025388b...") forms.
// T10 vendor IDs ("t10.ATA ...") and NVMe vendor strings ("nvme.144d-...") are not WWNs.
func normalizeWWN(raw string) string {
	s := strings.ToLower(strings.TrimSpace(raw))
	switch {
	case strings.HasPrefix(s, "0x"):
		s = s[2:]
	case strings.HasPrefix(s, "naa."), strings.HasPrefix(s, "eui."):
		s = s[4:]
	default:
		if strings.Contains(s, ".") {
			return ""
		}
	}
	s = nonHex.ReplaceAllString(s, "")
	if len(s) < 12 || strings.Trim(s, "0") == "" {
		return ""
	}
	return s
}

// StableID derives the opaque disk id the server and Prometheus labels use. Serials never leave as labels.
func StableID(wwn, model, serial, path string) (id, source string) {
	var key string
	switch {
	case wwn != "":
		key, source = "wwn:"+wwn, "wwn"
	case serial != "":
		key, source = "serial:"+strings.ToLower(model)+"|"+strings.ToLower(serial), "serial"
	default:
		key, source = "path:"+path, "path"
	}
	sum := sha256.Sum256([]byte(key))
	return "dsk_" + hex.EncodeToString(sum[:8]), source
}

func skipName(name string) bool {
	for _, p := range skipPrefixes {
		if strings.HasPrefix(name, p) {
			return true
		}
	}
	return false
}

// transportOf works out the bus from the sysfs device path, then udev.
func transportOf(sysRoot, name string, props map[string]string) string {
	if strings.HasPrefix(name, "nvme") {
		return "nvme"
	}
	link, _ := os.Readlink(filepath.Join(sysRoot, "block", name))
	switch {
	case strings.Contains(link, "/usb"):
		return "usb"
	case strings.Contains(link, "/virtio"):
		return "virtio"
	}
	switch props["ID_BUS"] {
	case "usb":
		return "usb"
	case "ata":
		return "sata"
	}
	switch {
	case strings.Contains(props["ID_PATH"], "-sas-"):
		return "sas"
	case strings.Contains(link, "/ata"), strings.Contains(props["ID_PATH"], "-ata-"):
		return "sata"
	}
	return "other"
}

// scanBlockDevices lists physical disks with their identity.
func scanBlockDevices(sysRoot, runRoot string) []blockDev {
	entries, err := os.ReadDir(filepath.Join(sysRoot, "block"))
	if err != nil {
		return nil
	}
	var out []blockDev
	for _, e := range entries {
		name := e.Name()
		if skipName(name) {
			continue
		}
		base := filepath.Join(sysRoot, "block", name)
		sectors, _ := strconv.ParseUint(readTrim(filepath.Join(base, "size")), 10, 64)
		if sectors == 0 {
			continue // empty card reader slot or ejected media
		}
		if _, err := os.Stat(filepath.Join(base, "device")); err != nil {
			continue // no backing hardware
		}
		devNum := readTrim(filepath.Join(base, "dev"))
		props := udevProps(runRoot, devNum)
		model := strings.TrimSpace(decodeUdev(props["ID_MODEL_ENC"]))
		if model == "" {
			model = strings.ReplaceAll(props["ID_MODEL"], "_", " ")
		}
		if model == "" {
			model = readTrim(filepath.Join(base, "device", "model"))
		}
		serial := props["ID_SERIAL_SHORT"]
		if serial == "" {
			serial = readTrim(filepath.Join(base, "device", "serial"))
		}
		wwn := normalizeWWN(props["ID_WWN_WITH_EXTENSION"])
		if wwn == "" {
			wwn = normalizeWWN(props["ID_WWN"])
		}
		if wwn == "" {
			wwn = normalizeWWN(readTrim(filepath.Join(base, "wwid")))
		}
		if wwn == "" {
			wwn = normalizeWWN(readTrim(filepath.Join(base, "device", "wwid")))
		}
		path := props["ID_PATH"]
		if path == "" {
			path, _ = os.Readlink(base)
		}
		id, source := StableID(wwn, model, serial, path)
		transport := transportOf(sysRoot, name, props)
		rotational := readTrim(filepath.Join(base, "queue", "rotational")) == "1"
		kind := "ssd"
		switch {
		case transport == "nvme":
			kind = "nvme"
		case rotational:
			kind = "hdd"
		}
		out = append(out, blockDev{
			Disk: Disk{ID: id, IDSource: source, Name: name, Model: model, Serial: serial, WWN: wwn,
				SizeBytes: sectors * 512, Type: kind, Transport: transport, Mounts: []string{}},
			devNum: devNum, rotational: rotational,
		})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out
}

// --- Mounts ---

var mountFSTypes = map[string]bool{
	"ext4": true, "ext3": true, "ext2": true, "xfs": true, "btrfs": true, "f2fs": true, "vfat": true,
	"exfat": true, "ntfs": true, "ntfs3": true, "jfs": true, "reiserfs": true, "bcachefs": true,
}

func skipMountPoint(m string) bool {
	for _, p := range []string{"/snap/", "/var/lib/docker/", "/var/snap/", "/run/", "/proc", "/sys", "/dev"} {
		if strings.HasPrefix(m, p) {
			return true
		}
	}
	return false
}

// parentDisks maps a kernel block name to the physical disks under it: a partition to its disk,
// a device-mapper or md device (LVM, LUKS, RAID) to every disk below it.
func parentDisks(sysRoot, name string, disks map[string]bool, depth int) []string {
	if depth > 8 {
		return nil
	}
	if disks[name] {
		return []string{name}
	}
	// A partition sits inside its disk's sysfs directory.
	for d := range disks {
		if _, err := os.Stat(filepath.Join(sysRoot, "block", d, name, "partition")); err == nil {
			return []string{d}
		}
	}
	slaves, err := os.ReadDir(filepath.Join(sysRoot, "block", name, "slaves"))
	if err != nil {
		return nil
	}
	seen := map[string]bool{}
	var out []string
	for _, s := range slaves {
		for _, p := range parentDisks(sysRoot, s.Name(), disks, depth+1) {
			if !seen[p] {
				seen[p] = true
				out = append(out, p)
			}
		}
	}
	return out
}

// mapperNames maps device-mapper names (/dev/mapper/<name>) to dm-N kernel names.
func mapperNames(sysRoot string) map[string]string {
	out := map[string]string{}
	entries, _ := os.ReadDir(filepath.Join(sysRoot, "block"))
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), "dm-") {
			if n := readTrim(filepath.Join(sysRoot, "block", e.Name(), "dm", "name")); n != "" {
				out[n] = e.Name()
			}
		}
	}
	return out
}

// mountsByDisk reads the mount table and returns mount points per physical disk kernel name.
func mountsByDisk(sysRoot, mountsFile string, devRoot string, disks map[string]bool) map[string][]string {
	out := map[string][]string{}
	f, err := os.Open(mountsFile)
	if err != nil {
		return out
	}
	defer f.Close()
	mapper := mapperNames(sysRoot)
	seen := map[string]bool{}
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		fields := strings.Fields(sc.Text())
		if len(fields) < 3 || !strings.HasPrefix(fields[0], "/dev/") {
			continue
		}
		source, point, fstype := fields[0], unescapeMount(fields[1]), fields[2]
		if !mountFSTypes[fstype] || skipMountPoint(point) || seen[point] {
			continue
		}
		var name string
		if m, ok := strings.CutPrefix(source, "/dev/mapper/"); ok {
			name = mapper[m]
		} else {
			// Follow /dev/disk/by-* style links where they exist; otherwise use the base name.
			if real, err := filepath.EvalSymlinks(filepath.Join(devRoot, strings.TrimPrefix(source, "/dev/"))); err == nil {
				name = filepath.Base(real)
			} else {
				name = filepath.Base(source)
			}
		}
		for _, d := range parentDisks(sysRoot, name, disks, 0) {
			out[d] = append(out[d], point)
		}
		seen[point] = true
	}
	for d := range out {
		sort.Strings(out[d])
	}
	return out
}

// unescapeMount decodes the octal escapes /proc/mounts uses for spaces and tabs.
func unescapeMount(s string) string {
	if !strings.Contains(s, `\`) {
		return s
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+3 < len(s) {
			if v, err := strconv.ParseUint(s[i+1:i+4], 8, 8); err == nil {
				b.WriteByte(byte(v))
				i += 3
				continue
			}
		}
		b.WriteByte(s[i])
	}
	return b.String()
}
