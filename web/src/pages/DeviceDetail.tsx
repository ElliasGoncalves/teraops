import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, fieldErrors } from "../api";
import { usePoll } from "../hooks";
import type { Command, Device, Gpu, History } from "../types";
import {
  actionLabel, ago, bytes, celsius, dateTime, duration, hashrate, num, percent, rate, tempLevel, usageLevel, watts,
} from "../format";
import { Bar, DryRunBadge, OnlineBadge, SimulatedBadge } from "../components/Badges";
import { LineChart, type ChartSeries } from "../components/LineChart";
import { StepUpDialog } from "../components/StepUpDialog";
import { Modal } from "../components/Modal";
import type { ActionOutcome } from "../components/CommandResults";
import { UNTIL_REBOOT } from "../constants";

type Range = "1h" | "24h" | "7d" | "30d";

const RANGE_SECONDS: Record<Range, number> = { "1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400 };

interface ChartDef {
  metrics: string[];
  title: string;
  format: (v: number) => string;
  yMax?: number;
  needsGpu?: boolean;
  label: (labels: Record<string, string>, metric: string, gpuLabels: Record<string, string>) => string;
  slot: (labels: Record<string, string>, metric: string, i: number) => number;
}

/** "GPU 3" or, with a service label, "GPU 3 · Tributune worker 1". Labels are looked up by GPU UUID. */
export const gpuLabel = (l: Record<string, string>, _m?: string, gpuLabels: Record<string, string> = {}) => {
  const service = l.gpu_uuid ? gpuLabels[l.gpu_uuid] : undefined;
  return `GPU ${l.gpu_index ?? "?"}${service ? ` · ${service}` : ""}`;
};
const gpuSlot = (l: Record<string, string>) => (Number(l.gpu_index ?? 0) % 8) + 1;

const CHARTS: ChartDef[] = [
  { metrics: ["cpu"], title: "CPU usage", format: (v) => percent(v), yMax: 100, label: () => "CPU", slot: () => 1 },
  { metrics: ["memory"], title: "RAM used", format: (v) => percent(v), yMax: 100, label: () => "RAM", slot: () => 1 },
  { metrics: ["disk"], title: "Disk used", format: (v) => percent(v), yMax: 100, label: (l) => l.mount ?? "disk", slot: (_l, _m, i) => (i % 8) + 1 },
  {
    metrics: ["network_rx", "network_tx"], title: "Network", format: (v) => rate(v),
    label: (_l, m) => (m === "network_rx" ? "Received" : "Sent"), slot: (_l, m) => (m === "network_rx" ? 1 : 2),
  },
  { metrics: ["cpu_temperature"], title: "CPU temperature", format: (v) => celsius(v), label: () => "CPU", slot: () => 2 },
  { metrics: ["gpu_temperature"], title: "GPU temperature", format: (v) => celsius(v), needsGpu: true, label: gpuLabel, slot: gpuSlot },
  { metrics: ["gpu_power"], title: "GPU power", format: (v) => watts(v), needsGpu: true, label: gpuLabel, slot: gpuSlot },
  { metrics: ["gpu_vram"], title: "GPU memory used", format: (v) => percent(v), yMax: 100, needsGpu: true, label: gpuLabel, slot: gpuSlot },
  { metrics: ["gpu_utilization"], title: "GPU utilisation", format: (v) => percent(v), yMax: 100, needsGpu: true, label: gpuLabel, slot: gpuSlot },
  { metrics: ["power"], title: "Estimated power", format: (v) => watts(v), label: () => "Power", slot: () => 4 },
];

const RIG_CHARTS: ChartDef[] = [
  { metrics: ["hashrate"], title: "Hashrate", format: (v) => hashrate(v), label: () => "Hashrate", slot: () => 1 },
  CHARTS[5],
  { metrics: ["power"], title: "Power", format: (v) => watts(v), label: () => "Power", slot: () => 4 },
];

function HistoryChart({ deviceId, def, range, gpuLabels }: {
  deviceId: string; def: ChartDef; range: Range; gpuLabels: Record<string, string>;
}) {
  const { data, error } = usePoll(
    () => Promise.all(def.metrics.map((m) => api.get<History>(`/v1/devices/${deviceId}/history`, { metric: m, range }))),
    60000,
    [deviceId, range],
  );
  let series: ChartSeries[] = [];
  let step = 30;
  // The window ends now (re-read on every poll) so the axis always spans the whole selected range.
  const end = Math.floor(Date.now() / 1000);
  const domain: [number, number] = [end - RANGE_SECONDS[range], end];
  if (data) {
    data.forEach((h, mi) => {
      step = h.step;
      h.series.forEach((s, i) => {
        series.push({
          key: `${def.metrics[mi]}-${JSON.stringify(s.labels)}`,
          label: def.label(s.labels, def.metrics[mi], gpuLabels),
          slot: def.slot(s.labels, def.metrics[mi], i),
          points: s.points,
        });
      });
    });
    series = series.sort((a, b) => a.slot - b.slot);
  }
  return (
    <div className="card chart-card">
      <div className="head"><h3>{def.title}</h3></div>
      {error ? <div className="empty">History unavailable: {error.message}</div>
        : !data ? <div className="empty">Loading…</div>
          : <LineChart series={series} format={def.format} step={step} yMax={def.yMax} domain={domain}
            title={`${def.title}, last ${range}`} />}
    </div>
  );
}

interface PendingAction {
  action: string;
  title: string;
  warning: string;
  confirmLabel: string;
  danger: boolean;
  params: Record<string, unknown>;
  target?: string;
}

function GpuTable({ gpus, labels, canSetLimit, onSetLimit }: {
  gpus: Gpu[]; labels: Record<string, string>; canSetLimit: boolean; onSetLimit: (g: Gpu) => void;
}) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>#</th><th>Model</th><th>Service</th><th className="num">Temp</th><th className="num">Power</th>
            <th className="num">Limit</th><th className="num">Util</th><th className="num">VRAM</th><th className="num">Fan</th>
            {canSetLimit && <th />}
          </tr>
        </thead>
        <tbody>
          {gpus.map((g) => {
            const level = tempLevel(g.temperature_c);
            return (
              <tr key={g.uuid}>
                <td>{g.index}</td>
                <td title={g.uuid}>{g.name.replace("NVIDIA GeForce ", "")}</td>
                <td className={labels[g.uuid] ? "" : "muted"}>{labels[g.uuid] || "—"}</td>
                <td className={`num ${level === "ok" ? "" : `t-${level}`}`}>{celsius(g.temperature_c)}</td>
                <td className="num">{watts(g.power_w)}</td>
                <td className="num" title={`min ${num(g.power_limit_min_w)} W, max ${num(g.power_limit_max_w)} W`}>{watts(g.power_limit_w)}</td>
                <td className="num">{percent(g.utilization_percent)}</td>
                <td className="num">{bytes(g.memory_used_bytes, 1)} / {bytes(g.memory_total_bytes, 0)}</td>
                <td className="num">{percent(g.fan_percent)}</td>
                {canSetLimit && (
                  <td><button className="btn small" onClick={() => onSetLimit(g)}>Set limit</button></td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function EditDialog({ device, onClose, onSaved }: { device: Device; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(device.name);
  const [tags, setTags] = useState(device.tags.join(", "));
  const [baseline, setBaseline] = useState(String(device.baseline_watts));
  const [source, setSource] = useState(device.power_source || "estimate");
  const [plugWatts, setPlugWatts] = useState(String(device.power_source_config?.mock_watts ?? ""));
  const gpus = device.metrics?.gpus ?? [];
  const [labels, setLabels] = useState<Record<string, string>>(() => ({ ...(device.gpu_labels ?? {}) }));
  const [fieldErrs, setFieldErrs] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  async function save() {
    try {
      await api.patch(`/v1/devices/${device.id}`, {
        name: name.trim(),
        tags: tags.split(",").map((t) => t.trim()).filter(Boolean),
        baseline_watts: Number(baseline),
        power_source: source,
        ...(source === "smart_plug"
          ? { power_source_config: { mock_watts: plugWatts.trim() === "" ? null : Number(plugWatts) } }
          : {}),
        ...(gpus.length > 0
          ? { gpu_labels: Object.fromEntries(gpus.map((g) => [g.uuid, (labels[g.uuid] ?? "").trim() || null])) }
          : {}),
      });
      onSaved();
      onClose();
    } catch (e) {
      const fields = fieldErrors(e);
      setFieldErrs(fields);
      setError(Object.keys(fields).length > 0 ? "Check the highlighted fields." : e instanceof Error ? e.message : String(e));
    }
  }
  return (
    <Modal title="Edit device" onClose={onClose}>
      <label className="field"><span>Name</span><input value={name} onChange={(e) => setName(e.target.value)} maxLength={64} /></label>
      <label className="field"><span>Tags (comma separated)</span><input value={tags} onChange={(e) => setTags(e.target.value)} /></label>
      <label className="field">
        <span>Baseline watts (motherboard, fans, disks, PSU losses)</span>
        <input type="number" min={0} max={5000} value={baseline} onChange={(e) => setBaseline(e.target.value)} />
      </label>
      <label className="field">
        <span>Power source</span>
        <select value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="estimate">Estimate (GPU + CPU + baseline)</option>
          <option value="smart_plug">Smart plug (test reading until a plug driver is added)</option>
        </select>
      </label>
      {source === "smart_plug" && (
        <label className="field">
          <span>Smart plug reading in watts (test value; empty uses the estimate)</span>
          <input type="number" min={0} max={10000} value={plugWatts} onChange={(e) => setPlugWatts(e.target.value)} />
        </label>
      )}
      {gpus.length > 0 && (
        <fieldset className="plain">
          <legend>What each GPU runs (shown in the GPU table and chart legends)</legend>
          {gpus.map((g) => {
            const err = fieldErrs[`gpu_labels.${g.uuid}`];
            return (
              <label className="field" key={g.uuid}>
                <span>GPU {g.index} · {g.name.replace("NVIDIA GeForce ", "")}</span>
                <input value={labels[g.uuid] ?? ""} maxLength={48} placeholder="e.g. Tributune worker 1"
                  aria-invalid={err ? true : undefined}
                  onChange={(e) => setLabels({ ...labels, [g.uuid]: e.target.value })} />
                {err && <span className="field-error" role="alert">{err}</span>}
              </label>
            );
          })}
        </fieldset>
      )}
      {error && <div className="error-box" role="alert">{error}</div>}
      <div className="actions">
        <button className="btn ghost" onClick={onClose}>Cancel</button>
        <button className="btn primary" onClick={save}>Save</button>
      </div>
    </Modal>
  );
}

export function DeviceDetail() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const { data: device, error, reload } = usePoll(() => api.get<Device>(`/v1/devices/${id}`), 5000, [id]);
  const { data: commands, reload: reloadCommands } = usePoll(
    () => api.get<Command[]>(`/v1/devices/${id}/commands`, { limit: 8 }), 5000, [id],
  );
  const [range, setRange] = useState<Range>("24h");
  const [pending, setPending] = useState<PendingAction | null>(null);
  const [limitGpu, setLimitGpu] = useState<Gpu | null>(null);
  const [limitWatts, setLimitWatts] = useState("");
  const [percentValue, setPercentValue] = useState("80");
  const [service, setService] = useState("");
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  if (error && !device) return <div className="error-box" role="alert">{error.message}</div>;
  if (!device) return <div className="spinner">Loading…</div>;

  const m = device.metrics ?? {};
  const gpus = m.gpus ?? [];
  const caps = device.capabilities ?? { actions: [], services: [], dry_run: true };
  const allowed = (a: string) => caps.actions.includes(a);
  const isRig = device.device_type === "rig";
  const charts = (isRig ? RIG_CHARTS : CHARTS).filter((c) => !c.needsGpu || gpus.length > 0);
  const offlineNote = device.online ? "" : " The device is offline, so the request will fail.";

  async function runAction(token: string, p: PendingAction): Promise<ActionOutcome> {
    const cmd = await api.post<Command>(`/v1/devices/${device!.id}/actions`, { action: p.action, params: p.params }, token);
    reloadCommands();
    return {
      message: `${actionLabel(p.action)} sent to ${device!.name}.${device!.dry_run ? " Dry-run: the agent only logs what it would run." : ""}`,
      commands: [{ id: cmd.id, label: device!.name }],
      goingDown: p.action === "shutdown" || p.action === "reboot",
    };
  }

  async function refreshReport() {
    try {
      await api.post(`/v1/devices/${device!.id}/refresh-report`);
      setNotice("Report requested. Update checks can take a few minutes on Windows.");
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e));
    }
  }

  const disks = m.disks ?? [];
  const updates = device.updates;
  const updateItems = updates.items ?? [];

  return (
    <>
      <div className="page-head">
        <div>
          <div className="row">
            <h1>{device.name}</h1>
            <OnlineBadge online={device.online} />
            {device.simulated && <SimulatedBadge />}
            {device.dry_run && device.source === "agent" && <DryRunBadge />}
          </div>
          <p className="small">
            {device.device_type} · {device.os || "unknown OS"} · {device.hostname || "–"} · last seen {ago(device.last_seen_at)}
            {device.agent_version ? ` · agent ${device.agent_version}` : ""}
          </p>
        </div>
        <div className="row">
          <button className="btn small" onClick={() => setEditing(true)}>Edit</button>
          <button className="btn small danger" onClick={() => setRemoving(true)}>Remove</button>
        </div>
      </div>

      <div className="grid tiles">
        {isRig ? (
          <div className="tile"><div className="label">Hashrate</div><div className="value">{hashrate(m.rig?.hashrate_hs)}</div>
            <div className="sub">{m.rig?.algo ?? ""} {m.rig?.miner ?? ""}</div></div>
        ) : (
          <>
            <div className="tile"><div className="label">CPU</div><div className="value">{percent(m.cpu?.usage_percent)}</div>
              <div className="sub">{m.cpu?.cores ?? "–"} threads</div><Bar value={m.cpu?.usage_percent} level={usageLevel(m.cpu?.usage_percent)} /></div>
            <div className="tile"><div className="label">CPU temp</div>
              <div className={`value t-${tempLevel(m.cpu?.temperature_c, 85, 95)}`}>{celsius(m.cpu?.temperature_c)}</div>
              <div className="sub">{m.cpu?.package_power_w != null ? `${watts(m.cpu.package_power_w)} package` : "no sensor"}</div></div>
            <div className="tile"><div className="label">RAM</div><div className="value">{percent(m.memory?.used_percent)}</div>
              <div className="sub">{bytes(m.memory?.used_bytes)} / {bytes(m.memory?.total_bytes, 0)}</div>
              <Bar value={m.memory?.used_percent} level={usageLevel(m.memory?.used_percent, 90, 95)} /></div>
            <div className="tile"><div className="label">Network</div><div className="value small">↓ {rate(m.network?.rx_bytes_per_s)}</div>
              <div className="value small">↑ {rate(m.network?.tx_bytes_per_s)}</div></div>
          </>
        )}
        <div className="tile"><div className="label">Power</div><div className="value">{watts(m.power_w)}</div>
          <div className="sub">{device.power_source === "smart_plug" ? "smart plug" : "estimate"}</div></div>
        <div className="tile"><div className="label">Uptime</div><div className="value">{duration(m.uptime_seconds)}</div></div>
        {disks.map((d) => (
          <div className="tile" key={d.mount}><div className="label">Disk {d.mount}</div>
            <div className="value">{percent(d.used_percent)}</div>
            <div className="sub">{bytes(d.used_bytes)} / {bytes(d.total_bytes, 0)}</div>
            <Bar value={d.used_percent} level={usageLevel(d.used_percent, 85, 95)} /></div>
        ))}
      </div>

      {gpus.length > 0 && (
        <section className="card section">
          <div className="row between"><h2>GPUs</h2>
            {allowed("reduce_all_gpus") && (
              <button className="btn small" onClick={() => setPending({
                action: "reduce_all_gpus", title: "Reduce all GPUs", confirmLabel: "Reduce power",
                warning: `Every GPU on ${device.name} will be set to a percentage of its default power limit (never below its minimum). Use 100% to restore the defaults.`,
                danger: false, params: {},
              })}>Reduce all GPUs</button>
            )}
          </div>
          <GpuTable gpus={gpus} labels={device.gpu_labels ?? {}} canSetLimit={allowed("set_power_limit")} onSetLimit={(g) => {
            setLimitGpu(g);
            setLimitWatts(String(Math.round(g.power_limit_w ?? g.power_default_w ?? 0)));
          }} />
        </section>
      )}

      {(m.services ?? []).length > 0 && (
        <section className="card section">
          <h2>Services</h2>
          <div className="row">
            {(m.services ?? []).map((s) => (
              <span key={s.name} className={`badge ${s.up ? "good" : "critical"}`}>
                <span aria-hidden="true">{s.up ? "●" : "▲"}</span>{s.name} {s.up ? "running" : "down"}
              </span>
            ))}
          </div>
        </section>
      )}

      <section className="section">
        <div className="row between" style={{ marginBottom: 10 }}>
          <h2 style={{ margin: 0 }}>History</h2>
          <div className="segmented" role="group" aria-label="Time range">
            {(["1h", "24h", "7d", "30d"] as Range[]).map((r) => (
              <button key={r} aria-pressed={range === r} onClick={() => setRange(r)}>{r}</button>
            ))}
          </div>
        </div>
        <div className="grid charts">
          {charts.map((c) => (
            <HistoryChart key={c.title} deviceId={device.id} def={c} range={range} gpuLabels={device.gpu_labels ?? {}} />
          ))}
        </div>
      </section>

      {device.source === "agent" && (
        <section className="card section">
          <div className="row between">
            <h2>Pending updates ({updates.total})</h2>
            <button className="btn small" onClick={refreshReport} disabled={!device.online}>Check now</button>
          </div>
          {notice && <div className="info-box small" role="status" style={{ marginBottom: 8 }}>{notice}</div>}
          <p className="small muted">
            Last check {ago(updates.checked_at)}{updates.source ? ` (${updates.source})` : ""}. TeraOps only notifies;
            it never installs updates on its own.{updates.reboot_required ? " A reboot is required." : ""}
          </p>
          {updates.error && <div className="warn-box small">{updates.error}</div>}
          {updateItems.length === 0 ? <div className="empty">No pending updates.</div> : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Type</th><th>Name</th><th>Description</th><th>Source</th><th>Pending since</th></tr></thead>
                <tbody>
                  {[...updateItems].sort((a, b) => (a.category === "security" ? -1 : 0) - (b.category === "security" ? -1 : 0)).map((u) => (
                    <tr key={u.name}>
                      <td><span className={`badge ${u.category === "security" ? "warning" : "neutral"}`}>{u.category}</span>
                        {u.held && <span className="badge neutral" title="Held or protected: never installed by TeraOps"> held</span>}</td>
                      <td>{u.name}</td>
                      <td className="wrap small">
                        <div>{u.description || <span className="muted">No description</span>}</div>
                        {(u.current_version || u.version) && (
                          <div className="muted mono version-line">
                            {u.current_version ? `${u.current_version} → ${u.version || "?"}` : u.version}
                          </div>
                        )}
                      </td>
                      <td className="small muted">{u.source || "—"}</td>
                      <td className="small">{dateTime(u.first_seen)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {device.source === "agent" && (
        <section className="card section">
          <h2>Actions</h2>
          {caps.actions.length === 0 ? (
            <p className="muted">This device allows no remote actions. Enable them in its <code>agent.yaml</code>.</p>
          ) : (
            <div className="row">
              {allowed("restart_service") && caps.services.length > 0 && (
                <button className="btn" onClick={() => { setService(caps.services[0].name); setPending({
                  action: "restart_service", title: "Restart service", confirmLabel: "Restart",
                  warning: `The selected service on ${device.name} will be restarted. It is briefly unavailable.${offlineNote}`,
                  danger: false, params: {},
                }); }}>Restart service</button>
              )}
              {allowed("apply_security_updates") && (
                <button className="btn" onClick={() => setPending({
                  action: "apply_security_updates", title: "Apply security updates", confirmLabel: "Install security updates",
                  warning: `Security updates will be installed on ${device.name}. Held packages, the kernel and the NVIDIA driver are never touched. Services may restart.${offlineNote}`,
                  danger: true, params: {},
                })}>Apply security updates</button>
              )}
              {allowed("reboot") && (
                <button className="btn danger" onClick={() => setPending({
                  action: "reboot", title: `Reboot ${device.name}`, confirmLabel: "Reboot",
                  warning: `This will reboot ${device.name}. Configured services are stopped first. It will be unavailable for a few minutes.${offlineNote}`,
                  danger: true, params: {},
                })}>Reboot</button>
              )}
              {allowed("shutdown") && (
                <button className="btn danger" onClick={() => setPending({
                  action: "shutdown", title: `Shut down ${device.name}`, confirmLabel: "Shut down",
                  warning: `This will shut down ${device.name}. It cannot be powered on again remotely until Wake-on-LAN or a smart plug is set up.${offlineNote}`,
                  danger: true, params: {},
                })}>Shut down</button>
              )}
            </div>
          )}
          {(commands ?? []).length > 0 && (
            <>
              <h3 style={{ marginTop: 16 }}>Recent commands</h3>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>When</th><th>Action</th><th>Status</th><th>Result</th></tr></thead>
                  <tbody>
                    {(commands ?? []).map((c) => (
                      <tr key={c.id}>
                        <td className="small">{dateTime(c.created_at)}</td>
                        <td>{actionLabel(c.action)}</td>
                        <td><span className={`badge ${c.status === "succeeded" ? "good" : c.status === "dry_run" ? "info" : c.status === "sent" || c.status === "pending" ? "neutral" : "critical"}`}>
                          {c.status === "dry_run" ? "dry-run" : c.status}</span></td>
                        <td className="wrap small">{c.result?.message ?? ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>
      )}

      {pending && (
        <StepUpDialog
          title={pending.title}
          warning={pending.warning}
          action={pending.action}
          target={device.id}
          confirmLabel={pending.confirmLabel}
          danger={pending.danger}
          dryRun={device.dry_run}
          note={pending.action === "reduce_all_gpus" ? UNTIL_REBOOT : undefined}
          onClose={() => setPending(null)}
          onConfirmed={(token) => {
            const params = pending.action === "reduce_all_gpus" ? { percent: Number(percentValue) }
              : pending.action === "restart_service" ? { name: service } : pending.params;
            return runAction(token, { ...pending, params });
          }}
        >
          {pending.action === "reduce_all_gpus" && (
            <label className="field"><span>Percent of the default limit (50-100)</span>
              <input type="number" min={50} max={100} value={percentValue} onChange={(e) => setPercentValue(e.target.value)} /></label>
          )}
          {pending.action === "restart_service" && (
            <label className="field"><span>Service</span>
              <select value={service} onChange={(e) => setService(e.target.value)}>
                {caps.services.map((s) => <option key={s.name} value={s.name}>{s.name} ({s.kind})</option>)}
              </select></label>
          )}
        </StepUpDialog>
      )}

      {limitGpu && (
        <StepUpDialog
          title={`Power limit for GPU ${limitGpu.index}${device.gpu_labels?.[limitGpu.uuid] ? ` · ${device.gpu_labels[limitGpu.uuid]}` : ""}`}
          warning={`Set the power limit of ${limitGpu.name} (GPU ${limitGpu.index}) on ${device.name}. Allowed range: ${num(limitGpu.power_limit_min_w)}-${num(limitGpu.power_limit_max_w)} W, default ${num(limitGpu.power_default_w)} W.`}
          action="set_power_limit"
          target={device.id}
          confirmLabel="Apply limit"
          dryRun={device.dry_run}
          note={UNTIL_REBOOT}
          onClose={() => setLimitGpu(null)}
          onConfirmed={(token) => runAction(token, {
            action: "set_power_limit", title: "", warning: "", confirmLabel: "", danger: false,
            params: { gpu_uuid: limitGpu.uuid, watts: Number(limitWatts) },
          })}
        >
          <label className="field"><span>Watts</span>
            <input type="number" min={limitGpu.power_limit_min_w ?? 0} max={limitGpu.power_limit_max_w ?? 1000}
              value={limitWatts} onChange={(e) => setLimitWatts(e.target.value)} required /></label>
        </StepUpDialog>
      )}

      {editing && <EditDialog device={device} onClose={() => setEditing(false)} onSaved={reload} />}

      {removing && (
        <StepUpDialog
          title={`Remove ${device.name}`}
          warning={`${device.name} will be removed from TeraOps and its agent disconnected. Its token stops working; to add it back, pair it again. Metrics history stays in Prometheus until it ages out.`}
          action="remove_device"
          target={device.id}
          confirmLabel="Remove device"
          danger
          onClose={() => setRemoving(false)}
          onConfirmed={async (token) => {
            await api.del(`/v1/devices/${device.id}`, token);
            navigate("/", { replace: true });
          }}
        />
      )}
      <p className="small muted section"><Link to="/">← Back to overview</Link></p>
    </>
  );
}
