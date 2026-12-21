package disks

import (
	"context"
	"encoding/json"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"teraops/agent/internal/execx"
)

// SMART is the latest SMART view of a disk. Counters are nil when the disk does not report them.
type SMART struct {
	// State: ok (values fresh), standby (disk asleep at the last check; values are from CollectedAt),
	// unavailable (see Reason) or pending (not checked yet).
	State string `json:"state"`
	// Reason when unavailable: missing (no smartctl), permission, usb_bridge, unsupported, error.
	Reason      string `json:"reason,omitempty"`
	Hint        string `json:"hint,omitempty"`
	CheckedAt   string `json:"checked_at,omitempty"`
	CollectedAt string `json:"collected_at,omitempty"`
	Passed      *bool  `json:"passed"`

	PowerOnHours         *int64 `json:"power_on_hours"`
	ReallocatedSectors   *int64 `json:"reallocated_sectors"`   // ATA 5
	PendingSectors       *int64 `json:"pending_sectors"`       // ATA 197
	OfflineUncorrectable *int64 `json:"offline_uncorrectable"` // ATA 198
	UDMACRCErrors        *int64 `json:"udma_crc_errors"`       // ATA 199

	CriticalWarning *int64 `json:"critical_warning"` // NVMe
	MediaErrors     *int64 `json:"media_errors"`
	PercentageUsed  *int64 `json:"percentage_used"`
	UnsafeShutdowns *int64 `json:"unsafe_shutdowns"`

	TemperatureC *float64 `json:"temperature_c"`
	// RotationRate from SMART: 0 for SSDs, rpm for HDDs; corrects the type behind USB bridges.
	RotationRate *int64 `json:"rotation_rate,omitempty"`
	ModelName    string `json:"model_name,omitempty"`
}

// Hints shown when SMART cannot be read.
const (
	HintMissing    = "install smartmontools"
	HintPermission = "needs root or CAP_SYS_RAWIO"
	HintUSBBridge  = "not available via USB bridge"
	HintNoSMART    = "the drive does not report SMART"
)

// smartJSON is the part of `smartctl --json -a` (smartmontools 7.x) that TeraOps reads.
type smartJSON struct {
	Smartctl struct {
		ExitStatus int `json:"exit_status"`
		Messages   []struct {
			String   string `json:"string"`
			Severity string `json:"severity"`
		} `json:"messages"`
	} `json:"smartctl"`
	ModelName    string `json:"model_name"`
	RotationRate *int64 `json:"rotation_rate"`
	SmartStatus  *struct {
		Passed *bool `json:"passed"`
	} `json:"smart_status"`
	ATAAttributes *struct {
		Table []struct {
			ID  int `json:"id"`
			Raw struct {
				Value int64 `json:"value"`
			} `json:"raw"`
		} `json:"table"`
	} `json:"ata_smart_attributes"`
	PowerOnTime *struct {
		Hours *int64 `json:"hours"`
	} `json:"power_on_time"`
	Temperature *struct {
		Current *float64 `json:"current"`
	} `json:"temperature"`
	NVMeLog *struct {
		CriticalWarning *int64   `json:"critical_warning"`
		Temperature     *float64 `json:"temperature"`
		PercentageUsed  *int64   `json:"percentage_used"`
		PowerOnHours    *int64   `json:"power_on_hours"`
		UnsafeShutdowns *int64   `json:"unsafe_shutdowns"`
		MediaErrors     *int64   `json:"media_errors"`
	} `json:"nvme_smart_health_information_log"`
}

func ptr[T any](v T) *T { return &v }

// ParseSmartctl reads smartctl JSON output. transport decides how a refusal is explained.
// The result has no timestamps; the caller sets CheckedAt and CollectedAt.
func ParseSmartctl(raw []byte, transport string) SMART {
	var j smartJSON
	if err := json.Unmarshal(raw, &j); err != nil {
		return SMART{State: "unavailable", Reason: "error", Hint: "could not read smartctl output"}
	}
	var text strings.Builder
	for _, m := range j.Smartctl.Messages {
		text.WriteString(strings.ToLower(m.String))
		text.WriteString("\n")
	}
	msg := text.String()
	switch {
	case strings.Contains(msg, "standby mode") || strings.Contains(msg, "sleep mode"):
		return SMART{State: "standby"}
	case strings.Contains(msg, "permission denied") || strings.Contains(msg, "operation not permitted"):
		return SMART{State: "unavailable", Reason: "permission", Hint: HintPermission}
	}
	hasData := j.SmartStatus != nil || j.ATAAttributes != nil || j.NVMeLog != nil
	if !hasData {
		if transport == "usb" || strings.Contains(msg, "usb bridge") || strings.Contains(msg, "specify device type") {
			return SMART{State: "unavailable", Reason: "usb_bridge", Hint: HintUSBBridge}
		}
		return SMART{State: "unavailable", Reason: "unsupported", Hint: HintNoSMART}
	}
	s := SMART{State: "ok", ModelName: strings.TrimSpace(j.ModelName), RotationRate: j.RotationRate}
	if j.SmartStatus != nil && j.SmartStatus.Passed != nil {
		s.Passed = ptr(*j.SmartStatus.Passed)
	}
	if j.PowerOnTime != nil {
		s.PowerOnHours = j.PowerOnTime.Hours
	}
	if j.Temperature != nil && j.Temperature.Current != nil && validDiskTemp(*j.Temperature.Current) {
		s.TemperatureC = ptr(*j.Temperature.Current)
	}
	if j.ATAAttributes != nil {
		for _, a := range j.ATAAttributes.Table {
			v := a.Raw.Value
			switch a.ID {
			case 5:
				s.ReallocatedSectors = ptr(v)
			case 197:
				s.PendingSectors = ptr(v)
			case 198:
				s.OfflineUncorrectable = ptr(v)
			case 199:
				s.UDMACRCErrors = ptr(v)
			}
		}
	}
	if n := j.NVMeLog; n != nil {
		s.CriticalWarning, s.MediaErrors, s.PercentageUsed, s.UnsafeShutdowns = n.CriticalWarning, n.MediaErrors,
			n.PercentageUsed, n.UnsafeShutdowns
		if s.PowerOnHours == nil {
			s.PowerOnHours = n.PowerOnHours
		}
		if s.TemperatureC == nil && n.Temperature != nil && validDiskTemp(*n.Temperature) {
			s.TemperatureC = ptr(*n.Temperature)
		}
	}
	return s
}

