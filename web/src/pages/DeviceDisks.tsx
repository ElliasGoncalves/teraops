import { useState } from "react";
import { api } from "../api";
import { usePoll } from "../hooks";
import type { DeviceDisks, DiskSmart, DiskUser, PhysicalDisk } from "../types";
import { ago, bytes, celsius, dateTime, num, percent, rate } from "../format";
import { HistoryChart, type ChartDef, type Range } from "../components/HistoryChart";

const RANGES: Range[] = ["1h", "24h", "7d", "30d"];

const direction = (l: Record<string, string>) => (l.direction === "write" ? "Write" : "Read");
const directionSlot = (l: Record<string, string>) => (l.direction === "write" ? 2 : 1);

export const DISK_CHARTS: ChartDef[] = [
  { metrics: ["disk_temperature"], title: "Temperature", format: (v) => celsius(v), label: () => "Temperature", slot: () => 2 },
  { metrics: ["disk_throughput"], title: "Read / write", format: (v) => rate(v), label: direction, slot: directionSlot },
  { metrics: ["disk_iops"], title: "IOPS", format: (v) => num(v), label: direction, slot: directionSlot },
  { metrics: ["disk_busy"], title: "Busy", format: (v) => percent(v), yMax: 100, label: () => "Busy", slot: () => 1 },
];

const HEALTH: Record<PhysicalDisk["health"], { cls: string; icon: string; text: string }> = {
  ok: { cls: "good", icon: "●", text: "SMART OK" },
  warning: { cls: "warning", icon: "!", text: "SMART warning" },
  failed: { cls: "critical", icon: "▲", text: "SMART FAILED" },
  unknown: { cls: "neutral", icon: "?", text: "SMART unknown" },
};

/** One line on how fresh the SMART data is, or why there is none. */
export function smartStatus(s: DiskSmart): string {
  switch (s.state) {
    case "ok":
      return `SMART read ${ago(s.checked_at)}`;
    case "standby":
      return s.collected_at
        ? `standby, last value from ${dateTime(s.collected_at)}`
        : "standby, not read yet (TeraOps never wakes a sleeping disk)";
    case "unavailable":
      return `SMART not available${s.hint ? `: ${s.hint}` : ""}`;
    default:
      return "SMART check pending";
  }
}

function Counter({ label, value, bad, title }: { label: string; value: number | null | undefined; bad?: boolean; title?: string }) {
  return (
    <div className="stat" title={title}>
      <div className="k">{label}</div>
      <div className={`v ${bad && (value ?? 0) > 0 ? "t-critical" : ""}`}>{num(value)}</div>
    </div>
  );
}

function DiskCard({ disk }: { disk: PhysicalDisk }) {
  const s = disk.smart ?? {};
  // The API compares with the thresholds saved in Settings for this disk's type (D-63).
  const level = disk.temperature_level ?? "ok";
  const limits = disk.temp_warning_c != null && disk.temp_critical_c != null
    ? `${disk.kind_label} limits: warning above ${num(disk.temp_warning_c)} °C, critical above ${num(disk.temp_critical_c)} °C (Settings)`
    : undefined;
  const health = HEALTH[disk.health] ?? HEALTH.unknown;
  const io = disk.io;
  const nvme = disk.type === "nvme";
  const tempNote = disk.temperature_c == null ? "not available"
    : disk.temperature_source === "smart" ? `from SMART, ${ago(disk.temperature_at)}`
      : disk.temperature_at ? `last read ${ago(disk.temperature_at)}` : "live";
  return (
    <article className="card disk-card" aria-label={`Disk ${disk.model || disk.name}`}>
      <div className="row between">
        <div>
          <div className="name">{disk.model || "Unknown model"}</div>
          <div className="meta">
            {disk.kind_label} · {bytes(disk.size_bytes, 0)} · {disk.name}
            {disk.mounts.length > 0 ? ` · ${disk.mounts.join(", ")}` : " · not mounted"}
          </div>
        </div>
        <span className={`badge ${health.cls}`} title={disk.health_reasons.join("; ") || undefined}>
          <span aria-hidden="true">{health.icon}</span>{health.text}
        </span>
      </div>
      {!disk.present && (
        <div className="warn-box small">Not in the latest sample (removed or not detected). Last seen {ago(disk.last_seen_at)}.</div>
      )}
      {disk.health_reasons.length > 0 && (
        <ul className="small disk-reasons">{disk.health_reasons.map((r) => <li key={r}>{r}</li>)}</ul>
      )}
      <div className="stats">
        <div className="stat" title={limits}><div className="k">Temperature</div>
          <div className={`v ${level === "ok" ? "" : `t-${level}`}`}>{disk.temperature_c == null ? "–" : celsius(disk.temperature_c)}</div>
          <div className="sub">{tempNote}</div></div>
        <div className="stat"><div className="k">Read</div><div className="v">{rate(io?.read_bytes_per_s)}</div></div>
        <div className="stat"><div className="k">Write</div><div className="v">{rate(io?.write_bytes_per_s)}</div></div>
        <div className="stat"><div className="k">IOPS</div>
          <div className="v">{io ? num(io.read_iops + io.write_iops) : "–"}</div>
          <div className="sub">{io ? `${num(io.read_iops)} r / ${num(io.write_iops)} w` : ""}</div></div>
        <div className="stat"><div className="k">Busy</div><div className="v">{percent(io?.busy_percent)}</div></div>
        <div className="stat"><div className="k">Power-on</div>
          <div className="v">{s.power_on_hours == null ? "–" : `${num(s.power_on_hours)} h`}</div></div>
      </div>
      <div className="stats counters">
        {nvme ? (
          <>
            <Counter label="Critical warning" value={s.critical_warning} bad />
            <Counter label="Media errors" value={s.media_errors} bad />
            <Counter label="Wear used" value={s.percentage_used} title="Percentage of rated endurance used" />
            <Counter label="Unsafe shutdowns" value={s.unsafe_shutdowns} />
          </>
        ) : (
          <>
            <Counter label="Reallocated" value={s.reallocated_sectors} bad title="SMART 5: reallocated sectors" />
            <Counter label="Pending" value={s.pending_sectors} bad title="SMART 197: current pending sectors" />
            <Counter label="Uncorrectable" value={s.offline_uncorrectable} bad title="SMART 198: offline uncorrectable" />
            <Counter label="CRC errors" value={s.udma_crc_errors} title="SMART 199: UDMA CRC errors (cable, connector or power path)" />
          </>
        )}
      </div>
      <p className="small muted disk-smart-line">{smartStatus(s)}</p>
    </article>
  );
}

