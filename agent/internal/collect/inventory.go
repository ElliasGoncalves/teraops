package collect

import (
	"context"

	"github.com/shirou/gopsutil/v4/cpu"
	"github.com/shirou/gopsutil/v4/host"
	"github.com/shirou/gopsutil/v4/mem"
)

// Inventory describes the hardware and OS (sent with each report).
func (c *Collector) Inventory(ctx context.Context) map[string]any {
	inv := map[string]any{"goos": c.GOOS}
	if h, err := host.InfoWithContext(ctx); err == nil {
		inv["hostname"] = h.Hostname
		inv["os_name"] = h.Platform
		inv["os_version"] = h.PlatformVersion
		inv["kernel"] = h.KernelVersion
		inv["arch"] = h.KernelArch
		inv["virtualization"] = h.VirtualizationRole
	}
	if info, err := cpu.InfoWithContext(ctx); err == nil && len(info) > 0 {
		inv["cpu_model"] = info[0].ModelName
	}
	if n, err := cpu.CountsWithContext(ctx, false); err == nil {
		inv["cpu_physical_cores"] = n
	}
	if n, err := cpu.CountsWithContext(ctx, true); err == nil {
		inv["cpu_logical_cores"] = n
	}
	if vm, err := mem.VirtualMemoryWithContext(ctx); err == nil {
		inv["memory_total_bytes"] = vm.Total
	}
	disks := []map[string]any{}
	for _, d := range c.disks(ctx) {
		disks = append(disks, map[string]any{"mount": d.Mount, "total_bytes": d.TotalBytes})
	}
	inv["disks"] = disks
	gpus := []map[string]any{}
	if list, err := c.GPU.Query(ctx); err == nil {
		for _, g := range list {
			entry := map[string]any{"index": g.Index, "uuid": g.UUID, "name": g.Name, "driver_version": g.DriverVersion}
			if g.MemoryTotalBytes != nil {
				entry["memory_total_bytes"] = *g.MemoryTotalBytes
			}
			if g.PowerDefaultW != nil {
				entry["power_default_w"] = *g.PowerDefaultW
			}
			gpus = append(gpus, entry)
		}
	}
	inv["gpus"] = gpus
	return inv
}
