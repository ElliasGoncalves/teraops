// Formatting helpers. All return a dash for missing values.

const DASH = "–";

export function num(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return DASH;
  return value.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function percent(value: number | null | undefined, digits = 0): string {
  return value === null || value === undefined ? DASH : `${num(value, digits)}%`;
}

export function celsius(value: number | null | undefined): string {
  return value === null || value === undefined ? DASH : `${num(value)} °C`;
}

export function watts(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  return value >= 1000 ? `${num(value / 1000, 2)} kW` : `${num(value)} W`;
}

export function bytes(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined) return DASH;
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let v = value;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${num(v, i === 0 ? 0 : digits)} ${units[i]}`;
}

export function rate(value: number | null | undefined): string {
  return value === null || value === undefined ? DASH : `${bytes(value)}/s`;
}

export function hashrate(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  const units = ["H/s", "kH/s", "MH/s", "GH/s", "TH/s"];
  let v = value;
  let i = 0;
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000;
    i++;
  }
  return `${num(v, 2)} ${units[i]}`;
}

export function money(value: number | null | undefined, currency = "USD"): string {
  if (value === null || value === undefined) return DASH;
  return value.toLocaleString("en-US", { style: "currency", currency, minimumFractionDigits: 2 });
}

export function kwh(value: number | null | undefined): string {
  return value === null || value === undefined ? DASH : `${num(value, value < 10 ? 2 : 1)} kWh`;
}

export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return DASH;
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (s < 10) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return DASH;
  return new Date(iso).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Temperature level for colouring: normal, warning, critical. */
export function tempLevel(value: number | null | undefined, warn = 80, crit = 85): "ok" | "warning" | "critical" {
  if (value === null || value === undefined) return "ok";
  if (value > crit) return "critical";
  if (value > warn) return "warning";
  return "ok";
}

export function usageLevel(value: number | null | undefined, warn = 85, crit = 95): "ok" | "warning" | "critical" {
  if (value === null || value === undefined) return "ok";
  if (value >= crit) return "critical";
  if (value >= warn) return "warning";
  return "ok";
}

export const ACTION_LABELS: Record<string, string> = {
  shutdown: "Shut down",
  reboot: "Reboot",
  restart_service: "Restart service",
  set_power_limit: "Set GPU power limit",
  reduce_all_gpus: "Reduce all GPUs",
  apply_security_updates: "Apply security updates",
  remove_device: "Remove device",
};

export function actionLabel(action: string): string {
  const base = action.replace(/^action_/, "").replace(/_result$/, "");
  return ACTION_LABELS[base] ?? action.replace(/_/g, " ");
}
