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
  /** Physical disks in the latest sample (0 for agents before 0.2.0 and for Windows). */
  disk_count?: number;
  disk_max_temperature_c?: number | null;
  /** Disks whose SMART health is "warning" or "failed". */
  disks_unhealthy?: number;
  /** Worst disk temperature level, each disk against its own type's thresholds from Settings. */
  disk_temperature_level?: "ok" | "warning" | "critical";
  /** GPU temperature limits from Settings. */
  gpu_temp_warning_c?: number;
  gpu_temp_critical_c?: number;
  /** One entry per GPU with its state, for status dots. */
  gpus?: GpuStatus[];
}

/** idle: utilization ≤ 5 %; working: above; warning / critical: above the Settings temperature limits. */
export type GpuState = "idle" | "working" | "warning" | "critical" | "unknown";

export interface GpuStatus {
  index: number | null;
  uuid: string;
  /** Service label, "" when none. */
  label: string;
  utilization_percent: number | null;
  temperature_c: number | null;
  power_w: number | null;
  state: GpuState;
}

/** GET /v1/devices/{id}/gpu-activity */
export interface GpuActivity {
  window_seconds: number;
  busy_above_percent: number;
  /** history: from the last minute of samples; live: only the latest sample was available. */
  source: "history" | "live" | "mixed";
  gpus: (GpuStatus & { max_utilization_percent: number | null; busy: boolean })[];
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
  /** A real apt hold. */
  held: boolean;
  /** Matches never_upgrade: TeraOps never installs it, but apt could unless it is held (agent 0.2.2+). */
  protected?: boolean;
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

export interface DiskIO {
  read_bytes_per_s: number;
  write_bytes_per_s: number;
  read_iops: number;
  write_iops: number;
  busy_percent: number;
  latency_ms: number | null;
}

export interface DiskSmart {
  state?: "ok" | "standby" | "unavailable" | "pending";
  reason?: string;
  hint?: string;
  checked_at?: string | null;
  collected_at?: string | null;
  passed?: boolean | null;
  power_on_hours?: number | null;
  reallocated_sectors?: number | null;
  pending_sectors?: number | null;
  offline_uncorrectable?: number | null;
  udma_crc_errors?: number | null;
  critical_warning?: number | null;
  media_errors?: number | null;
  percentage_used?: number | null;
  unsafe_shutdowns?: number | null;
  temperature_c?: number | null;
}

export interface PhysicalDisk {
  /** Opaque disk ID ("dsk_" + 16 hex digits), stable across reboots and sdX renames. */
  id: string;
  present: boolean;
  name: string;
  model: string;
  serial: string;
  id_source: string;
  size_bytes: number;
  type: "hdd" | "ssd" | "nvme" | string;
  transport: string;
  /** "HDD", "SATA SSD", "NVMe", "USB SSD"... */
  kind_label: string;
  mounts: string[];
  temperature_c: number | null;
  /** Thresholds saved in Settings for this disk's type (HDD, SATA SSD, NVMe). */
  temp_warning_c?: number;
  temp_critical_c?: number;
  temperature_level?: "ok" | "warning" | "critical";
  temperature_source: string;
  temperature_at: string | null;
  io: DiskIO | null;
  smart: DiskSmart;
  health: "ok" | "warning" | "failed" | "unknown";
  health_reasons: string[];
  first_seen_at: string | null;
  last_seen_at: string | null;
}

export interface DiskUser {
  kind: "container" | "process";
  name: string;
  pid?: number | null;
  processes?: number | null;
  read_bytes_per_s: number;
  write_bytes_per_s: number;
}

export interface DiskMonitorStatus {
  supported: boolean;
  note: string;
  smart_hint: string;
  top_users_hint: string;
}

export interface DeviceDisks {
  disks: PhysicalDisk[];
  top: DiskUser[];
  monitor: DiskMonitorStatus | null;
  received_at: string | null;
  online: boolean;
}
