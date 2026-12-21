package disks

import (
	"context"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"time"

	"teraops/agent/internal/execx"
)

// Status tells the server what the disk monitor can see on this host.
type Status struct {
	Supported    bool   `json:"supported"`
	Note         string `json:"note,omitempty"`       // linux_only on other systems
	SmartHint    string `json:"smart_hint,omitempty"` // install smartmontools / needs root or CAP_SYS_RAWIO
	TopUsersHint string `json:"top_users_hint,omitempty"`
}

// Snapshot is one collection pass.
type Snapshot struct {
	Disks      []Disk
	Top        []User
	Containers []ContainerIO
	Status     Status
}

// Options configure the monitor. Roots are overridable for tests.
type Options struct {
	GOOS          string
	SysRoot       string // /sys
	ProcRoot      string // /proc
	RunRoot       string // /run (udev database)
	DevRoot       string // /dev
	DockerRoot    string // /var/lib/docker
	MountsFile    string // /proc/self/mounts
	Runner        execx.Runner
	Smartctl      string
	SMARTInterval time.Duration
	TopUsers      bool
	IsRoot        bool
	// SyncSMART runs SMART polls inline instead of in the background (tests).
	SyncSMART bool
	Now       func() time.Time
	Log       *slog.Logger
}

type tempReading struct {
	value  float64
	source string
	at     time.Time
}

// Monitor keeps the state between passes: previous counters, SMART results and last temperatures.
type Monitor struct {
	opt   Options
	smart *smartReader

	mu           sync.Mutex
	smartByID    map[string]SMART
	smartRunning bool
	lastSMART    time.Time
	smartSeen    map[string]bool

	prevStats map[string]diskCounters
	prevAt    time.Time
	temps     map[string]tempReading
	top       *topScanner
}

// New creates a monitor with Linux defaults for any root left empty.
func New(opt Options) *Monitor {
	def := func(v *string, d string) {
		if *v == "" {
			*v = d
		}
	}
	def(&opt.SysRoot, "/sys")
	def(&opt.ProcRoot, "/proc")
	def(&opt.RunRoot, "/run")
	def(&opt.DevRoot, "/dev")
	def(&opt.DockerRoot, "/var/lib/docker")
	def(&opt.MountsFile, filepath.Join(opt.ProcRoot, "self", "mounts"))
	def(&opt.Smartctl, "smartctl")
	if opt.SMARTInterval <= 0 {
		opt.SMARTInterval = 10 * time.Minute
	}
	if opt.Now == nil {
		opt.Now = time.Now
	}
	if opt.Log == nil {
		opt.Log = slog.Default()
	}
	return &Monitor{
		opt:       opt,
		smart:     &smartReader{runner: opt.Runner, binary: opt.Smartctl, isRoot: opt.IsRoot},
		smartByID: map[string]SMART{},
		smartSeen: map[string]bool{},
		temps:     map[string]tempReading{},
		top:       newTopScanner(opt.ProcRoot, opt.DockerRoot),
	}
}

