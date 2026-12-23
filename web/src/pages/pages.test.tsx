import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { AuthProvider } from "../auth";
import { Login } from "./Login";
import { Overview } from "./Overview";
import { AddDevice } from "./AddDevice";
import { DeviceDetail } from "./DeviceDetail";
import { Energy } from "./Energy";
import { AuditDetails } from "./Audit";
import { api, ApiError } from "../api";
import { device, mockFetch, renderWithRouter } from "../test-utils";

afterEach(() => vi.unstubAllGlobals());

describe("Login", () => {
  it("asks for the two-factor code after the password", async () => {
    let attempts = 0;
    const user = { id: "usr_1", username: "admin", role: "admin" };
    const calls = mockFetch({
      "GET /v1/auth/me": () => attempts >= 2
        ? { body: { data: { user, recovery_codes_left: 10 } } }
        : { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "no" } } },
      "POST /v1/auth/login": () => {
        attempts++;
        return attempts === 1
          ? { status: 401, body: { error: { code: "TOTP_REQUIRED", message: "code" } } }
          : { body: { data: { user: { id: "usr_1", username: "admin", role: "admin" } } } };
      },
    });
    renderWithRouter(<AuthProvider><Routes><Route path="/login" element={<Login />} /><Route path="/" element={<p>home</p>} /></Routes></AuthProvider>, "/login");
    await userEvent.type(await screen.findByLabelText("Username"), "admin");
    await userEvent.type(screen.getByLabelText("Password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await userEvent.type(await screen.findByLabelText("Two-factor code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    await waitFor(() => expect(screen.getByText("home")).toBeInTheDocument());
    const last = calls.filter((c) => c.url === "/v1/auth/login").pop()!;
    expect(JSON.parse(String(last.init.body))).toEqual({ username: "admin", password: "correct horse battery", totp_code: "123456" });
  });

  it("explains rate limiting", async () => {
    mockFetch({
      "GET /v1/auth/me": { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "no" } } },
      "POST /v1/auth/login": { status: 429, body: { error: { code: "RATE_LIMITED", message: "slow" } }, headers: { "Retry-After": "42" } } as never,
    });
    renderWithRouter(<AuthProvider><Login /></AuthProvider>, "/login");
    await userEvent.type(await screen.findByLabelText("Username"), "admin");
    await userEvent.type(screen.getByLabelText("Password"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 42 seconds");
  });
});

