import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { usePoll } from "../hooks";
import type { Alert } from "../types";
import { ago, dateTime } from "../format";
import { SeverityBadge } from "../components/Badges";

export function Alerts() {
  const [status, setStatus] = useState<"firing" | "resolved" | "all">("firing");
  const { data, error, reload } = usePoll(() => api.get<Alert[]>("/v1/alerts", { status, limit: 100 }), 10000, [status]);

  async function ack(id: string) {
    await api.post(`/v1/alerts/${id}/ack`);
    reload();
  }

  return (
    <>
      <div className="page-head">
        <div><h1>Alerts</h1><p>From Prometheus rules and HiveOS. Push notifications go to subscribed devices.</p></div>
        <div className="segmented" role="group" aria-label="Filter">
          {(["firing", "resolved", "all"] as const).map((s) => (
            <button key={s} aria-pressed={status === s} onClick={() => setStatus(s)}>{s === "firing" ? "Active" : s[0].toUpperCase() + s.slice(1)}</button>
          ))}
        </div>
      </div>
      {error && <div className="error-box" role="alert">{error.message}</div>}
      <div className="card">
        {data && data.length === 0 && <div className="empty">{status === "firing" ? "No active alerts. All good." : "No alerts."}</div>}
        {(data ?? []).map((a) => (
          <div className="list-item" key={a.id}>
            <div className="row between">
              <div className="row">
                <SeverityBadge severity={a.severity} />
                <strong>{a.alertname.replace(/([a-z])([A-Z])/g, "$1 $2")}</strong>
                {a.status === "resolved" && <span className="badge good"><span aria-hidden="true">✓</span>resolved</span>}
                {a.acknowledged_at && a.status === "firing" && <span className="badge neutral">acknowledged</span>}
              </div>
              <span className="small muted" title={dateTime(a.starts_at)}>{ago(a.starts_at)}</span>
            </div>
            <div style={{ marginTop: 4 }}>{a.summary}</div>
            <div className="row small muted" style={{ marginTop: 4 }}>
              {a.device_id && <Link to={`/devices/${a.device_id}`}>{a.device_name ?? a.device_id}</Link>}
              <span>since {dateTime(a.starts_at)}</span>
              {a.ends_at && <span>until {dateTime(a.ends_at)}</span>}
              {a.status === "firing" && !a.acknowledged_at && (
                <button className="btn ghost small" onClick={() => ack(a.id)}>Acknowledge</button>
              )}
            </div>
          </div>
        ))}
      </div>
    </>
  );
}
