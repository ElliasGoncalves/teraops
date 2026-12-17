import { Link } from "react-router-dom";
import { api } from "../api";
import { usePoll } from "../hooks";
import { DeviceCard } from "../components/DeviceCard";
import type { Device } from "../types";
import { watts } from "../format";

export function Overview() {
  const { data: devices, error, loading } = usePoll(() => api.get<Device[]>("/v1/devices"), 5000);
  const list = devices ?? [];
  const online = list.filter((d) => d.online).length;
  const totalPower = list.filter((d) => d.online).reduce((sum, d) => sum + (d.summary.power_w ?? 0), 0);
  const alerts = list.reduce((sum, d) => sum + d.active_alerts, 0);
  const gpus = list.reduce((sum, d) => sum + d.summary.gpu_count, 0);
  const security = list.reduce((sum, d) => sum + (d.updates.counts.security ?? 0), 0);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Overview</h1>
          <p>{list.length} devices · {online} online</p>
        </div>
        <Link className="btn primary" to="/devices/add">Add device</Link>
      </div>
      <div className="grid tiles" style={{ marginBottom: 16 }}>
        <div className="tile"><div className="label">Online</div><div className="value">{online}/{list.length}</div></div>
        <div className="tile"><div className="label">Power now</div><div className="value">{watts(totalPower)}</div></div>
        <div className="tile"><div className="label">GPUs</div><div className="value">{gpus}</div></div>
        <div className="tile">
          <div className="label">Active alerts</div>
          <div className={`value ${alerts > 0 ? "t-critical" : ""}`}>{alerts}</div>
        </div>
        <div className="tile">
          <div className="label">Security updates</div>
          <div className={`value ${security > 0 ? "t-warning" : ""}`}>{security}</div>
        </div>
      </div>
      {error && <div className="error-box" role="alert">{error.message}</div>}
      {loading && !devices && <div className="spinner">Loading devices…</div>}
      {devices && list.length === 0 && (
        <div className="card empty">
          <p>No devices yet.</p>
          <Link className="btn primary" to="/devices/add">Add your first device</Link>
        </div>
      )}
      <div className="grid devices">
        {list.map((d) => <DeviceCard key={d.id} device={d} />)}
      </div>
    </>
  );
}
