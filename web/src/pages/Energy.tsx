import { Link } from "react-router-dom";
import { api } from "../api";
import { usePoll } from "../hooks";
import { kwh, money, watts } from "../format";

export interface EnergySummary {
  currency: string;
  rate_per_kwh: number;
  timezone: string;
  totals: {
    current_w: number;
    today_kwh: number;
    today_cost: number;
    month_kwh: number;
    month_cost: number;
    /** null until at least an hour of data exists this month. */
    projection_kwh: number | null;
    projection_cost: number | null;
    hours_left_in_month: number;
  };
  devices: {
    device_id: string;
    name: string;
    online: boolean;
    simulated: boolean;
    power_source: string;
    current_w: number | null;
    today_kwh: number;
    month_kwh: number;
    month_cost: number;
    measured_hours: number;
    projection_kwh: number | null;
    projection_cost: number | null;
  }[];
  days: { day: string; kwh: number; cost: number }[];
}

function DailyBars({ days, currency }: { days: EnergySummary["days"]; currency: string }) {
  if (days.length === 0) return <div className="empty">No energy recorded yet.</div>;
  const max = Math.max(...days.map((d) => d.kwh), 0.001);
  return (
    <div>
      <div role="img" aria-label="Daily energy for the last 30 days" className="day-bars">
        {days.map((d) => (
          // The column is the hover target; a day without data has no bar at all (not a thin one).
          <div key={d.day} className="day-col" title={`${d.day}: ${d.kwh > 0 ? `${kwh(d.kwh)}, ${money(d.cost, currency)}` : "no data"}`}
            data-empty={d.kwh > 0 ? undefined : "true"}>
            {d.kwh > 0 && <div className="day-bar" style={{ height: `${Math.max(1, (d.kwh / max) * 100)}%` }} />}
          </div>
        ))}
      </div>
      <div className="row between small muted" style={{ marginTop: 4 }}>
        <span>{days[0].day}</span><span>{days[days.length - 1].day}</span>
      </div>
      <details className="small" style={{ marginTop: 8 }}>
        <summary>Table</summary>
        <div className="table-wrap" style={{ maxHeight: 240, overflowY: "auto" }}>
          <table>
            <thead><tr><th>Day</th><th className="num">Energy</th><th className="num">Cost</th></tr></thead>
            <tbody>{[...days].reverse().map((d) => (
              <tr key={d.day}><td>{d.day}</td><td className="num">{kwh(d.kwh)}</td><td className="num">{money(d.cost, currency)}</td></tr>
            ))}</tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

export function Energy() {
  const { data, error } = usePoll(() => api.get<EnergySummary>("/v1/energy/summary"), 30000);
  if (error && !data) return <div className="error-box" role="alert">{error.message}</div>;
  if (!data) return <div className="spinner">Loading…</div>;
  const t = data.totals;
  const c = data.currency;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Energy</h1>
          <p>Estimated from GPU power, CPU package power and a baseline per device · {money(data.rate_per_kwh, c)}/kWh ({data.timezone})</p>
        </div>
        <Link className="btn small" to="/settings">Tariff</Link>
      </div>
      <div className="grid tiles">
        <div className="tile"><div className="label">Now</div><div className="value">{watts(t.current_w)}</div></div>
        <div className="tile"><div className="label">Today</div><div className="value">{money(t.today_cost, c)}</div><div className="sub">{kwh(t.today_kwh)}</div></div>
        <div className="tile"><div className="label">This month</div><div className="value">{money(t.month_cost, c)}</div><div className="sub">{kwh(t.month_kwh)}</div></div>
        <div className="tile" title="Energy so far this month + average power over the measured time × hours left in the month">
          <div className="label">Month projection</div>
          {t.projection_cost === null || t.projection_kwh === null ? (
            <><div className="value muted">–</div><div className="sub">not enough data (needs 1 h)</div></>
          ) : (
            <><div className="value">{money(t.projection_cost, c)}</div><div className="sub">{kwh(t.projection_kwh)}</div></>
          )}
        </div>
      </div>
      <section className="card section">
        <h2>Last 30 days</h2>
        <DailyBars days={data.days} currency={c} />
      </section>
      <section className="card section">
        <h2>Per device</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Device</th><th className="num">Now</th><th className="num">Today</th><th className="num">Month</th>
                <th className="num">Month cost</th><th className="num">Projection</th><th>Source</th></tr>
            </thead>
            <tbody>
              {data.devices.map((d) => (
                <tr key={d.device_id}>
                  <td><Link to={`/devices/${d.device_id}`}>{d.name}</Link>{d.simulated && <span className="badge neutral" style={{ marginLeft: 6 }}>sim</span>}</td>
                  <td className="num">{d.online ? watts(d.current_w) : "off"}</td>
                  <td className="num">{kwh(d.today_kwh)}</td>
                  <td className="num">{kwh(d.month_kwh)}</td>
                  <td className="num">{money(d.month_cost, c)}</td>
                  <td className="num">{d.projection_kwh === null
                    ? <span className="muted small" title={`${d.measured_hours} h measured this month`}>not enough data</span>
                    : kwh(d.projection_kwh)}</td>
                  <td className="small">{d.power_source === "smart_plug" ? "smart plug" : "estimate"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