describe("Overview", () => {
  it("renders the device grid and fleet tiles", async () => {
    mockFetch({
      "GET /v1/devices": { body: { data: [device(), device({ id: "dev_2", name: "notebook-1", online: false, summary: { ...device().summary, gpu_count: 0, power_w: 20 } })] } },
    });
    renderWithRouter(<Overview />);
    expect(await screen.findByText("gpu-server")).toBeInTheDocument();
    expect(screen.getByText("notebook-1")).toBeInTheDocument();
    expect(screen.getByText("1/2")).toBeInTheDocument();
    // Offline devices are excluded from the fleet power tile.
    expect(screen.getByText("Power now").nextElementSibling).toHaveTextContent("612 W");
  });

  it("reduces every GPU in the fleet after step-up", async () => {
    document.cookie = "teraops_csrf=abc";
    const calls = mockFetch({
      "GET /v1/devices": { body: { data: [device()] } },
      "POST /v1/auth/step-up": { body: { data: { step_up_token: "stp-token", expires_at: "2026-12-17T10:05:00Z" } } },
      "POST /v1/actions/reduce-all-gpus": { status: 202, body: { data: { batch_id: "bat_1", commands: [{ id: "cmd_1", device_id: "dev_00000000000000000001", status: "sent" }] } } },
      "GET /v1/commands/cmd_1": { body: { data: { id: "cmd_1", device_id: "dev_00000000000000000001", action: "reduce_all_gpus", params: {}, status: "dry_run", dry_run: true,
        created_at: "2026-12-18T10:00:00Z", finished_at: "2026-12-18T10:00:01Z", result: { message: "would run: nvidia-smi -i GPU-a -pl 176" } } } },
    });
    renderWithRouter(<Overview />);
    await userEvent.click(await screen.findByRole("button", { name: "Reduce all GPUs" }));
    expect(screen.getByText(/Lasts until reboot/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Password"), "correct horse battery staple");
    await userEvent.type(screen.getByLabelText("Two-factor code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Reduce power" }));
    expect(await screen.findByText(/Sent to 1 device/)).toBeInTheDocument();
    expect(await screen.findByText("would run: nvidia-smi -i GPU-a -pl 176")).toBeInTheDocument();
    const step = calls.find((c) => c.url === "/v1/auth/step-up")!;
    expect(JSON.parse(String(step.init.body))).toMatchObject({ action: "reduce_all_gpus", target: "fleet" });
    const reduce = calls.find((c) => c.url === "/v1/actions/reduce-all-gpus")!;
    expect(JSON.parse(String(reduce.init.body))).toEqual({ percent: 80 });
    expect((reduce.init.headers as Record<string, string>)["X-Step-Up-Token"]).toBe("stp-token");
  });
});

describe("AddDevice", () => {
  it("creates a pairing code and shows the install command per OS", async () => {
    mockFetch({
      "POST /v1/devices/pairing-codes": {
        body: { data: { id: "pair_1", code: "ABCD-EFGH", name: "gpu-server", expires_at: new Date(Date.now() + 900000).toISOString(),
          server_url: "http://<SERVER_HOST>:7951",
          install: { linux: "sudo teraops-agent pair --code ABCD-EFGH", windows: ".\\teraops-agent.exe pair --code ABCD-EFGH" } } },
      },
      "GET /v1/devices/pairing-codes/pair_1": { body: { data: { device_id: null } } },
    });
    renderWithRouter(<AddDevice />);
    await userEvent.type(screen.getByLabelText("Name"), "gpu-server");
    await userEvent.click(screen.getByRole("button", { name: "Create pairing code" }));
    expect(await screen.findByLabelText("Pairing code")).toHaveTextContent("ABCD-EFGH");
    expect(screen.getByText(/sudo teraops-agent pair/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Windows" }));
    expect(screen.getByText(/teraops-agent.exe pair/)).toBeInTheDocument();
  });
});

describe("DeviceDetail", () => {
  it("shows the GPU table and only the actions the device allows, with the shutdown warning", async () => {
    const d = device({
      metrics: {
        cpu: { usage_percent: 20, temperature_c: 50, package_power_w: 35, cores: 16 },
        memory: { total_bytes: 64e9, used_bytes: 20e9, used_percent: 31 },
        disks: [], network: { rx_bytes_per_s: 1, tx_bytes_per_s: 2 },
        gpus: [{ uuid: "GPU-a", index: 0, name: "NVIDIA GeForce RTX 3070", temperature_c: 70, power_w: 109, power_limit_w: 110,
          power_limit_min_w: 100, power_limit_max_w: 240, power_default_w: 220, utilization_percent: 98,
          memory_used_bytes: 7e9, memory_total_bytes: 8e9, fan_percent: 50 }],
        services: [], power_w: 300,
      },
      capabilities: { actions: ["set_power_limit", "shutdown"], services: [], dry_run: true },
      updates: { counts: {}, total: 0, checked_at: null, items: [] },
    });
    mockFetch({
      "GET /v1/devices/dev_00000000000000000001": { body: { data: d } },
      "GET /v1/devices/dev_00000000000000000001/commands": { body: { data: [] } },
      "GET /v1/devices/dev_00000000000000000001/history": { body: { data: { metric: "cpu", range: "24h", step: 300, unit: "percent", series: [] } } },
    });
    renderWithRouter(<Routes><Route path="/devices/:id" element={<DeviceDetail />} /></Routes>, "/devices/dev_00000000000000000001");
    expect(await screen.findByText("RTX 3070")).toBeInTheDocument();
    expect(screen.getByText("Dry-run")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Set limit" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reboot" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Shut down" }));
    expect(screen.getByRole("note")).toHaveTextContent(
      "This will shut down gpu-server. It cannot be powered on again remotely until Wake-on-LAN or a smart plug is set up.",
    );
  });
});

describe("Energy", () => {
  it("shows today, month and projection", async () => {
    mockFetch({
      "GET /v1/energy/summary": { body: { data: {
        currency: "USD", rate_per_kwh: 0.252, timezone: "UTC",
        totals: { current_w: 1200, today_kwh: 10, today_cost: 2.52, month_kwh: 300, month_cost: 75.6, projection_kwh: 900, projection_cost: 226.8 },
        devices: [{ device_id: "dev_1", name: "gpu-server", online: true, simulated: false, power_source: "estimate", current_w: 600, today_kwh: 5, month_kwh: 150, month_cost: 37.8, projection_kwh: 450 }],
        days: [{ day: "2026-12-16", kwh: 20, cost: 5.04 }],
      } } },
    });
    renderWithRouter(<Energy />);
    expect(await screen.findByText("$226.80")).toBeInTheDocument();
    expect(screen.getByText("$2.52")).toBeInTheDocument();
    expect(screen.getByText("1.20 kW")).toBeInTheDocument();
  });
});

describe("api client", () => {
  it("turns the error envelope into ApiError and sends CSRF on writes", async () => {
    document.cookie = "teraops_csrf=abc";
    const calls = mockFetch({
      "PATCH /v1/devices/x": { status: 422, body: { error: { code: "VALIDATION_ERROR", message: "Invalid request", details: [{ field: "tags", issue: "invalid_tag" }] } } },
    });
    const err = (await api.patch("/v1/devices/x", { tags: ["!"] }).catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("VALIDATION_ERROR");
    expect(err.details?.[0].field).toBe("tags");
    expect((calls[0].init.headers as Record<string, string>)["X-CSRF-Token"]).toBe("abc");
  });
});

describe("Pending updates", () => {
  it("shows the package description, the version change and the source separately", async () => {
    const d = device({
      metrics: { gpus: [], power_w: 100 },
      capabilities: { actions: [], services: [], dry_run: true },
      updates: { counts: { security: 1, other: 1 }, total: 2, checked_at: "2026-12-18T05:00:00Z", source: "apt", items: [
        { name: "openssl", category: "security", description: "Secure Sockets Layer toolkit - cryptographic utility",
          version: "3.0.13-0ubuntu3.5", current_version: "3.0.13-0ubuntu3.4", source: "noble-security", held: false, first_seen: "2026-12-17T05:00:00Z" },
        { name: "KB5070001", category: "other", description: "2026-12 Cumulative Update for Windows 11", version: "",
          source: "Security Updates", held: false },
      ] },
    });
    mockFetch({
      "GET /v1/devices/dev_00000000000000000001": { body: { data: d } },
      "GET /v1/devices/dev_00000000000000000001/commands": { body: { data: [] } },
      "GET /v1/devices/dev_00000000000000000001/history": { body: { data: { metric: "cpu", range: "24h", step: 300, unit: "percent", series: [] } } },
    });
    renderWithRouter(<Routes><Route path="/devices/:id" element={<DeviceDetail />} /></Routes>, "/devices/dev_00000000000000000001");
    expect(await screen.findByRole("columnheader", { name: "Source" })).toBeInTheDocument();
    const row = screen.getByText("openssl").closest("tr")!;
    expect(row).toHaveTextContent("Secure Sockets Layer toolkit - cryptographic utility");
    expect(row).toHaveTextContent("3.0.13-0ubuntu3.4 → 3.0.13-0ubuntu3.5");
    expect(row.querySelectorAll("td")[3]).toHaveTextContent("noble-security");
    expect(row.querySelectorAll("td")[2]).not.toHaveTextContent("noble-security");
    const win = screen.getByText("KB5070001").closest("tr")!;
    expect(win).toHaveTextContent("2026-12 Cumulative Update for Windows 11");
    expect(win.querySelectorAll("td")[3]).toHaveTextContent("Security Updates");
  });

  it("says held only for real holds and flags protected packages that are not held", async () => {
    const item = (name: string, held: boolean, prot: boolean) => ({ name, category: "security" as const, description: "", version: "2",
      current_version: "1", source: "noble-security", held, protected: prot });
    const d = device({
      metrics: { gpus: [], power_w: 100 },
      capabilities: { actions: [], services: [], dry_run: true },
      updates: { counts: { security: 3, other: 0 }, total: 3, checked_at: "2026-12-18T05:00:00Z", source: "apt", items: [
        item("nvidia-driver-550", true, true), item("linux-image-generic", false, true), item("openssl", false, false),
      ] },
    });
    mockFetch({
      "GET /v1/devices/dev_00000000000000000001": { body: { data: d } },
      "GET /v1/devices/dev_00000000000000000001/commands": { body: { data: [] } },
      "GET /v1/devices/dev_00000000000000000001/history": { body: { data: { metric: "cpu", range: "24h", step: 300, unit: "percent", series: [] } } },
    });
    renderWithRouter(<Routes><Route path="/devices/:id" element={<DeviceDetail />} /></Routes>, "/devices/dev_00000000000000000001");
    const nvidia = (await screen.findByText("nvidia-driver-550")).closest("tr")!;
    expect(nvidia).toHaveTextContent("held");
    expect(nvidia).not.toHaveTextContent("protected (not held)");
    const kernel = screen.getByText("linux-image-generic").closest("tr")!;
    expect(kernel).toHaveTextContent("protected (not held)");
    const openssl = screen.getByText("openssl").closest("tr")!;
    expect(openssl).not.toHaveTextContent("held");
  });
});

describe("Audit details", () => {
  it("shows a multi-line result message as lines and the rest as JSON", () => {
    render(<AuditDetails details={{ status: "failed", message: "install failed: exit status 100\nE: dpkg was interrupted" }} />);
    expect(document.querySelector("pre.cmd")!.textContent).toBe("install failed: exit status 100\nE: dpkg was interrupted");
    expect(screen.getByText('{"status":"failed"}')).toBeInTheDocument();
  });

  it("keeps single-line details as JSON", () => {
    const { container } = render(<AuditDetails details={{ status: "dry_run", message: "would run: x" }} />);
    expect(container).toHaveTextContent('{"status":"dry_run","message":"would run: x"}');
    expect(container.querySelector("pre")).toBeNull();
  });
});
