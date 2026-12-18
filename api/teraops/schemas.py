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


class MetricsSample(_Model):
    cpu: CpuSample
    memory: MemorySample
    disks: list[DiskSample] = Field(default_factory=list, max_length=32)
    network: NetworkSample = Field(default_factory=NetworkSample)
    gpus: list[GpuSample] = Field(default_factory=list, max_length=16)
    services: list[ServiceStatus] = Field(default_factory=list, max_length=64)
    uptime_seconds: int | None = Field(default=None, ge=0)


class UpdateItem(_Model):
    name: str = Field(max_length=200)
    category: Literal["security", "driver", "feature", "other"] = "other"
    # Human text: the package's one-line description (Linux) or the update title (Windows).
    description: str = Field(default="", max_length=400)
    version: str = Field(default="", max_length=80)  # candidate
    current_version: str = Field(default="", max_length=80)  # installed
    source: str = Field(default="", max_length=64)  # repository pocket ("noble-security") or Windows category
    held: bool = False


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
