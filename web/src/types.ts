export interface User {
  id: string;
  username: string;
  role: string;
}

export interface Gpu {
  uuid: string;
  index: number;
  name: string;
  temperature_c: number | null;
  power_w: number | null;
  power_limit_w: number | null;
  power_limit_min_w: number | null;
  power_limit_max_w: number | null;
  power_default_w: number | null;
  utilization_percent: number | null;
  memory_used_bytes: number | null;
  memory_total_bytes: number | null;
  fan_percent: number | null;
}

export interface DeviceSummary {
  cpu_usage_percent: number | null;
  cpu_temperature_c: number | null;
  memory_used_percent: number | null;
  disk_max_used_percent: number | null;
  gpu_count: number;
  gpu_max_temperature_c: number | null;
  power_w: number | null;
  hashrate_hs: number | null;
  uptime_seconds: number | null;
}

export interface UpdateItem {
  name: string;
  category: "security" | "driver" | "feature" | "other";
  /** One-line package description (Linux) or update title (Windows). */
  description: string;
  /** Candidate version. */
  version: string;
  /** Installed version (Linux). */
  current_version?: string;
  /** Repository pocket ("noble-security") or Windows Update category. */
  source?: string;
  held: boolean;
  first_seen?: string;
}

export interface Device {
  id: string;
  name: string;
  device_type: "server" | "desktop" | "notebook" | "rig";
  os: string;
  hostname: string;
  tags: string[];
  simulated: boolean;
  source: "agent" | "hiveos";
  online: boolean;
  last_seen_at: string | null;
  agent_version: string;
  dry_run: boolean;
  baseline_watts: number;
  power_source: string;
  power_source_config?: { mock_watts?: number | null };
  /** Service label per GPU UUID (detail view only). */
  gpu_labels?: Record<string, string>;
  summary: DeviceSummary;
  updates: {
    counts: Partial<Record<UpdateItem["category"], number>>;
    total: number;
    checked_at: string | null;
    items?: UpdateItem[];
    error?: string | null;
    reboot_required?: boolean;
    source?: string;
  };
  active_alerts: number;
  created_at: string;
  metrics?: {
    cpu?: { usage_percent: number; temperature_c: number | null; package_power_w: number | null; cores: number | null };
    memory?: { total_bytes: number; used_bytes: number; used_percent: number };
    disks?: { mount: string; total_bytes: number; used_bytes: number; used_percent: number }[];
    network?: { rx_bytes_per_s: number; tx_bytes_per_s: number };
    gpus?: Gpu[];
    services?: { name: string; up: boolean }[];
    power_w?: number;
    uptime_seconds?: number | null;
    rig?: { online: boolean; hashrate_hs: number | null; algo?: string; miner?: string; status?: string };
  };
  capabilities?: { actions: string[]; services: { name: string; kind: string }[]; dry_run: boolean };
  inventory?: Record<string, unknown>;
}

export interface Command {
  id: string;
  device_id: string;
  action: string;
  params: Record<string, unknown>;
  status: string;
  dry_run: boolean | null;
  created_at: string;
  finished_at: string | null;
  result: { message?: string; details?: Record<string, unknown> };
}

export interface Alert {
  id: string;
  alertname: string;
  severity: "info" | "warning" | "critical";
  status: "firing" | "resolved";
  device_id: string | null;
  device_name: string | null;
  summary: string;
  labels: Record<string, string>;
  starts_at: string;
  ends_at: string | null;
  acknowledged_at: string | null;
}

export interface AuditEntry {
  id: string;
  ts: string;
  actor_type: string;
  actor_name: string;
  action: string;
  device_id: string | null;
  target: string;
  result: string;
  ip: string;
  details: Record<string, unknown>;
}

export interface HistorySeries {
  labels: Record<string, string>;
  points: [number, number][];
}

export interface History {
  metric: string;
  range: string;
  step: number;
  unit: string;
  series: HistorySeries[];
}