// Collect takes one pass. It never fails: missing sources leave fields empty with a hint.
func (m *Monitor) Collect(ctx context.Context) Snapshot {
	snap := Snapshot{Disks: []Disk{}, Top: []User{}, Containers: []ContainerIO{}}
	if m.opt.GOOS != "linux" {
		snap.Status = Status{Supported: false, Note: "linux_only"}
		return snap
	}
	snap.Status.Supported = true
	now := m.opt.Now()
	devs := scanBlockDevices(m.opt.SysRoot, m.opt.RunRoot)
	names := map[string]bool{}
	for _, d := range devs {
		names[d.Name] = true
	}
	mounts := mountsByDisk(m.opt.SysRoot, m.opt.MountsFile, m.opt.DevRoot, names)

	var stats map[string]diskCounters
	if f, err := os.Open(filepath.Join(m.opt.ProcRoot, "diskstats")); err == nil {
		stats = ParseDiskstats(f)
		f.Close()
	}
	dt := now.Sub(m.prevAt)
	prevStats, hadPrev := m.prevStats, !m.prevAt.IsZero()
	m.prevStats, m.prevAt = stats, now

	m.maybePollSMART(ctx, devs, now)

	m.mu.Lock()
	smartByID := make(map[string]SMART, len(m.smartByID))
	for k, v := range m.smartByID {
		smartByID[k] = v
	}
	m.mu.Unlock()

	for _, bd := range devs {
		d := bd.Disk
		if ms := mounts[d.Name]; ms != nil {
			d.Mounts = ms
		}
		cur, okCur := stats[d.Name]
		prev, okPrev := prevStats[d.Name]
		wasActive := false
		if okCur && okPrev && hadPrev {
			d.IO = rates(prev, cur, dt)
			wasActive = active(prev, cur)
		}
		s, ok := smartByID[d.ID]
		if !ok {
			s = SMART{State: "pending"}
		}
		d.SMART = s
		if s.ModelName != "" {
			d.Model = s.ModelName
		}
		if d.Type != "nvme" && s.RotationRate != nil {
			if *s.RotationRate == 0 {
				d.Type = "ssd"
			} else {
				d.Type = "hdd"
			}
		}
		m.temperature(&d, wasActive, now)
		snap.Disks = append(snap.Disks, d)
		if s.State == "unavailable" && (s.Reason == "missing" || s.Reason == "permission") && snap.Status.SmartHint == "" {
			snap.Status.SmartHint = s.Hint
		}
	}
	if m.opt.TopUsers {
		snap.Top, snap.Containers, snap.Status.TopUsersHint = m.top.scan(now)
	}
	return snap
}

// temperature fills the disk temperature. An idle HDD's sensor is not read: on some drives reading it
// resets the spin-down timer, so the last reading is shown with its time instead.
func (m *Monitor) temperature(d *Disk, wasActive bool, now time.Time) {
	d.TemperatureSource = "none"
	readSensor := d.Type != "hdd" || wasActive
	if readSensor {
		if v, src := hwmonTemperature(m.opt.SysRoot, d.Name); v != nil {
			m.temps[d.ID] = tempReading{value: *v, source: src, at: now}
		}
	}
	if t, ok := m.temps[d.ID]; ok {
		v := t.value
		d.TemperatureC, d.TemperatureSource = &v, t.source
		if !t.at.Equal(now) {
			d.TemperatureAt = t.at.UTC().Format(time.RFC3339)
		}
		return
	}
	if d.SMART.TemperatureC != nil {
		v := *d.SMART.TemperatureC
		d.TemperatureC, d.TemperatureSource, d.TemperatureAt = &v, "smart", d.SMART.CollectedAt
	}
}

// maybePollSMART starts a SMART pass when the interval has passed or a new disk appeared.
func (m *Monitor) maybePollSMART(ctx context.Context, devs []blockDev, now time.Time) {
	m.mu.Lock()
	due := m.lastSMART.IsZero() || now.Sub(m.lastSMART) >= m.opt.SMARTInterval
	for _, d := range devs {
		if !m.smartSeen[d.ID] {
			due = true
		}
	}
	if !due || m.smartRunning || len(devs) == 0 {
		m.mu.Unlock()
		return
	}
	m.smartRunning = true
	m.lastSMART = now
	for _, d := range devs {
		m.smartSeen[d.ID] = true
	}
	m.mu.Unlock()

	run := func(ctx context.Context) {
		defer func() {
			m.mu.Lock()
			m.smartRunning = false
			m.mu.Unlock()
		}()
		for _, d := range devs {
			dctx, cancel := context.WithTimeout(ctx, 60*time.Second)
			res := m.smart.read(dctx, d)
			cancel()
			m.mu.Lock()
			m.smartByID[d.ID] = mergeSMART(m.smartByID[d.ID], res, m.opt.Now())
			m.mu.Unlock()
		}
	}
	if m.opt.SyncSMART {
		run(ctx)
		return
	}
	// The SMART pass outlives a single metrics pass: give it its own deadline.
	go func() {
		bctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
		defer cancel()
		run(bctx)
	}()
}