export function TopUsersTable({ users }: { users: DiskUser[] }) {
  if (users.length === 0) return <div className="empty">No disk activity right now.</div>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Container or process</th><th className="num">Read</th><th className="num">Write</th></tr></thead>
        <tbody>
          {users.map((u) => (
            <tr key={`${u.kind}-${u.name}-${u.pid ?? ""}`}>
              <td>
                <span className={`badge ${u.kind === "container" ? "info" : "neutral"}`}>{u.kind}</span>{" "}
                {u.name}
                {u.kind === "process" && u.pid != null && <span className="muted small"> (pid {u.pid})</span>}
                {u.kind === "container" && (u.processes ?? 0) > 1 && <span className="muted small"> ({u.processes} processes)</span>}
              </td>
              <td className="num">{rate(u.read_bytes_per_s)}</td>
              <td className="num">{rate(u.write_bytes_per_s)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Why there are no disk cards, if the agent said so. */
export function monitorNote(data: DeviceDisks | null | undefined): string | null {
  const m = data?.monitor;
  if (!m) return data && data.disks.length === 0 ? "This agent does not report physical disks yet (agent 0.2.0 or later)." : null;
  if (m.supported) return null;
  if (m.note === "linux_only") return "Physical disk monitoring is Linux only.";
  if (m.note === "disabled") return "Physical disk monitoring is turned off in this agent's agent.yaml (disks.enabled).";
  return `Physical disk monitoring is not available${m.note ? ` (${m.note})` : ""}.`;
}

/** Device detail → Disks: one card per physical disk, per-disk history and the live top disk users. */
export function DisksSection({ deviceId, range, onRange }: { deviceId: string; range: Range; onRange: (r: Range) => void }) {
  const { data, error } = usePoll(() => api.get<DeviceDisks>(`/v1/devices/${deviceId}/disks`), 5000, [deviceId]);
  const [picked, setPicked] = useState<string | null>(null);
  if (error && !data) return <section className="card section"><h2>Disks</h2><div className="error-box">{error.message}</div></section>;
  if (!data) return null;
  const note = monitorNote(data);
  const disks = data.disks;
  const selected = disks.find((d) => d.id === picked) ?? disks[0];
  const hints = [data.monitor?.smart_hint, data.monitor?.top_users_hint].filter(Boolean) as string[];
  return (
    <section className="section" aria-label="Disks">
      <h2>Disks</h2>
      {note && <div className="info-box small" role="status">{note}</div>}
      {hints.map((h) => <div key={h} className="warn-box small" style={{ marginBottom: 8 }}>Agent: {h}</div>)}
      {disks.length > 0 && (
        <div className="grid disks">{disks.map((d) => <DiskCard key={d.id} disk={d} />)}</div>
      )}

      {selected && (
        <div className="section">
          <div className="row between" style={{ marginBottom: 10 }}>
            <h3 style={{ margin: 0 }}>Disk history</h3>
            <div className="row">
              {disks.length > 1 && (
                <div className="segmented" role="group" aria-label="Disk">
                  {disks.map((d) => (
                    <button key={d.id} aria-pressed={selected.id === d.id} onClick={() => setPicked(d.id)}
                      title={`${d.model} (${d.kind_label})`}>
                      {d.mounts[0] ?? d.name}
                    </button>
                  ))}
                </div>
              )}
              <div className="segmented" role="group" aria-label="Disk history range">
                {RANGES.map((r) => (
                  <button key={r} aria-pressed={range === r} onClick={() => onRange(r)}>{r}</button>
                ))}
              </div>
            </div>
          </div>
          <div className="grid charts">
            {DISK_CHARTS.map((c) => (
              <HistoryChart key={`${selected.id}-${c.title}`} deviceId={deviceId} def={c} range={range} disk={selected.id} />
            ))}
          </div>
        </div>
      )}

      {data.monitor?.supported && (
        <section className="card section">
          <div className="row between">
            <h3 style={{ margin: 0 }}>Top disk users</h3>
            <span className="small muted">live · {ago(data.received_at)}</span>
          </div>
          <TopUsersTable users={data.top} />
        </section>
      )}
    </section>
  );
}
