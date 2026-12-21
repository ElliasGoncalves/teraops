import { api } from "../api";
import { usePoll } from "../hooks";
import type { History } from "../types";
import { celsius, hashrate, percent, rate, watts } from "../format";
import { LineChart, type ChartSeries } from "./LineChart";

export type Range = "1h" | "24h" | "7d" | "30d";

export const RANGE_SECONDS: Record<Range, number> = { "1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400 };

export interface ChartDef {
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

export const CHARTS: ChartDef[] = [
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

export const RIG_CHARTS: ChartDef[] = [
  { metrics: ["hashrate"], title: "Hashrate", format: (v) => hashrate(v), label: () => "Hashrate", slot: () => 1 },
  CHARTS[5],
  { metrics: ["power"], title: "Power", format: (v) => watts(v), label: () => "Power", slot: () => 4 },
];

export function HistoryChart({ deviceId, def, range, gpuLabels = {}, disk }: {
  deviceId: string; def: ChartDef; range: Range; gpuLabels?: Record<string, string>;
  /** Restrict per-disk metrics to one physical disk (its opaque disk ID). */
  disk?: string;
}) {
  const { data, error } = usePoll(
    () => Promise.all(def.metrics.map((m) => api.get<History>(`/v1/devices/${deviceId}/history`,
      disk ? { metric: m, range, disk } : { metric: m, range }))),
    60000,
    [deviceId, range, disk],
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

