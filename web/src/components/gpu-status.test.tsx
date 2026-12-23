import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { DeviceCard } from "./DeviceCard";
import { GpuDot, gpuTooltip } from "./GpuStatus";
import { DeviceDetail } from "../pages/DeviceDetail";
import { device, mockFetch, renderWithRouter } from "../test-utils";
import type { Gpu, GpuActivity, GpuState, GpuStatus } from "../types";

afterEach(() => vi.unstubAllGlobals());

function status(index: number, state: GpuState, util: number, label = ""): GpuStatus {
  return { index, uuid: `GPU-${index}`, label, utilization_percent: util, temperature_c: state === "critical" ? 88 : 55,
    power_w: util > 5 ? 160 : 14, state };
}

const STATUS = [status(0, "idle", 1, "spare"), status(1, "working", 97, "render worker 1"), status(2, "warning", 99),
  status(3, "critical", 99)];

function gpu(index: number, util: number, temp = 55): Gpu {
  return { uuid: `GPU-${index}`, index, name: "NVIDIA GeForce RTX 3070", temperature_c: temp, power_w: util > 5 ? 160 : 14,
    power_limit_w: 200, power_limit_min_w: 100, power_limit_max_w: 240, power_default_w: 220, utilization_percent: util,
    memory_used_bytes: 1e9, memory_total_bytes: 8e9, fan_percent: 40 };
}

function gpuDevice(actions: string[]) {
  return device({
    summary: { ...device().summary, gpu_count: 2, gpu_temp_warning_c: 70, gpu_temp_critical_c: 75,
      gpus: [status(0, "idle", 2), { ...status(3, "working", 98, "render worker 1"), temperature_c: 72 }] },
    metrics: { gpus: [gpu(0, 2), gpu(3, 98, 72)], power_w: 300 },
    capabilities: { actions, services: [], dry_run: true },
    updates: { counts: {}, total: 0, checked_at: null, items: [] },
    gpu_labels: { "GPU-3": "render worker 1" },
  });
}

function activity(busy: boolean[]): GpuActivity {
  return { window_seconds: 60, busy_above_percent: 5, source: "history", gpus: [
    { ...status(0, "idle", 2), max_utilization_percent: busy[0] ? 40 : 3, busy: busy[0] },
    { ...status(3, "working", 98, "render worker 1"), max_utilization_percent: busy[1] ? 99 : 2, busy: busy[1] },
  ] };
}

function renderDevice(d: ReturnType<typeof device>, act: GpuActivity) {
  const calls = mockFetch({
    "GET /v1/devices/dev_00000000000000000001": { body: { data: d } },
    "GET /v1/devices/dev_00000000000000000001/commands": { body: { data: [] } },
    "GET /v1/devices/dev_00000000000000000001/history": { body: { data: { metric: "cpu", range: "24h", step: 300, unit: "percent", series: [] } } },
    "GET /v1/devices/dev_00000000000000000001/gpu-activity": { body: { data: act } },
  });
  renderWithRouter(<Routes><Route path="/devices/:id" element={<DeviceDetail />} /></Routes>, "/devices/dev_00000000000000000001");
  return calls;
}

describe("GPU status dots", () => {
  it("shows one dot per GPU on the overview card, with a tooltip and text for screen readers", () => {
    renderWithRouter(<DeviceCard device={device({ summary: { ...device().summary, gpu_count: 4, gpus: STATUS } })} />);
    const group = screen.getByRole("group", { name: "GPU status: 3 of 4 working or hot" });
    const dots = group.querySelectorAll(".gpu-dot");
    expect([...dots].map((d) => d.getAttribute("data-state"))).toEqual(["idle", "working", "warning", "critical"]);
    expect(dots[1]).toHaveAttribute("title", "GPU 1 · render worker 1: working — utilization 97%, 55 °C, 160 W");
    // Not colour alone: each dot carries its state in words.
    expect(within(group).getByText("GPU 0 · spare: idle — utilization 1%, 55 °C, 14 W")).toHaveClass("sr-only");
    expect(within(group).getByText(/GPU 3: at critical temperature/)).toBeInTheDocument();
  });

  it("has no dots for a device without GPUs", () => {
    renderWithRouter(<DeviceCard device={device({ summary: { ...device().summary, gpu_count: 0, gpus: [] } })} />);
    expect(screen.queryByRole("group", { name: /GPU status/ })).toBeNull();
  });

  it("describes each state", () => {
    expect(gpuTooltip(status(2, "warning", 99))).toBe("GPU 2: at warning temperature — utilization 99%, 55 °C, 160 W");
    renderWithRouter(<GpuDot gpu={status(4, "unknown", 0)} detail={false} />);
    expect(screen.getByText("no data")).toHaveClass("sr-only");
  });

  it("puts a dot in each GPU table row and colours temperatures by the Settings limits", async () => {
    renderDevice(gpuDevice([]), activity([false, false]));
    const rows = (await screen.findAllByRole("row")).filter((r) => r.querySelector(".gpu-dot"));
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("idle")).toHaveClass("sr-only");
    expect(within(rows[1]).getByText("working")).toHaveClass("sr-only");
    expect(rows[1].querySelector(".gpu-dot")).toHaveAttribute("title", "GPU 3 · render worker 1: working — utilization 98%, 72 °C, 160 W");
    // 72 °C is above the 70 °C warning limit saved in Settings, below the built-in 80 °C default.
    expect(within(rows[1]).getByText("72 °C")).toHaveClass("t-warning");
  });
});

describe("Busy GPU warning", () => {
  it.each([
    ["Apply security updates", "Updates can restart the services they run on."],
    ["Reboot", "Their work stops when the machine goes down."],
    ["Shut down", "Their work stops when the machine goes down."],
  ])("names the busy GPUs before the password step in %s", async (button, effect) => {
    const calls = renderDevice(gpuDevice(["apply_security_updates", "reboot", "shutdown"]), activity([false, true]));
    await userEvent.click(await screen.findByRole("button", { name: button }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("A GPU is busy.");
    expect(alert).toHaveTextContent(effect);
    expect(alert).toHaveTextContent("GPU 3 · render worker 1 is busy (99% peak in the last minute)");
    expect(alert).not.toHaveTextContent("GPU 0");
    // A warning, not a block: the password and code fields and the confirm button stay available.
    expect(screen.getByLabelText("Password")).toBeEnabled();
    expect(alert.compareDocumentPosition(screen.getByLabelText("Password")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(calls.some((c) => c.url.includes("/gpu-activity"))).toBe(true);
  });

  it("counts several busy GPUs and stays silent when all are idle", async () => {
    renderDevice(gpuDevice(["reboot"]), activity([true, true]));
    await userEvent.click(await screen.findByRole("button", { name: "Reboot" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("2 GPUs are busy.");
  });

  it("shows nothing when no GPU worked in the last minute", async () => {
    const calls = renderDevice(gpuDevice(["reboot"]), activity([false, false]));
    await userEvent.click(await screen.findByRole("button", { name: "Reboot" }));
    await vi.waitFor(() => expect(calls.some((c) => c.url.includes("/gpu-activity"))).toBe(true));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("does not ask for GPU activity before a power limit change", async () => {
    const calls = renderDevice(gpuDevice(["reduce_all_gpus"]), activity([true, true]));
    await userEvent.click(await screen.findByRole("button", { name: "Reduce all GPUs" }));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(calls.some((c) => c.url.includes("/gpu-activity"))).toBe(false);
  });
});
