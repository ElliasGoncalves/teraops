import { describe, expect, it } from "vitest";
import { actionLabel, ago, bytes, celsius, duration, hashrate, kwh, money, percent, tempLevel, watts } from "./format";

describe("format", () => {
  it("handles missing values", () => {
    for (const f of [percent, celsius, watts, bytes, hashrate, kwh, duration]) expect(f(null)).toBe("–");
  });

  it("formats units", () => {
    expect(bytes(8 * 1024 ** 3)).toBe("8.0 GB");
    expect(bytes(512)).toBe("512 B");
    expect(watts(612)).toBe("612 W");
    expect(watts(1530)).toBe("1.53 kW");
    expect(percent(33.333, 1)).toBe("33.3%");
    expect(celsius(86.4)).toBe("86 °C");
    expect(hashrate(125_400_000)).toBe("125.40 MH/s");
    expect(money(12.5)).toBe("$12.50");
    expect(kwh(3.456)).toBe("3.46 kWh");
    expect(duration(90061)).toBe("1d 1h");
  });

  it("describes relative time", () => {
    const now = Date.parse("2026-01-01T12:00:00Z");
    expect(ago("2026-01-01T11:59:58Z", now)).toBe("just now");
    expect(ago("2026-01-01T11:55:00Z", now)).toBe("5m ago");
    expect(ago("2025-12-30T12:00:00Z", now)).toBe("2d ago");
    expect(ago(null)).toBe("never");
  });

  it("classifies temperatures with the alert thresholds", () => {
    expect(tempLevel(79)).toBe("ok");
    expect(tempLevel(81)).toBe("warning");
    expect(tempLevel(86)).toBe("critical");
  });

  it("labels actions from audit names", () => {
    expect(actionLabel("action_set_power_limit_result")).toBe("Set GPU power limit");
    expect(actionLabel("login")).toBe("login");
  });
});
