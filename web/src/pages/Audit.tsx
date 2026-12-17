import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { AuditEntry } from "../types";
import { actionLabel, dateTime } from "../format";

const RESULT_CLASS: Record<string, string> = {
  success: "good", failure: "critical", denied: "critical", requested: "neutral", dry_run: "info",
};

export function Audit() {
  const [items, setItems] = useState<AuditEntry[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load(next?: string | null) {
    setLoading(true);
    try {
      const res = await api.page<AuditEntry>("/v1/audit", { limit: 50, cursor: next ?? undefined });
      setItems((prev) => (next ? [...prev, ...res.data] : res.data));
      setCursor(res.next_cursor ?? null);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  return (
    <>
      <div className="page-head">
        <div><h1>Audit log</h1><p>Every login, action request, result and setting change.</p></div>
        <button className="btn small" onClick={() => load()}>Refresh</button>
      </div>
      {error && <div className="error-box" role="alert">{error}</div>}
      <div className="card table-wrap">
        <table>
          <thead><tr><th>When</th><th>Who</th><th>What</th><th>Device</th><th>Result</th><th>Details</th></tr></thead>
          <tbody>
            {items.map((e) => (
              <tr key={e.id}>
                <td className="small">{dateTime(e.ts)}</td>
                <td>{e.actor_name || e.actor_type}<div className="small muted">{e.ip}</div></td>
                <td>{actionLabel(e.action)}</td>
                <td>{e.device_id ? <Link to={`/devices/${e.device_id}`}>{e.target || e.device_id}</Link> : e.target}</td>
                <td><span className={`badge ${RESULT_CLASS[e.result] ?? "neutral"}`}>{e.result.replace("_", "-")}</span></td>
                <td className="wrap small muted mono">{Object.keys(e.details ?? {}).length ? JSON.stringify(e.details) : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {items.length === 0 && !loading && <div className="empty">No entries.</div>}
      </div>
      {cursor && (
        <div className="row" style={{ justifyContent: "center", marginTop: 12 }}>
          <button className="btn" onClick={() => load(cursor)} disabled={loading}>Load more</button>
        </div>
      )}
    </>
  );
}