// validDiskTemp rejects impossible readings rather than showing a guessed value.
func validDiskTemp(v float64) bool { return v > 1 && v < 100 }

// smartReader runs smartctl. -n standby makes smartctl skip a sleeping disk instead of spinning it up.
type smartReader struct {
	runner execx.Runner
	binary string
	isRoot bool
}

func (r *smartReader) read(ctx context.Context, d blockDev) SMART {
	if _, err := r.runner.LookPath(r.binary); err != nil {
		return SMART{State: "unavailable", Reason: "missing", Hint: HintMissing}
	}
	dev := "/dev/" + d.Name
	args := []string{"--json", "-a", "-n", "standby", dev}
	res, _ := r.runner.Run(ctx, []string{"LC_ALL=C"}, r.binary, args...)
	s := ParseSmartctl([]byte(res.Stdout), d.Transport)
	if s.State == "unavailable" && s.Reason == "usb_bridge" {
		// Many USB-SATA bridges pass ATA commands through SAT when asked explicitly.
		res, _ = r.runner.Run(ctx, []string{"LC_ALL=C"}, r.binary, "--json", "-a", "-n", "standby", "-d", "sat", dev)
		if retry := ParseSmartctl([]byte(res.Stdout), d.Transport); retry.State != "unavailable" {
			s = retry
		}
	}
	if s.State == "unavailable" && s.Reason == "unsupported" && !r.isRoot {
		// Without root, smartctl often cannot open the device at all and says little about why.
		s.Reason, s.Hint = "permission", HintPermission
	}
	return s
}

// mergeSMART keeps the last good values when the disk is asleep, so the UI can say
// "standby, last value from <time>".
func mergeSMART(prev, next SMART, at time.Time) SMART {
	stamp := at.UTC().Format(time.RFC3339)
	next.CheckedAt = stamp
	switch next.State {
	case "ok":
		next.CollectedAt = stamp
		return next
	case "standby":
		kept := prev
		kept.State, kept.Reason, kept.Hint, kept.CheckedAt = "standby", "", "", stamp
		return kept
	}
	return next
}

// --- Temperature ---

// hwmonTemperature reads a drivetemp (SATA) or nvme hwmon sensor that belongs to the disk.
func hwmonTemperature(sysRoot string, name string) (*float64, string) {
	devDir := filepath.Join(sysRoot, "block", name, "device")
	// drivetemp registers under the SCSI device (device/hwmon/hwmonN); nvme under the controller (device/hwmonN).
	candidates, _ := filepath.Glob(filepath.Join(devDir, "hwmon", "hwmon*"))
	more, _ := filepath.Glob(filepath.Join(devDir, "hwmon[0-9]*"))
	candidates = append(candidates, more...)
	if len(candidates) == 0 {
		// Fall back to /sys/class/hwmon, matching the sensor's device link to the disk's device.
		want, err := filepath.EvalSymlinks(devDir)
		if err == nil {
			all, _ := filepath.Glob(filepath.Join(sysRoot, "class", "hwmon", "hwmon*"))
			for _, h := range all {
				if got, err := filepath.EvalSymlinks(filepath.Join(h, "device")); err == nil && got == want {
					candidates = append(candidates, h)
				}
			}
		}
	}
	for _, h := range candidates {
		kind := readTrim(filepath.Join(h, "name"))
		if kind != "drivetemp" && kind != "nvme" {
			continue
		}
		milli, err := strconv.ParseFloat(readTrim(filepath.Join(h, "temp1_input")), 64)
		if err != nil {
			continue
		}
		if v := milli / 1000; validDiskTemp(v) {
			return &v, kind
		}
	}
	return nil, ""
}
