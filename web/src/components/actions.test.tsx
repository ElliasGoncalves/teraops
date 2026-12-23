import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { CommandResults, messageDetail, wouldRun } from "./CommandResults";
import { DeviceDetail, gpuLabel } from "../pages/DeviceDetail";
import { device, mockFetch, renderWithRouter } from "../test-utils";
import type { Command, Gpu } from "../types";

afterEach(() => vi.unstubAllGlobals());

function cmd(status: string, message = "", extra: Partial<Command> = {}): Command {
  return { id: "cmd_1", device_id: "dev_1", action: "set_power_limit", params: {}, status, dry_run: status === "dry_run",
    created_at: "2026-12-18T10:00:00Z", finished_at: null, result: { message }, ...extra };
}

function renderResults(goingDown = false, timeoutMs = 2000) {
  return render(
    <MemoryRouter>
      <CommandResults outcome={{ commands: [{ id: "cmd_1" }], goingDown }} pollMs={10} timeoutMs={timeoutMs} />
    </MemoryRouter>,
  );
}

describe("CommandResults", () => {
  it("polls until the dry-run result and shows the exact command", async () => {
    let calls = 0;
    mockFetch({ "GET /v1/commands/cmd_1": () => ({ body: { data: ++calls < 3 ? cmd("sent") : cmd("dry_run", "would run: nvidia-smi -i GPU-a -pl 100") } }) });
    renderResults();
    expect(await screen.findByText("would run: nvidia-smi -i GPU-a -pl 100")).toBeInTheDocument();
    expect(calls).toBe(3);
  });

  it("shows success and failure messages", async () => {
    mockFetch({ "GET /v1/commands/cmd_1": { body: { data: cmd("failed", "nvidia-smi: insufficient permissions") } } });
    renderResults();
    expect(await screen.findByText("failed: nvidia-smi: insufficient permissions")).toBeInTheDocument();
  });

  it("shows the failed step's last output lines below the error", async () => {
    const message = "refresh package lists failed: exit status 100\nReading package lists...\nE: seteuid 42 failed - seteuid (1: Operation not permitted)";
    mockFetch({ "GET /v1/commands/cmd_1": { body: { data: cmd("failed", message) } } });
    renderResults();
    expect(await screen.findByText("failed: refresh package lists failed: exit status 100")).toBeInTheDocument();
    const pre = document.querySelector("pre.cmd")!;
    expect(pre).toHaveTextContent("E: seteuid 42 failed - seteuid (1: Operation not permitted)");
    expect(pre.textContent!.split("\n")).toHaveLength(2);
  });

  it("shows the pre-flight checks under the dry-run commands, not as a command", async () => {
    const message = "would run: apt-get update ; apt-get install --only-upgrade -y openssl\nchecks passed: kernel and NVIDIA packages held (3)";
    mockFetch({ "GET /v1/commands/cmd_1": { body: { data: cmd("dry_run", message) } } });
    renderResults();
    const pre = await screen.findByText(/would run: apt-get update/);
    expect(pre.textContent!.split("\n")).toEqual([
      "would run: apt-get update", "would run: apt-get install --only-upgrade -y openssl",
      "checks passed: kernel and NVIDIA packages held (3)",
    ]);
    expect(messageDetail("one line")).toEqual({ head: "one line", rest: [] });
  });

  it("gives up after the timeout and points to the audit log", async () => {
    mockFetch({ "GET /v1/commands/cmd_1": { body: { data: cmd("sent") } } });
    renderResults(false, 60);
    expect(await screen.findByText("no result yet — see Audit log")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Audit log" })).toHaveAttribute("href", "/audit");
  });

  it("accepts 'sent' as final for shutdown and reboot", async () => {
    mockFetch({ "GET /v1/commands/cmd_1": { body: { data: cmd("sent") } } });
    renderResults(true);
    expect(await screen.findByText("sent, machine going down")).toBeInTheDocument();
  });

  it("reads the command lines from the step list or the message", () => {
    expect(wouldRun(cmd("dry_run", "", { result: { details: { steps: ["would run: a", "would run: b"] } } }))).toEqual(["a", "b"]);
    expect(wouldRun(cmd("dry_run", "Simulated device: dry-run. would run: x -pl 1; y -pl 2"))).toEqual(["x -pl 1", "y -pl 2"]);
  });
});

const GPU: Gpu = { uuid: "GPU-b", index: 3, name: "NVIDIA GeForce RTX 3070", temperature_c: 70, power_w: 109, power_limit_w: 110,
  power_limit_min_w: 100, power_limit_max_w: 240, power_default_w: 220, utilization_percent: 98,
  memory_used_bytes: 7e9, memory_total_bytes: 8e9, fan_percent: 50 };

function gpuDevice(labels: Record<string, string>) {
  return device({
    metrics: { gpus: [{ ...GPU, uuid: "GPU-a", index: 0, name: "NVIDIA GeForce GTX 1660 SUPER" }, GPU], power_w: 300 },
    capabilities: { actions: ["set_power_limit", "reduce_all_gpus", "reboot"], services: [], dry_run: true },
    updates: { counts: {}, total: 0, checked_at: null, items: [] },
    gpu_labels: labels,
  });
}

function renderDevice(d: ReturnType<typeof device>, extra: Parameters<typeof mockFetch>[0] = {}) {
  const calls = mockFetch({
    "GET /v1/devices/dev_00000000000000000001": { body: { data: d } },
    "GET /v1/devices/dev_00000000000000000001/commands": { body: { data: [] } },
    "GET /v1/devices/dev_00000000000000000001/history": { body: { data: { metric: "cpu", range: "24h", step: 300, unit: "percent", series: [] } } },
    ...extra,
  });
  renderWithRouter(<Routes><Route path="/devices/:id" element={<DeviceDetail />} /></Routes>, "/devices/dev_00000000000000000001");
  return calls;
}

describe("GPU service labels", () => {
  it("shows the service column with a dash when no label is set", async () => {
    renderDevice(gpuDevice({ "GPU-b": "Tributune worker 1" }));
    expect(await screen.findByRole("columnheader", { name: "Service" })).toBeInTheDocument();
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("—");
    expect(rows[1]).toHaveTextContent("Tributune worker 1");
  });

  it("names GPUs in chart legends by index and label", () => {
    expect(gpuLabel({ gpu_index: "3", gpu_uuid: "GPU-b" }, "gpu_power", { "GPU-b": "Tributune worker 1" })).toBe("GPU 3 · Tributune worker 1");
    expect(gpuLabel({ gpu_index: "0", gpu_uuid: "GPU-a" }, "gpu_power", { "GPU-b": "x" })).toBe("GPU 0");
  });

  it("edits labels keyed by GPU UUID", async () => {
    document.cookie = "teraops_csrf=abc";
    const calls = renderDevice(gpuDevice({ "GPU-b": "LLM" }), {
      "PATCH /v1/devices/dev_00000000000000000001": { body: { data: gpuDevice({}) } },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const first = screen.getByLabelText("GPU 0 · GTX 1660 SUPER");
    await userEvent.type(first, "Teralink STT");
    await userEvent.clear(screen.getByLabelText("GPU 3 · RTX 3070"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    const body = JSON.parse(String(calls.find((c) => c.method === "PATCH")!.init.body));
    expect(body.gpu_labels).toEqual({ "GPU-a": "Teralink STT", "GPU-b": null });
  });
});

describe("Power limit dialog", () => {
  it("says the limit lasts until reboot and shows the dry-run command", async () => {
    document.cookie = "teraops_csrf=abc";
    renderDevice(gpuDevice({ "GPU-b": "LLM" }), {
      "POST /v1/auth/step-up": { body: { data: { step_up_token: "stp", expires_at: "2026-12-18T10:05:00Z" } } },
      "POST /v1/devices/dev_00000000000000000001/actions": { status: 202, body: { data: cmd("pending") } },
      "GET /v1/commands/cmd_1": { body: { data: cmd("dry_run", "would run: nvidia-smi -i GPU-b -pl 150") } },
    });
    await userEvent.click((await screen.findAllByRole("button", { name: "Set limit" }))[1]);
    expect(screen.getByRole("heading", { name: "Power limit for GPU 3 · LLM" })).toBeInTheDocument();
    expect(screen.getByText(/Lasts until reboot/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Password"), "pw");
    await userEvent.type(screen.getByLabelText("Two-factor code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Apply limit" }));
    expect(await screen.findByText("would run: nvidia-smi -i GPU-b -pl 150", {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
  });
});
