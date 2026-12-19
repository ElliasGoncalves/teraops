import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Settings } from "./Settings";
import { Setup, browserTimeZone } from "./Setup";
import { Energy } from "./Energy";
import { AuthProvider } from "../auth";
import { mockFetch, renderWithRouter } from "../test-utils";

afterEach(() => vi.unstubAllGlobals());

const SETTINGS = {
  tariff: { currency: "USD", effective_per_kwh: 0.252, supply_per_kwh: null, delivery_per_kwh: null },
  thresholds: { gpu_temp_warning: 80, gpu_temp_critical: 85, cpu_temp_warning: 90, disk_used_percent: 85, memory_used_percent: 90 },
  general: { timezone: "UTC" },
  hiveos: { mode: "disabled", configured: false, last_poll_at: null, last_error: null, rigs: 0 },
  push: { enabled: false, subscriptions: 0 },
  simulator: { enabled: false, devices: 0 },
};

const EDGE = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36 Edg/157.0.0.0";

function settingsHandlers(extra: Parameters<typeof mockFetch>[0] = {}) {
  return {
    "GET /v1/settings": { body: { data: SETTINGS } },
    "GET /v1/auth/security": { body: { data: { recovery_codes_left: 10, recovery_codes_total: 10, active_sessions: 1 } } },
    "GET /v1/auth/sessions": { body: { data: [{ id: "ses_1", ip: "127.0.0.1", user_agent: EDGE, device_label: "Edge on Windows",
      created_at: "2026-12-18T05:00:00Z", last_seen_at: "2026-12-18T05:30:00Z", current: true }] } },
    ...extra,
  };
}

