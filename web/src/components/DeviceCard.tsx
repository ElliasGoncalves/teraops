import { Link } from "react-router-dom";
import type { Device } from "../types";
import { ago, celsius, hashrate, percent, tempLevel, watts } from "../format";
import { OnlineBadge, SimulatedBadge } from "./Badges";
import { GpuDots } from "./GpuStatus";

const TYPE_LABEL: Record<Device["device_type"], string> = {
  server: "Server",
  desktop: "Desktop",
  notebook: "Notebook",
  rig: "Mining rig",
};

function Temp({ value, warn, crit }: { value: number | null | undefined; warn?: number; crit?: number }) {
  const level = tempLevel(value, warn, crit);
  return <span className={level === "ok" ? "" : `t-${level}`}>{celsius(value)}{level === "critical" ? " ▲" : ""}</span>;
}

function LevelTemp({ value, level }: { value: number | null | undefined; level: "ok" | "warning" | "critical" }) {
  return <span className={level === "ok" ? "" : `t-${level}`}>{celsius(value)}{level === "critical" ? " ▲" : ""}</span>;
}

/** HiveOS-style card: status, key temperatures, GPU count, power, alerts, pending updates. */
export function DeviceCard({ device }: { device: Device }) {
  const s = device.summary;
  const security = device.updates.counts.security ?? 0;
  const isRig = device.device_type === "rig";
  return (
    <Link to={`/devices/${device.id}`} className={`card device-card ${device.online ? "" : "offline"}`}
      aria-label={`${device.name}, ${device.online ? "online" : "offline"}`}>
      <div className="row between">
        <div>
          <div className="name">{device.name}</div>
          <div className="meta">
            {TYPE_LABEL[device.device_type]}
            {device.os ? ` · ${device.os}` : ""}
            {device.online ? "" : ` · seen ${ago(device.last_seen_at)}`}
          </div>
        </div>
        <OnlineBadge online={device.online} />
      </div>
      <div className="stats">
        {isRig ? (
          <div className="stat"><div className="k">Hashrate</div><div className="v">{hashrate(s.hashrate_hs)}</div></div>
        ) : (
          <div className="stat"><div className="k">CPU</div><div className="v">{percent(s.cpu_usage_percent)}</div></div>
        )}
        <div className="stat">
          <div className="k">{s.gpu_count > 0 ? `GPU max (${s.gpu_count})` : "CPU temp"}</div>
          <div className="v">{s.gpu_count > 0
            ? <Temp value={s.gpu_max_temperature_c} warn={s.gpu_temp_warning_c} crit={s.gpu_temp_critical_c} />
            : <Temp value={s.cpu_temperature_c} />}</div>
        </div>
        <div className="stat"><div className="k">Power</div><div className="v">{watts(s.power_w)}</div></div>
        {!isRig && (
          <>
            <div className="stat"><div className="k">RAM</div><div className="v">{percent(s.memory_used_percent)}</div></div>
            <div className="stat"><div className="k">Disk max</div><div className="v">{percent(s.disk_max_used_percent)}</div></div>
            <div className="stat"><div className="k">Updates</div><div className="v">{device.updates.total || "0"}</div></div>
            {(s.disk_count ?? 0) > 0 && (
              // Coloured by the worst disk against its own type's thresholds from Settings (computed by the API).
              <div className="stat" title="Coloured when any disk is above its type's temperature threshold">
                <div className="k">Disk max temp</div>
                <div className="v"><LevelTemp value={s.disk_max_temperature_c} level={s.disk_temperature_level ?? "ok"} /></div></div>
            )}
          </>
        )}
      </div>
      {s.gpus && s.gpus.length > 0 && <GpuDots gpus={s.gpus} />}
      <div className="row chips">
        {device.active_alerts > 0 && (
          <span className="badge critical"><span aria-hidden="true">▲</span>{device.active_alerts} alert{device.active_alerts > 1 ? "s" : ""}</span>
        )}
        {(s.disks_unhealthy ?? 0) > 0 && (
          <span className="badge critical"><span aria-hidden="true">▲</span>{s.disks_unhealthy} disk{(s.disks_unhealthy ?? 0) > 1 ? "s" : ""} not healthy</span>
        )}
        {security > 0 && <span className="badge warning"><span aria-hidden="true">!</span>{security} security update{security > 1 ? "s" : ""}</span>}
        {device.simulated && <SimulatedBadge />}
        {device.tags.map((t) => <span key={t} className="badge neutral">#{t}</span>)}
      </div>
    </Link>
  );
}
