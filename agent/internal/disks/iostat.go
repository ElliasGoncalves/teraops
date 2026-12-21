package disks

import (
	"bufio"
	"io"
	"strconv"
	"strings"
	"time"
)

// IO is the live activity of one disk over the last interval.
type IO struct {
	ReadBytesPerS  float64  `json:"read_bytes_per_s"`
	WriteBytesPerS float64  `json:"write_bytes_per_s"`
	ReadIOPS       float64  `json:"read_iops"`
	WriteIOPS      float64  `json:"write_iops"`
	BusyPercent    float64  `json:"busy_percent"`
	LatencyMs      *float64 `json:"latency_ms"` // average time per completed request; nil when idle
}

// diskCounters are the cumulative /proc/diskstats fields TeraOps uses.
type diskCounters struct {
	reads, sectorsRead, readMs   uint64
	writes, sectorsWritten, wrMs uint64
	ioTicksMs                    uint64
}

// ParseDiskstats reads /proc/diskstats into counters per kernel name.
func ParseDiskstats(r io.Reader) map[string]diskCounters {
	out := map[string]diskCounters{}
	sc := bufio.NewScanner(r)
	for sc.Scan() {
		f := strings.Fields(sc.Text())
		if len(f) < 14 {
			continue
		}
		n := func(i int) uint64 { v, _ := strconv.ParseUint(f[i], 10, 64); return v }
		out[f[2]] = diskCounters{
			reads: n(3), sectorsRead: n(5), readMs: n(6),
			writes: n(7), sectorsWritten: n(9), wrMs: n(10),
			ioTicksMs: n(12),
		}
	}
	return out
}

// rates turns two samples dt apart into per-second values. Counters that went backwards
// (device re-added, wrap) give nil rather than a nonsense spike.
func rates(prev, cur diskCounters, dt time.Duration) *IO {
	secs := dt.Seconds()
	if secs <= 0 || cur.reads < prev.reads || cur.writes < prev.writes || cur.sectorsRead < prev.sectorsRead ||
		cur.sectorsWritten < prev.sectorsWritten || cur.ioTicksMs < prev.ioTicksMs {
		return nil
	}
	reads, writes := float64(cur.reads-prev.reads), float64(cur.writes-prev.writes)
	out := &IO{
		ReadBytesPerS:  float64(cur.sectorsRead-prev.sectorsRead) * 512 / secs,
		WriteBytesPerS: float64(cur.sectorsWritten-prev.sectorsWritten) * 512 / secs,
		ReadIOPS:       reads / secs,
		WriteIOPS:      writes / secs,
		BusyPercent:    min(100, float64(cur.ioTicksMs-prev.ioTicksMs)/(secs*1000)*100),
	}
	if done := reads + writes; done > 0 && cur.readMs >= prev.readMs && cur.wrMs >= prev.wrMs {
		lat := float64((cur.readMs-prev.readMs)+(cur.wrMs-prev.wrMs)) / done
		out.LatencyMs = &lat
	}
	return out
}

// active reports whether the disk did any I/O between the two samples.
func active(prev, cur diskCounters) bool {
	return cur.reads != prev.reads || cur.writes != prev.writes || cur.ioTicksMs != prev.ioTicksMs
}
