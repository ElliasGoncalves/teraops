package collect

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// raplReader computes CPU package power from Linux powercap energy counters (Intel RAPL; recent AMD CPUs
// expose the same interface). The counters are root-only on current kernels: without root, power is nil.
type raplReader struct {
	zones []raplZone
	last  map[string]raplSample
}

type raplZone struct {
	energyPath string
	maxRange   uint64
}

type raplSample struct {
	energy uint64
	at     time.Time
}

func newRAPL(root string) *raplReader {
	r := &raplReader{last: map[string]raplSample{}}
	matches, _ := filepath.Glob(filepath.Join(root, "intel-rapl:[0-9]*"))
	for _, dir := range matches {
		if strings.Count(filepath.Base(dir), ":") != 1 { // packages only, not sub-zones (core, uncore, dram)
			continue
		}
		name, _ := os.ReadFile(filepath.Join(dir, "name"))
		if !strings.HasPrefix(strings.TrimSpace(string(name)), "package") {
			continue
		}
		maxRange, _ := readUint(filepath.Join(dir, "max_energy_range_uj"))
		r.zones = append(r.zones, raplZone{energyPath: filepath.Join(dir, "energy_uj"), maxRange: maxRange})
	}
	if len(r.zones) == 0 {
		return nil
	}
	return r
}

// watts returns the summed package power since the previous call, or nil if unreadable or first call.
func (r *raplReader) watts(now time.Time) *float64 {
	if r == nil {
		return nil
	}
	total, ok := 0.0, true
	for _, z := range r.zones {
		energy, err := readUint(z.energyPath)
		if err != nil {
			return nil
		}
		prev, seen := r.last[z.energyPath]
		r.last[z.energyPath] = raplSample{energy: energy, at: now}
		if !seen {
			ok = false
			continue
		}
		dt := now.Sub(prev.at).Seconds()
		if dt <= 0 {
			ok = false
			continue
		}
		delta := energy - prev.energy
		if energy < prev.energy { // counter wrapped
			delta = z.maxRange - prev.energy + energy
		}
		total += float64(delta) / 1e6 / dt
	}
	if !ok || total < 0 || total > 2000 {
		return nil
	}
	return &total
}

func readUint(path string) (uint64, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return 0, err
	}
	return strconv.ParseUint(strings.TrimSpace(string(raw)), 10, 64)
}
