import { useEffect, useState } from "react";
import { api } from "../api";
import { celsius, percent, watts } from "../format";
import type { GpuActivity, GpuState, GpuStatus } from "../types";

/** What a status dot means, in words: the screen-reader label and the tooltip both use it. */
export const GPU_STATE_TEXT: Record<GpuState, string> = {
  idle: "idle",
  working: "working",
  warning: "at warning temperature",
  critical: "at critical temperature",
  unknown: "no data",
};

export function gpuName(index: number | null, label: string | undefined): string {
  return label ? `GPU ${index} · ${label}` : `GPU ${index}`;
}

export function gpuTooltip(g: GpuStatus): string {
  return `${gpuName(g.index, g.label)}: ${GPU_STATE_TEXT[g.state]} — utilization ${percent(g.utilization_percent)}, `
    + `${celsius(g.temperature_c)}, ${watts(g.power_w)}`;
}

/** Grey = idle (≤ 5 %), green = working, amber = warning temperature, red = critical. Never colour alone:
 * idle is a hollow ring, critical carries a mark, and the state is in text for screen readers. */
export function GpuDot({ gpu, detail = true }: { gpu: GpuStatus; detail?: boolean }) {
  const text = detail ? gpuTooltip(gpu) : GPU_STATE_TEXT[gpu.state];
  return (
    <span className={`gpu-dot gpu-${gpu.state}`} title={gpuTooltip(gpu)} data-state={gpu.state}>
      <span className="sr-only">{text}</span>
    </span>
  );
}

/** One dot per GPU, for the overview card. */
export function GpuDots({ gpus }: { gpus: GpuStatus[] }) {
  if (gpus.length === 0) return null;
  const working = gpus.filter((g) => g.state !== "idle" && g.state !== "unknown").length;
  return (
    <div className="gpu-dots" role="group" aria-label={`GPU status: ${working} of ${gpus.length} working or hot`}>
      {gpus.map((g) => <GpuDot key={g.uuid || g.index} gpu={g} />)}
    </div>
  );
}

/** Before updates, reboot or shutdown: names the GPUs that worked in the last minute. A warning, not a block. */
export function BusyGpuWarning({ deviceId, action }: { deviceId: string; action: string }) {
  const [activity, setActivity] = useState<GpuActivity | null>(null);

  useEffect(() => {
    let stopped = false;
    api.get<GpuActivity>(`/v1/devices/${deviceId}/gpu-activity`)
      .then((a) => { if (!stopped) setActivity(a); })
      .catch(() => { /* The confirmation still works without it. */ });
    return () => { stopped = true; };
  }, [deviceId]);

  const busy = (activity?.gpus ?? []).filter((g) => g.busy);
  if (busy.length === 0) return null;
  const effect = action === "apply_security_updates"
    ? "Updates can restart the services they run on."
    : "Their work stops when the machine goes down.";
  return (
    <div className="warn-box gpu-busy" role="alert">
      <strong>{busy.length === 1 ? "A GPU is busy" : `${busy.length} GPUs are busy`}.</strong> {effect}
      <ul>
        {busy.map((g) => (
          <li key={g.uuid || g.index}>
            {gpuName(g.index, g.label)} is busy
            <span className="muted"> ({percent(g.max_utilization_percent ?? g.utilization_percent)}
              {g.max_utilization_percent !== null ? " peak in the last minute" : " now"})</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
