import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { StepUpDialog } from "../components/StepUpDialog";
import type { ActionOutcome } from "../components/CommandResults";
import { UNTIL_REBOOT } from "../constants";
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
  const [reducing, setReducing] = useState(false);
  const [percent, setPercent] = useState("80");

  async function reduceFleet(token: string): Promise<ActionOutcome> {
    const r = await api.post<{ batch_id: string; commands: { id: string; device_id: string; status: string }[] }>(
      "/v1/actions/reduce-all-gpus", { percent: Number(percent) }, token,
    );
    if (r.commands.length === 0) {
      return { message: "No online device allows reducing its GPUs (see each agent.yaml).", commands: [] };
    }
    const names = new Map(list.map((d) => [d.id, d.name]));
    return {
      message: `Sent to ${r.commands.length} device(s).`,
      commands: r.commands.map((c) => ({ id: c.id, label: names.get(c.device_id) ?? c.device_id })),
    };
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Overview</h1>
          <p>{list.length} devices · {online} online</p>
        </div>
        <div className="actions">
          {gpus > 0 && <button className="btn" onClick={() => setReducing(true)}>Reduce all GPUs</button>}
          <Link className="btn primary" to="/devices/add">Add device</Link>
        </div>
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
      {reducing && (
        <StepUpDialog
          title="Reduce all GPUs"
          warning="Every online device that allows it will set each GPU to this percent of its default power limit. Use it to cut power during peak tariff hours or when it is hot. Each device's own limits still apply."
          action="reduce_all_gpus"
          target="fleet"
          confirmLabel="Reduce power"
          note={UNTIL_REBOOT}
          onConfirmed={reduceFleet}
          onClose={() => setReducing(false)}
        >
          <label className="field">
            <span>Percent of default power limit (50-100)</span>
            <input type="number" min={50} max={100} value={percent} onChange={(e) => setPercent(e.target.value)} />
          </label>
        </StepUpDialog>
      )}
    </>
  );
}
