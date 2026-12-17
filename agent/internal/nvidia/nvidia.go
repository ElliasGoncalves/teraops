// Package nvidia reads GPU data from nvidia-smi and applies power limits. GPUs are identified by UUID.
package nvidia

import (
	"context"
	"encoding/csv"
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"
	"time"

	"teraops/agent/internal/execx"
)

// QueryFields are requested from nvidia-smi, in this order.
var QueryFields = []string{
	"index", "uuid", "name", "temperature.gpu", "power.draw", "power.limit", "power.min_limit",
	"power.max_limit", "power.default_limit", "utilization.gpu", "memory.used", "memory.total", "fan.speed",
	"driver_version",
}

// GPU is one card's current state. Nil pointers mean "not reported".
type GPU struct {
	UUID               string   `json:"uuid"`
	Index              int      `json:"index"`
	Name               string   `json:"name"`
	TemperatureC       *float64 `json:"temperature_c"`
	PowerW             *float64 `json:"power_w"`
	PowerLimitW        *float64 `json:"power_limit_w"`
	PowerLimitMinW     *float64 `json:"power_limit_min_w"`
	PowerLimitMaxW     *float64 `json:"power_limit_max_w"`
	PowerDefaultW      *float64 `json:"power_default_w"`
	UtilizationPercent *float64 `json:"utilization_percent"`
	MemoryUsedBytes    *int64   `json:"memory_used_bytes"`
	MemoryTotalBytes   *int64   `json:"memory_total_bytes"`
	FanPercent         *float64 `json:"fan_percent"`
	DriverVersion      string   `json:"-"`
}

// ErrNotAvailable means nvidia-smi is not installed (no NVIDIA GPU or driver).
var ErrNotAvailable = errors.New("nvidia-smi not available")

// Client talks to nvidia-smi.
type Client struct {
	Runner execx.Runner
	Binary string
}

// Query returns every GPU. It returns ErrNotAvailable when nvidia-smi is missing.
func (c *Client) Query(ctx context.Context) ([]GPU, error) {
	if _, err := c.Runner.LookPath(c.Binary); err != nil {
		return nil, ErrNotAvailable
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	res, err := c.Runner.Run(ctx, nil, c.Binary,
		"--query-gpu="+strings.Join(QueryFields, ","), "--format=csv,noheader,nounits")
	if err != nil {
		return nil, fmt.Errorf("nvidia-smi query failed: %w", err)
	}
	return Parse(res.Stdout)
}

// Parse reads the CSV produced by Query.
func Parse(output string) ([]GPU, error) {
	r := csv.NewReader(strings.NewReader(strings.TrimSpace(output)))
	r.TrimLeadingSpace = true
	r.FieldsPerRecord = -1
	records, err := r.ReadAll()
	if err != nil {
		return nil, fmt.Errorf("parse nvidia-smi output: %w", err)
	}
	gpus := []GPU{}
	for _, rec := range records {
		if len(rec) < len(QueryFields) {
			continue
		}
		idx, err := strconv.Atoi(strings.TrimSpace(rec[0]))
		if err != nil {
			continue
		}
		g := GPU{
			Index:              idx,
			UUID:               strings.TrimSpace(rec[1]),
			Name:               strings.TrimSpace(rec[2]),
			TemperatureC:       num(rec[3]),
			PowerW:             num(rec[4]),
			PowerLimitW:        num(rec[5]),
			PowerLimitMinW:     num(rec[6]),
			PowerLimitMaxW:     num(rec[7]),
			PowerDefaultW:      num(rec[8]),
			UtilizationPercent: num(rec[9]),
			MemoryUsedBytes:    mib(rec[10]),
			MemoryTotalBytes:   mib(rec[11]),
			FanPercent:         num(rec[12]),
			DriverVersion:      strings.TrimSpace(rec[13]),
		}
		if g.UUID == "" {
			continue
		}
		gpus = append(gpus, g)
	}
	return gpus, nil
}

func num(field string) *float64 {
	v, err := strconv.ParseFloat(strings.TrimSpace(field), 64)
	if err != nil || math.IsNaN(v) || math.IsInf(v, 0) {
		return nil // "[N/A]", "[Not Supported]" and similar
	}
	return &v
}

func mib(field string) *int64 {
	v := num(field)
	if v == nil {
		return nil
	}
	b := int64(*v * 1024 * 1024)
	return &b
}

// FindByUUID returns the GPU with that UUID.
func FindByUUID(gpus []GPU, uuid string) (GPU, bool) {
	for _, g := range gpus {
		if g.UUID == uuid {
			return g, true
		}
	}
	return GPU{}, false
}

// ValidateLimit checks a power limit against the card's own min/max.
func ValidateLimit(g GPU, watts int) error {
	if g.PowerLimitMinW == nil || g.PowerLimitMaxW == nil {
		return fmt.Errorf("GPU %s does not report power limit bounds", g.UUID)
	}
	if float64(watts) < *g.PowerLimitMinW || float64(watts) > *g.PowerLimitMaxW {
		return fmt.Errorf("power limit %d W outside %.0f-%.0f W for GPU %s", watts, *g.PowerLimitMinW,
			*g.PowerLimitMaxW, g.UUID)
	}
	return nil
}

// ReducedLimit computes percent of the default limit, kept within min/max.
func ReducedLimit(g GPU, percent int) (int, error) {
	if g.PowerDefaultW == nil || g.PowerLimitMinW == nil || g.PowerLimitMaxW == nil {
		return 0, fmt.Errorf("GPU %s does not report power limits", g.UUID)
	}
	target := math.Round(*g.PowerDefaultW * float64(percent) / 100)
	target = math.Max(target, math.Ceil(*g.PowerLimitMinW))
	target = math.Min(target, math.Floor(*g.PowerLimitMaxW))
	return int(target), nil
}

// SetLimitArgs is the nvidia-smi command line for a power limit (by UUID).
func (c *Client) SetLimitArgs(uuid string, watts int) []string {
	return []string{"-i", uuid, "-pl", strconv.Itoa(watts)}
}
