"""Pydantic schemas for agent messages. Bounds keep a misbehaving agent from flooding the API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

KNOWN_ACTIONS = (
    "shutdown",
    "reboot",
    "restart_service",
    "set_power_limit",
    "reduce_all_gpus",
    "apply_security_updates",
)
UPDATE_CATEGORIES = ("security", "driver", "feature", "other")
DEVICE_TYPES = ("server", "desktop", "notebook", "rig")


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class GpuSample(_Model):
    uuid: str = Field(max_length=80)
    index: int = Field(ge=0, le=63)
    name: str = Field(default="", max_length=80)
    temperature_c: float | None = Field(default=None, ge=-50, le=150)
    power_w: float | None = Field(default=None, ge=0, le=3000)
    power_limit_w: float | None = Field(default=None, ge=0, le=3000)
    power_limit_min_w: float | None = Field(default=None, ge=0, le=3000)
    power_limit_max_w: float | None = Field(default=None, ge=0, le=3000)
    power_default_w: float | None = Field(default=None, ge=0, le=3000)
    utilization_percent: float | None = Field(default=None, ge=0, le=100)
    memory_used_bytes: int | None = Field(default=None, ge=0)
    memory_total_bytes: int | None = Field(default=None, ge=0)
    fan_percent: float | None = Field(default=None, ge=0, le=100)


class CpuSample(_Model):
    usage_percent: float = Field(ge=0, le=100)
    temperature_c: float | None = Field(default=None, ge=-50, le=150)
    package_power_w: float | None = Field(default=None, ge=0, le=2000)
    cores: int | None = Field(default=None, ge=1, le=1024)
    load1: float | None = Field(default=None, ge=0)


class MemorySample(_Model):
    total_bytes: int = Field(ge=0)
    used_bytes: int = Field(ge=0)
    used_percent: float = Field(ge=0, le=100)


class DiskSample(_Model):
    mount: str = Field(max_length=128)
    total_bytes: int = Field(ge=0)
    used_bytes: int = Field(ge=0)
    used_percent: float = Field(ge=0, le=100)


class NetworkSample(_Model):
    rx_bytes_per_s: float = Field(default=0, ge=0)
    tx_bytes_per_s: float = Field(default=0, ge=0)


class ServiceStatus(_Model):
    name: str = Field(max_length=64)
    up: bool


DISK_ID_PATTERN = r"^dsk_[0-9a-f]{16}$"


class DiskIO(_Model):
    read_bytes_per_s: float = Field(default=0, ge=0)
    write_bytes_per_s: float = Field(default=0, ge=0)
    read_iops: float = Field(default=0, ge=0)
    write_iops: float = Field(default=0, ge=0)
    busy_percent: float = Field(default=0, ge=0, le=100)
    latency_ms: float | None = Field(default=None, ge=0)


class DiskSmart(_Model):
    state: Literal["ok", "standby", "unavailable", "pending"] = "pending"
    reason: str = Field(default="", max_length=32)
    hint: str = Field(default="", max_length=120)
    checked_at: str | None = Field(default=None, max_length=40)
    collected_at: str | None = Field(default=None, max_length=40)
    passed: bool | None = None
    power_on_hours: int | None = Field(default=None, ge=0)
    reallocated_sectors: int | None = Field(default=None, ge=0)
    pending_sectors: int | None = Field(default=None, ge=0)
    offline_uncorrectable: int | None = Field(default=None, ge=0)
    udma_crc_errors: int | None = Field(default=None, ge=0)
    critical_warning: int | None = Field(default=None, ge=0, le=255)
    media_errors: int | None = Field(default=None, ge=0)
    percentage_used: int | None = Field(default=None, ge=0, le=255)
    unsafe_shutdowns: int | None = Field(default=None, ge=0)
    temperature_c: float | None = Field(default=None, ge=-50, le=150)


class PhysicalDiskSample(_Model):
    id: str = Field(pattern=DISK_ID_PATTERN)
    id_source: Literal["wwn", "serial", "path"] = "path"
    name: str = Field(default="", max_length=32)
    model: str = Field(default="", max_length=80)
    serial: str = Field(default="", max_length=80)
    wwn: str = Field(default="", max_length=64)
    size_bytes: int = Field(default=0, ge=0)
    type: Literal["hdd", "ssd", "nvme"] = "ssd"
    transport: Literal["sata", "nvme", "usb", "sas", "virtio", "other"] = "other"
    mounts: list[str] = Field(default_factory=list, max_length=32)
    temperature_c: float | None = Field(default=None, ge=-50, le=150)
    temperature_source: Literal["drivetemp", "nvme", "smart", "none"] = "none"
    temperature_at: str | None = Field(default=None, max_length=40)
    io: DiskIO | None = None
    smart: DiskSmart = Field(default_factory=DiskSmart)

    @field_validator("mounts")
    @classmethod
    def _short_mounts(cls, value: list[str]) -> list[str]:
        return [m[:128] for m in value]


class DiskUser(_Model):
    kind: Literal["container", "process"]
    name: str = Field(max_length=128)
    pid: int | None = Field(default=None, ge=0)
    processes: int | None = Field(default=None, ge=0)
    read_bytes_per_s: float = Field(default=0, ge=0)
    write_bytes_per_s: float = Field(default=0, ge=0)


class ContainerIO(_Model):
    name: str = Field(max_length=128)
    read_bytes_per_s: float = Field(default=0, ge=0)
    write_bytes_per_s: float = Field(default=0, ge=0)


class DiskMonitorStatus(_Model):
    supported: bool = False
    note: str = Field(default="", max_length=40)
    smart_hint: str = Field(default="", max_length=120)
    top_users_hint: str = Field(default="", max_length=120)


class MetricsSample(_Model):
    cpu: CpuSample
    memory: MemorySample
    disks: list[DiskSample] = Field(default_factory=list, max_length=32)
    network: NetworkSample = Field(default_factory=NetworkSample)
    gpus: list[GpuSample] = Field(default_factory=list, max_length=16)
    services: list[ServiceStatus] = Field(default_factory=list, max_length=64)
    uptime_seconds: int | None = Field(default=None, ge=0)
    physical_disks: list[PhysicalDiskSample] = Field(default_factory=list, max_length=32)
    disk_top: list[DiskUser] = Field(default_factory=list, max_length=10)
    container_io: list[ContainerIO] = Field(default_factory=list, max_length=64)
    # None for agents older than 0.2.0, which do not monitor physical disks.
    disk_monitor: DiskMonitorStatus | None = None


class UpdateItem(_Model):
    name: str = Field(max_length=200)
    category: Literal["security", "driver", "feature", "other"] = "other"
    # Human text: the package's one-line description (Linux) or the update title (Windows).
    description: str = Field(default="", max_length=400)
    version: str = Field(default="", max_length=80)  # candidate
    current_version: str = Field(default="", max_length=80)  # installed
    source: str = Field(default="", max_length=64)  # repository pocket ("noble-security") or Windows category
    held: bool = False  # a real apt hold (agent 0.2.2+; older agents also set it for protected packages)
    protected: bool = False  # matches never_upgrade: TeraOps never installs it, but apt could unless held


class UpdatesReport(_Model):
    source: str = Field(default="", max_length=32)  # apt, windows_update
    items: list[UpdateItem] = Field(default_factory=list, max_length=2000)
    error: str | None = Field(default=None, max_length=400)
    reboot_required: bool = False


class ReportData(_Model):
    inventory: dict[str, Any] = Field(default_factory=dict)
    updates: UpdatesReport | None = None

    @field_validator("inventory")
    @classmethod
    def _small(cls, value: dict[str, Any]) -> dict[str, Any]:
        import json

        if len(json.dumps(value)) > 65536:
            raise ValueError("inventory too large")
        return value


class ServiceDef(_Model):
    name: str = Field(max_length=64)
    kind: str = Field(default="", max_length=20)


class Capabilities(_Model):
    actions: list[str] = Field(default_factory=list, max_length=20)
    services: list[ServiceDef] = Field(default_factory=list, max_length=64)
    dry_run: bool = True

    @field_validator("actions")
    @classmethod
    def _known(cls, value: list[str]) -> list[str]:
        return [a for a in value if a in KNOWN_ACTIONS]


class HelloMessage(_Model):
    agent_version: str = Field(default="", max_length=32)
    os: str = Field(default="", max_length=20)
    hostname: str = Field(default="", max_length=128)
    capabilities: Capabilities = Field(default_factory=Capabilities)


class ResultMessage(_Model):
    command_id: str = Field(max_length=40)
    status: Literal["succeeded", "failed", "rejected"]
    dry_run: bool = False
    message: str = Field(default="", max_length=1000)
    details: dict[str, Any] = Field(default_factory=dict)
