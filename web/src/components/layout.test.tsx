/// <reference types="node" />
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { LineChart, tickLabel, tickStep, timeTicks } from "./LineChart";
import { Layout } from "./Layout";
import { Energy } from "../pages/Energy";
import { AuthProvider } from "../auth";
import { mockFetch, renderWithRouter } from "../test-utils";

// Read from disk: the test config turns CSS imports off (`css: false`), raw ones included.
const css = readFileSync(resolve(process.cwd(), "src/theme.css"), "utf8");

afterEach(() => {
  vi.unstubAllGlobals();
  document.head.querySelectorAll("style[data-test]").forEach((s) => s.remove());
});

const NOW = Math.floor(new Date("2026-12-18T12:07:00Z").getTime() / 1000);

function axisLabels(container: HTMLElement): string[] {
  return [...container.querySelectorAll(".x-axis text")].map((t) => t.textContent ?? "");
}

describe("Chart time axis", () => {
  it("spans the whole 24 h window even when data covers only the last half hour", () => {
    const points: [number, number][] = Array.from({ length: 7 }, (_, i) => [NOW - 1800 + i * 300, 40 + i]);
    const { container } = render(
      <LineChart title="CPU, last 24h" step={300} format={String} domain={[NOW - 86400, NOW]}
        series={[{ key: "cpu", label: "CPU", slot: 1, points }]} />,
    );
    const labels = axisLabels(container);
    expect(labels.length).toBeGreaterThanOrEqual(4);
    expect(new Set(labels).size).toBe(labels.length); // never the same time on every tick
    for (const l of labels) expect(l).toMatch(/^\d{2}:00$/);
    // The data sits at the right edge of the plot, not stretched over it.
    const d = container.querySelector("path.series-line")!.getAttribute("d")!;
    const firstX = Number(d.slice(1).split(",")[0]);
    expect(firstX).toBeGreaterThan(0.9 * 600);
  });

  it("uses 10-15 minute ticks for 1 h, 3-6 h for 24 h and dates for 7 d and 30 d", () => {
    expect(tickStep(3600, 600)).toBe(600);
    expect(tickStep(3600, 300)).toBe(900);
    expect(tickStep(86400, 600)).toBe(3 * 3600);
    expect(tickStep(86400, 300)).toBe(6 * 3600);
    expect(tickStep(7 * 86400, 600)).toBe(86400);
    expect(tickStep(30 * 86400, 600)).toBe(5 * 86400);
    expect(tickLabel(NOW, 86400)).toMatch(/^[A-Z][a-z]{2} \d{1,2}$/);
  });

  it("aligns ticks to the local clock and keeps them inside the window", () => {
    const hourly = timeTicks(NOW - 86400, NOW, 3 * 3600);
    expect(hourly.length).toBe(8);
    for (const t of hourly) {
      const d = new Date(t * 1000);
      expect(d.getMinutes()).toBe(0);
      expect(d.getHours() % 3).toBe(0);
      expect(t).toBeGreaterThanOrEqual(NOW - 86400);
      expect(t).toBeLessThanOrEqual(NOW);
    }
    const daily = timeTicks(NOW - 7 * 86400, NOW, 86400);
    expect(daily.length).toBe(7);
    for (const t of daily) expect(new Date(t * 1000).getHours()).toBe(0);
    const tens = timeTicks(NOW - 3600, NOW, 600);
    expect(tens.map((t) => new Date(t * 1000).getMinutes() % 10)).toEqual(tens.map(() => 0));
  });

  it("labels the 7 d axis with dates", () => {
    const points: [number, number][] = [[NOW - 3600, 1], [NOW, 2]];
    const { container } = render(
      <LineChart title="Power, last 7d" step={1800} format={String} domain={[NOW - 7 * 86400, NOW]}
        series={[{ key: "p", label: "Power", slot: 1, points }]} />,
    );
    const labels = axisLabels(container);
    expect(labels.length).toBe(7);
    for (const l of labels) expect(l).toMatch(/^[A-Z][a-z]{2} \d{1,2}$/);
  });
});

