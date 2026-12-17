import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ReactElement } from "react";
import { vi } from "vitest";
import type { Device } from "./types";

export function renderWithRouter(ui: ReactElement, path = "/") {
  return render(<MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>);
}

type Reply = { status?: number; body: unknown; headers?: Record<string, string> };
type Handler = (url: string, init: RequestInit) => Reply;

/** Replace fetch with a router of handlers keyed by "METHOD path". Records every call. */
export function mockFetch(handlers: Record<string, Handler | Reply>) {
  const calls: { method: string; url: string; init: RequestInit }[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    const method = init.method ?? "GET";
    calls.push({ method, url, init });
    const path = url.split("?")[0];
    const handler = handlers[`${method} ${path}`];
    if (!handler) {
      return new Response(JSON.stringify({ error: { code: "RESOURCE_NOT_FOUND", message: "not mocked" } }), { status: 404 });
    }
    const res: Reply = typeof handler === "function" ? handler(url, init) : handler;
    return new Response(JSON.stringify(res.body), {
      status: res.status ?? 200,
      headers: { "Content-Type": "application/json", ...(res.headers ?? {}) },
    });
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

export function device(overrides: Partial<Device> = {}): Device {
  return {
    id: "dev_00000000000000000001",
    name: "gpu-server",
    device_type: "server",
    os: "linux",
    hostname: "host",
    tags: [],
    simulated: false,
    source: "agent",
    online: true,
    last_seen_at: new Date().toISOString(),
    agent_version: "0.1.0",
    dry_run: true,
    baseline_watts: 60,
    power_source: "estimate",
    summary: {
      cpu_usage_percent: 23,
      cpu_temperature_c: 51,
      memory_used_percent: 40,
      disk_max_used_percent: 50,
      gpu_count: 5,
      gpu_max_temperature_c: 71,
      power_w: 612,
      hashrate_hs: null,
      uptime_seconds: 3600,
    },
    updates: { counts: { security: 2, other: 1 }, total: 3, checked_at: null },
    active_alerts: 0,
    created_at: new Date().toISOString(),
    ...overrides,
  };
}