describe("Settings", () => {
  it("saves the tariff with empty optional prices as null", async () => {
    document.cookie = "teraops_csrf=abc";
    const calls = mockFetch(settingsHandlers({
      "PATCH /v1/settings/tariff": { body: { data: SETTINGS.tariff } },
      "PATCH /v1/settings/general": { body: { data: SETTINGS.general } },
    }));
    renderWithRouter(<Settings />);
    await userEvent.click(await screen.findByRole("button", { name: "Save tariff" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const patch = calls.find((c) => c.url === "/v1/settings/tariff")!;
    expect(JSON.parse(String(patch.init.body))).toEqual({
      currency: "USD", effective_per_kwh: 0.252, supply_per_kwh: null, delivery_per_kwh: null,
    });
  });

  it("shows a validation message next to the field it belongs to", async () => {
    document.cookie = "teraops_csrf=abc";
    mockFetch(settingsHandlers({
      "PATCH /v1/settings/tariff": { body: { data: SETTINGS.tariff } },
      "PATCH /v1/settings/general": { status: 422, body: { error: { code: "VALIDATION_ERROR", message: "timezone: Unknown time zone",
        details: [{ field: "timezone", issue: "value_error", message: "Unknown time zone: use an IANA name such as America/New_York" }] } } },
    }));
    renderWithRouter(<Settings />);
    const tz = await screen.findByLabelText(/Timezone for daily and monthly totals/);
    await userEvent.clear(tz);
    await userEvent.type(tz, "Sao Paulo");
    await userEvent.click(screen.getByRole("button", { name: "Save tariff" }));
    const message = await screen.findByText("Unknown time zone: use an IANA name such as America/New_York");
    expect(message.closest("label")).toBe(tz.closest("label"));
    expect(tz).toHaveAttribute("aria-invalid", "true");
    expect(screen.queryByText("Invalid request")).toBeNull();
  });

  it("shows how many recovery codes are left and readable session names", async () => {
    mockFetch(settingsHandlers());
    renderWithRouter(<Settings />);
    expect(await screen.findByText("10 of 10")).toBeInTheDocument();
    const label = await screen.findByText("Edge on Windows");
    expect(label).toHaveAttribute("title", EDGE);
  });

  it("puts each card's actions in a footer at the end of the card", async () => {
    mockFetch(settingsHandlers({
      "GET /v1/settings": { body: { data: { ...SETTINGS, simulator: { enabled: true, devices: 7 } } } },
    }));
    const { container } = renderWithRouter(<Settings />);
    await screen.findByText("10 of 10");
    const grid = container.querySelector(".grid.settings")!;
    expect(grid).not.toBeNull();
    const cards = [...grid.children];
    expect(cards.map((c) => c.querySelector("h2")?.textContent)).toEqual([
      "Electricity tariff", "Alert thresholds", "Push notifications", "HiveOS", "Account security", "Simulated devices",
    ]);
    for (const card of cards) {
      expect(card).toHaveClass("card", "with-actions");
      expect(card.querySelector(":scope > .card-body")).not.toBeNull();
    }
    const footerButtons: Record<string, string[]> = {
      "Electricity tariff": ["Save tariff"],
      "Alert thresholds": ["Save thresholds"],
      "Push notifications": ["Turn on for this device", "Send test"],
      "Account security": ["Generate new recovery codes"],
      "Simulated devices": ["Remove all simulated devices"],
    };
    for (const [title, buttons] of Object.entries(footerButtons)) {
      const card = screen.getByRole("region", { name: title });
      const footer = card.lastElementChild!;
      expect(footer).toHaveClass("card-actions");
      expect([...footer.querySelectorAll("button")].map((b) => b.textContent)).toEqual(buttons);
    }
    expect(screen.getByRole("region", { name: "HiveOS" }).querySelector(".card-actions")).toBeNull();
  });
});

describe("Setup", () => {
  it("pre-fills the timezone from the browser and sends it with the account", async () => {
    document.cookie = "teraops_csrf=abc";
    const calls = mockFetch({
      "GET /v1/auth/me": { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "no" } } },
      "GET /v1/setup/status": { body: { data: { setup_required: true, allowed_here: true } } },
      "POST /v1/setup/start": { body: { data: { enrolment_token: "enrol-token-123", totp_secret: "ABC", otpauth_uri: "otpauth://totp/x?secret=ABC" } } },
      "POST /v1/setup/complete": { body: { data: { user: { id: "usr_1", username: "admin", role: "admin" }, recovery_codes: ["a"], timezone: "x" } } },
    });
    renderWithRouter(<AuthProvider><Setup /></AuthProvider>, "/setup");
    const tz = await screen.findByLabelText("Timezone for daily and monthly energy totals");
    expect(tz).toHaveValue(browserTimeZone());
    await userEvent.clear(tz);
    await userEvent.type(tz, "America/New_York");
    await userEvent.type(screen.getByLabelText("Password (at least 12 characters)"), "correct horse battery");
    await userEvent.type(screen.getByLabelText("Repeat password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await userEvent.type(await screen.findByLabelText("Code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Verify and create account" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/v1/setup/complete")).toBe(true));
    const complete = calls.find((c) => c.url === "/v1/setup/complete")!;
    expect(JSON.parse(String(complete.init.body))).toMatchObject({ timezone: "America/New_York" });
  });

  it("falls back to UTC when the browser has no time zone", () => {
    const spy = vi.spyOn(Intl, "DateTimeFormat").mockImplementation(
      () => ({ resolvedOptions: () => ({ timeZone: "" }) }) as unknown as Intl.DateTimeFormat,
    );
    expect(browserTimeZone()).toBe("UTC");
    spy.mockRestore();
  });
});

describe("Energy projection", () => {
  it("says 'not enough data' instead of a number", async () => {
    mockFetch({
      "GET /v1/energy/summary": { body: { data: {
        currency: "USD", rate_per_kwh: 0.252, timezone: "UTC",
        totals: { current_w: 2200, today_kwh: 0.5, today_cost: 0.13, month_kwh: 0.5, month_cost: 0.13,
          projection_kwh: null, projection_cost: null, hours_left_in_month: 300 },
        devices: [{ device_id: "dev_1", name: "gpu-server", online: true, simulated: false, power_source: "estimate",
          current_w: 2200, today_kwh: 0.5, month_kwh: 0.5, month_cost: 0.13, measured_hours: 0.25, projection_kwh: null, projection_cost: null }],
        days: [],
      } } },
    });
    renderWithRouter(<Energy />);
    expect(await screen.findByText("not enough data (needs 1 h)")).toBeInTheDocument();
    expect(screen.getByText("not enough data")).toHaveAttribute("title", "0.25 h measured this month");
  });
});
