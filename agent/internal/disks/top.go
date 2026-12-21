package disks

import (
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// User is one entry of the live "top disk users" snapshot: a container or a host process.
type User struct {
	Kind           string  `json:"kind"` // container or process
	Name           string  `json:"name"`
	PID            int     `json:"pid,omitempty"`
	Processes      int     `json:"processes,omitempty"` // container: processes seen doing I/O
	ReadBytesPerS  float64 `json:"read_bytes_per_s"`
	WriteBytesPerS float64 `json:"write_bytes_per_s"`
}

// ContainerIO is the read/write rate of one container; stored as a bounded series.
type ContainerIO struct {
	Name           string  `json:"name"`
	ReadBytesPerS  float64 `json:"read_bytes_per_s"`
	WriteBytesPerS float64 `json:"write_bytes_per_s"`
}

// Hints for the process scan.
const HintTopNeedsRoot = "needs root to read other processes' I/O"

const (
	topLimit       = 10
	containerLimit = 64
)

// containerID finds a Docker container in a cgroup v2 path, for the systemd driver
// (".../docker-<id>.scope") and the cgroupfs driver ("/docker/<id>").
var containerID = regexp.MustCompile(`(?:docker-|/docker/)([0-9a-f]{64})`)

// ContainerIDFromCgroup returns the container id of a /proc/<pid>/cgroup file, or "".
func ContainerIDFromCgroup(content string) string {
	for _, line := range strings.Split(content, "\n") {
		if m := containerID.FindStringSubmatch(line); m != nil {
			return m[1]
		}
	}
	return ""
}

// ParseProcIO reads read_bytes and write_bytes (bytes that reached the storage layer) from /proc/<pid>/io.
func ParseProcIO(content string) (read, write uint64, ok bool) {
	var gotR, gotW bool
	for _, line := range strings.Split(content, "\n") {
		k, v, found := strings.Cut(line, ":")
		if !found {
			continue
		}
		n, err := strconv.ParseUint(strings.TrimSpace(v), 10, 64)
		if err != nil {
			continue
		}
		switch k {
		case "read_bytes":
			read, gotR = n, true
		case "write_bytes":
			write, gotW = n, true
		}
	}
	return read, write, gotR && gotW
}

// startTime returns field 22 of /proc/<pid>/stat, which tells a reused pid from the old process.
func startTime(stat string) string {
	end := strings.LastIndexByte(stat, ')')
	if end < 0 {
		return ""
	}
	f := strings.Fields(stat[end+1:])
	if len(f) < 20 {
		return ""
	}
	return f[19]
}

type procInfo struct {
	start     string
	comm      string
	container string // container id or ""
	read      uint64
	write     uint64
}

// topScanner keeps the previous counters of every process to compute rates.
type topScanner struct {
	procRoot   string
	dockerRoot string
	prev       map[int]procInfo
	prevAt     time.Time
	names      map[string]string // container id -> name
}

func newTopScanner(procRoot, dockerRoot string) *topScanner {
	return &topScanner{procRoot: procRoot, dockerRoot: dockerRoot, prev: map[int]procInfo{}, names: map[string]string{}}
}

// containerName reads the name from Docker's own config file, read-only; never the Docker socket.
func (t *topScanner) containerName(id string) string {
	if n, ok := t.names[id]; ok {
		return n
	}
	name := id[:12]
	raw, err := os.ReadFile(filepath.Join(t.dockerRoot, "containers", id, "config.v2.json"))
	if err == nil {
		var cfg struct {
			Name string `json:"Name"`
		}
		if json.Unmarshal(raw, &cfg) == nil && strings.TrimPrefix(cfg.Name, "/") != "" {
			name = strings.TrimPrefix(cfg.Name, "/")
		}
	}
	if len(t.names) > 1024 {
		t.names = map[string]string{}
	}
	t.names[id] = name
	return name
}

// scan reads every process once and returns the top users, per-container rates and a hint
// when most processes could not be read (not running as root).
func (t *topScanner) scan(now time.Time) ([]User, []ContainerIO, string) {
	entries, err := os.ReadDir(t.procRoot)
	if err != nil {
		return []User{}, []ContainerIO{}, ""
	}
	cur := map[int]procInfo{}
	denied, total := 0, 0
	for _, e := range entries {
		pid, err := strconv.Atoi(e.Name())
		if err != nil {
			continue
		}
		dir := filepath.Join(t.procRoot, e.Name())
		statRaw, err := os.ReadFile(filepath.Join(dir, "stat"))
		if err != nil {
			continue // exited
		}
		total++
		ioRaw, err := os.ReadFile(filepath.Join(dir, "io"))
		if err != nil {
			if os.IsPermission(err) {
				denied++
			}
			continue
		}
		r, w, ok := ParseProcIO(string(ioRaw))
		if !ok {
			continue
		}
		info := procInfo{start: startTime(string(statRaw)), read: r, write: w}
		if old, seen := t.prev[pid]; seen && old.start == info.start {
			info.comm, info.container = old.comm, old.container
		} else {
			info.comm = readTrim(filepath.Join(dir, "comm"))
			if cg, err := os.ReadFile(filepath.Join(dir, "cgroup")); err == nil {
				info.container = ContainerIDFromCgroup(string(cg))
			}
		}
		cur[pid] = info
	}
	dt := now.Sub(t.prevAt).Seconds()
	first := t.prevAt.IsZero()
	prev := t.prev
	t.prev, t.prevAt = cur, now

	hint := ""
	if total > 0 && denied*2 > total {
		hint = HintTopNeedsRoot
	}
	if first || dt <= 0 {
		return []User{}, []ContainerIO{}, hint
	}
	containers := map[string]*User{}
	var users []User
	for pid, info := range cur {
		old, ok := prev[pid]
		if !ok || old.start != info.start || info.read < old.read || info.write < old.write {
			continue // new process or pid reuse: no rate yet
		}
		rd, wr := float64(info.read-old.read)/dt, float64(info.write-old.write)/dt
		if info.container != "" {
			c := containers[info.container]
			if c == nil {
				c = &User{Kind: "container", Name: t.containerName(info.container)}
				containers[info.container] = c
			}
			c.ReadBytesPerS += rd
			c.WriteBytesPerS += wr
			if rd+wr > 0 {
				c.Processes++
			}
			continue
		}
		if rd+wr > 0 {
			users = append(users, User{Kind: "process", Name: info.comm, PID: pid, ReadBytesPerS: rd, WriteBytesPerS: wr})
		}
	}
	perContainer := []ContainerIO{}
	for _, c := range containers {
		perContainer = append(perContainer, ContainerIO{Name: c.Name, ReadBytesPerS: c.ReadBytesPerS, WriteBytesPerS: c.WriteBytesPerS})
		if c.ReadBytesPerS+c.WriteBytesPerS > 0 {
			users = append(users, *c)
		}
	}
	sort.Slice(users, func(i, j int) bool {
		a, b := users[i].ReadBytesPerS+users[i].WriteBytesPerS, users[j].ReadBytesPerS+users[j].WriteBytesPerS
		if a != b {
			return a > b
		}
		return users[i].Name < users[j].Name
	})
	if len(users) > topLimit {
		users = users[:topLimit]
	}
	if users == nil {
		users = []User{}
	}
	sort.Slice(perContainer, func(i, j int) bool { return perContainer[i].Name < perContainer[j].Name })
	if len(perContainer) > containerLimit {
		perContainer = perContainer[:containerLimit]
	}
	return users, perContainer, hint
}
