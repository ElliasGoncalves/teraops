import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { DeviceDetail } from "./DeviceDetail";
import { monitorNote, smartStatus } from "./DeviceDisks";
import { DeviceCard } from "../components/DeviceCard";
import { device, mockFetch, renderWithRouter } from "../test-utils";
import type { DeviceDisks, PhysicalDisk } from "../types";

afterEach(() => vi.unstubAllGlobals());

const ID = "dev_00000000000000000001";

function disk(over: Partial<PhysicalDisk> = {}): PhysicalDisk {
  return {
    id: "dsk_00000000000000a1", present: true, name: "sda", model: "Samsung SSD 870 EVO 1TB", serial: "SIM0TEST0001",
    id_source: "wwn", size_bytes: 1000204886016, type: "ssd", transport: "sata", kind_label: "SATA SSD",
    mounts: ["/", "/boot/efi"], temperature_c: 38, temp_warning_c: 65, temp_critical_c: 70, temperature_level: "ok",
    temperature_source: "hwmon", temperature_at: null,
    io: { read_bytes_per_s: 2 * 1024 * 1024, write_bytes_per_s: 512 * 1024, read_iops: 40, write_iops: 12, busy_percent: 7, latency_ms: 0.4 },
    smart: { state: "ok", checked_at: new Date().toISOString(), collected_at: new Date().toISOString(), passed: true,
      power_on_hours: 8123, reallocated_sectors: 0, pending_sectors: 0, offline_uncorrectable: 0, udma_crc_errors: 0 },
    health: "ok", health_reasons: [], first_seen_at: null, last_seen_at: null,
    ...over,
  };
}

function disksReply(over: Partial<DeviceDisks> = {}): DeviceDisks {
  return {
    disks: [
      disk(),
      disk({ id: "dsk_00000000000000b2", name: "sdb", model: "Samsung SSD 870 EVO 2TB", mounts: ["/data"], temperature_c: 67, temp_warning_c: 60, temp_critical_c: 72, temperature_level: "warning",
        smart: { state: "ok", passed: true, pending_sectors: 2, reallocated_sectors: 0, udma_crc_errors: 0 },
        health: "warning", health_reasons: ["2 pending sectors"] }),
    ],
    top: [
      { kind: "container", name: "postgres", processes: 3, read_bytes_per_s: 3 * 1024 * 1024, write_bytes_per_s: 1024 * 1024 },
      { kind: "process", name: "rsync", pid: 4242, read_bytes_per_s: 0, write_bytes_per_s: 4096 },
    ],
    monitor: { supported: true, note: "", smart_hint: "", top_users_hint: "" },
    received_at: new Date().toISOString(),
    online: true,
    ...over,
  };
}

function renderDetail(reply: DeviceDisks) {
  const calls = mockFetch({
    [`GET /v1/devices/${ID}`]: { body: { data: device({ metrics: { gpus: [], power_w: 100 }, updates: { counts: {}, total: 0, checked_at: null, items: [] } }) } },
    [`GET /v1/devices/${ID}/commands`]: { body: { data: [] } },
    [`GET /v1/devices/${ID}/disks`]: { body: { data: reply } },
    [`GET /v1/devices/${ID}/history`]: { body: { data: { metric: "disk_temperature", range: "24h", step: 300, unit: "celsius", series: [] } } },
  });
  renderWithRouter(<Routes><Route path="/devices/:id" element={<DeviceDetail />} /></Routes>, `/devices/${ID}`);
  return calls;
}