describe("Energy 30-day chart", () => {
  it("draws no bar for a day without data", async () => {
    mockFetch({
      "GET /v1/energy/summary": { body: { data: {
        currency: "USD", rate_per_kwh: 0.252, timezone: "UTC",
        totals: { current_w: 0, today_kwh: 0, today_cost: 0, month_kwh: 0, month_cost: 0, projection_kwh: null, projection_cost: null, hours_left_in_month: 1 },
        devices: [],
        days: [{ day: "2026-12-16", kwh: 0, cost: 0 }, { day: "2026-12-17", kwh: 12, cost: 3.02 }, { day: "2026-12-18", kwh: 0.01, cost: 0 }],
      } } },
    });
    const { container } = renderWithRouter(<Energy />);
    await screen.findByText("Last 30 days");
    const cols = container.querySelectorAll(".day-col");
    expect(cols).toHaveLength(3);
    expect(cols[0].querySelector(".day-bar")).toBeNull();
    expect(cols[0]).toHaveAttribute("title", "2026-12-16: no data");
    expect(cols[1].querySelector(".day-bar")).toHaveStyle({ height: "100%" });
    expect(cols[2].querySelector(".day-bar")).not.toBeNull();
  });
});

describe("Top navigation", () => {
  function renderLayout() {
    mockFetch({
      "GET /v1/auth/me": { body: { data: { user: { id: "usr_1", username: "admin", role: "admin" }, recovery_codes_left: 10 } } },
      "GET /v1/alerts/summary": { body: { data: { firing: 2, unacknowledged: 2, by_severity: {} } } },
    });
    return renderWithRouter(
      <AuthProvider><Routes><Route path="/" element={<Layout />}><Route index element={<p>home</p>} /></Route></Routes></AuthProvider>,
    );
  }

  it("offers every link in the one-line menu and in the compact menu", async () => {
    renderLayout();
    await screen.findByText("home");
    const full = document.querySelector("nav.topnav") as HTMLElement;
    const compact = screen.getByRole("navigation", { name: "Main (compact)" });
    for (const nav of [full, compact]) {
      for (const link of ["Overview", "Energy", "Add device", "Audit log", "Settings"]) {
        expect(nav).toHaveTextContent(link);
      }
    }
  });

  it("keeps nav items on one line and aligns cards in grids (stylesheet rules)", () => {
    expect(css.length).toBeGreaterThan(1000);
    const style = document.createElement("style");
    style.dataset.test = "theme";
    style.textContent = css;
    document.head.appendChild(style);
    const { container } = render(
      <div>
        <nav className="topnav"><a href="/audit">Audit log</a></nav>
        <div className="grid charts"><div className="card chart-card">a</div><div className="card chart-card">b</div><div className="card">c</div></div>
        <div className="grid two"><section className="card section">x</section><section className="card section">y</section></div>
      </div>,
    );
    expect(getComputedStyle(container.querySelector(".topnav a")!).whiteSpace).toBe("nowrap");
    for (const card of container.querySelectorAll(".grid > *")) {
      expect(getComputedStyle(card).marginTop).toBe("0px");
    }
    // Every grid stretches its cards to the row height; none opts out.
    expect(getComputedStyle(container.querySelector(".grid.two")!).alignItems).toBe("stretch");
    expect(css).not.toMatch(/\.grid[^{]*\{[^}]*align-items:\s*start/);
  });

  it("grows the card body so action footers line up across a row", () => {
    const style = document.createElement("style");
    style.dataset.test = "theme";
    style.textContent = css;
    document.head.appendChild(style);
    const { container } = render(
      <div className="grid settings">
        <section className="card section with-actions"><h2>A</h2><div className="card-body">x</div>
          <div className="card-actions"><div className="row"><button>Save</button></div></div></section>
        <a className="card device-card" href="/d"><div className="stats" /><div className="row chips" /></a>
      </div>,
    );
    const card = container.querySelector(".with-actions")!;
    expect(getComputedStyle(card).display).toBe("flex");
    expect(getComputedStyle(card).flexDirection).toBe("column");
    expect(getComputedStyle(card.querySelector(".card-body")!).flexGrow).toBe("1");
    expect(getComputedStyle(container.querySelector(".device-card")!).flexDirection).toBe("column");
    expect(getComputedStyle(container.querySelector(".device-card .chips")!).marginTop).toBe("auto");
  });

  it("uses 1 settings column on phones, 2 on medium and 3 on wide screens", () => {
    expect(css).toMatch(/\.grid\.settings \{ grid-template-columns: 1fr; \}/);
    expect(css).toMatch(/@media \(min-width: 768px\) \{ \.grid\.settings \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \} \}/);
    expect(css).toMatch(/@media \(min-width: 1200px\) \{ \.grid\.settings \{ grid-template-columns: repeat\(3, minmax\(0, 1fr\)\); \} \}/);
  });
});