describe("Disks section", () => {
  it("shows one card per disk with type, mounts, live I/O, SMART badge and counters", async () => {
    renderDetail(disksReply());
    const root = await screen.findByRole("article", { name: "Disk Samsung SSD 870 EVO 1TB" });
    expect(root).toHaveTextContent("SATA SSD");
    expect(root).toHaveTextContent("/, /boot/efi");
    expect(root).toHaveTextContent("2.0 MB/s");
    expect(root).toHaveTextContent("512.0 KB/s");
    expect(root).toHaveTextContent("52");
    expect(root).toHaveTextContent("8,123 h");
    expect(within(root).getByText("SMART OK")).toBeInTheDocument();
    const second = screen.getByRole("article", { name: "Disk Samsung SSD 870 EVO 2TB" });
    expect(within(second).getByText("SMART warning")).toBeInTheDocument();
    expect(second).toHaveTextContent("2 pending sectors");
    // The level comes from the API (Settings thresholds for this type), with the limits in the tooltip.
    expect(within(second).getByText("67 °C")).toHaveClass("t-warning");
    expect(within(second).getByText("67 °C").closest(".stat")).toHaveAttribute("title",
      "SATA SSD limits: warning above 60 °C, critical above 72 °C (Settings)");
    expect(within(root).getByText("38 °C")).not.toHaveClass("t-warning");
  });

  it("asks for per-disk history with the disk ID and follows the disk and range selectors", async () => {
    const calls = renderDetail(disksReply());
    await screen.findByRole("article", { name: "Disk Samsung SSD 870 EVO 1TB" });
    await waitFor(() => expect(calls.some((c) => c.url.includes("metric=disk_temperature") && c.url.includes("disk=dsk_00000000000000a1"))).toBe(true));
    for (const m of ["disk_throughput", "disk_iops", "disk_busy"]) {
      expect(calls.some((c) => c.url.includes(`metric=${m}`))).toBe(true);
    }
    await userEvent.click(within(screen.getByRole("group", { name: "Disk" })).getByRole("button", { name: "/data" }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("disk=dsk_00000000000000b2"))).toBe(true));
    await userEvent.click(within(screen.getByRole("group", { name: "Disk history range" })).getByRole("button", { name: "7d" }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("disk=dsk_00000000000000b2") && c.url.includes("range=7d"))).toBe(true));
    // The page-level selector follows: one range for the whole page.
    expect(within(screen.getByRole("group", { name: "Time range" })).getByRole("button", { name: "7d" })).toHaveAttribute("aria-pressed", "true");
  });

  it("lists the top disk users by container or process", async () => {
    renderDetail(disksReply());
    const row = (await screen.findByText("postgres")).closest("tr")!;
    expect(row).toHaveTextContent("container");
    expect(row).toHaveTextContent("3 processes");
    expect(row).toHaveTextContent("3.0 MB/s");
    expect(screen.getByText("rsync").closest("tr")!).toHaveTextContent("pid 4242");
  });

  it("explains Linux only, and shows agent hints", async () => {
    renderDetail(disksReply({ disks: [], top: [], monitor: { supported: false, note: "linux_only", smart_hint: "", top_users_hint: "" } }));
    expect(await screen.findByText("Physical disk monitoring is Linux only.")).toBeInTheDocument();
    expect(screen.queryByText("Top disk users")).toBeNull();
  });

  it("shows the smartctl hint from the agent", async () => {
    renderDetail(disksReply({ monitor: { supported: true, note: "", smart_hint: "install smartmontools", top_users_hint: "" } }));
    expect(await screen.findByText("Agent: install smartmontools")).toBeInTheDocument();
  });
});

describe("disk helpers", () => {
  it("describes SMART freshness, standby and unavailable", () => {
    expect(smartStatus({ state: "standby", collected_at: "2026-12-20T10:00:00Z" })).toMatch(/^standby, last value from /);
    expect(smartStatus({ state: "standby" })).toContain("never wakes");
    expect(smartStatus({ state: "unavailable", hint: "not available via USB bridge" })).toBe("SMART not available: not available via USB bridge");
    expect(smartStatus({ state: "pending" })).toBe("SMART check pending");
  });

  it("notes old agents and disabled monitoring", () => {
    expect(monitorNote(disksReply({ disks: [], monitor: null }))).toContain("agent 0.2.0");
    expect(monitorNote(disksReply({ monitor: { supported: false, note: "disabled", smart_hint: "", top_users_hint: "" } }))).toContain("turned off");
    expect(monitorNote(disksReply())).toBeNull();
  });
});

describe("DeviceCard disks", () => {
  it("shows the disk max temperature and a red badge when a disk is not healthy", () => {
    const d = device();
    renderWithRouter(<DeviceCard device={{ ...d, summary: { ...d.summary, disk_count: 2, disk_max_temperature_c: 41, disks_unhealthy: 1,
      disk_temperature_level: "ok" } }} />);
    expect(screen.getByText("Disk max temp")).toBeInTheDocument();
    expect(screen.getByText("41 °C")).not.toHaveClass("t-warning");
    expect(screen.getByText("1 disk not healthy").closest(".badge")).toHaveClass("critical");
  });

  it("colours the disk temperature by the level the API computed from Settings, not by fixed limits", () => {
    const d = device();
    // 41 °C would be fine under any default limit; an edited HDD threshold made it critical.
    renderWithRouter(<DeviceCard device={{ ...d, summary: { ...d.summary, disk_count: 1, disk_max_temperature_c: 41,
      disks_unhealthy: 0, disk_temperature_level: "critical" } }} />);
    expect(screen.getByText(/41 °C/)).toHaveClass("t-critical");
  });

  it("hides the disk temperature when the agent reports no physical disks", () => {
    renderWithRouter(<DeviceCard device={device()} />);
    expect(screen.queryByText("Disk max temp")).toBeNull();
  });
});
