"""Physical disks: inventory rows, SMART health, Prometheus series and the public view.

Metric labels carry only device_id, disk_id (an opaque hash from the agent) and disk_type; model and serial
stay in the device_disks table and are joined for display.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..envelope import iso
from ..models import Device, DeviceDisk
from ..schemas import MetricsSample
from .remote_write import Series
from .settings_store import Thresholds

TYPE_LABELS = {"hdd": "HDD", "ssd": "SSD", "nvme": "NVMe"}
TRANSPORT_LABELS = {"sata": "SATA", "nvme": "NVMe", "usb": "USB", "sas": "SAS", "virtio": "Virtio", "other": "Other"}


def kind_label(disk_type: str, transport: str) -> str:
    """HDD, SATA SSD, NVMe, USB SSD..."""
    if disk_type == "nvme":
        return "NVMe"
    if disk_type == "ssd" and transport in ("sata", "usb", "sas"):
        return f"{TRANSPORT_LABELS[transport]} SSD"
    return TYPE_LABELS.get(disk_type, disk_type.upper())


def health(smart: dict[str, Any]) -> tuple[str, list[str]]:
    """Return (failed | warning | ok | unknown, reasons). Failed and warning both count as not healthy."""
    if not smart or smart.get("state") in (None, "pending", "unavailable") and smart.get("passed") is None:
        return "unknown", []
    reasons: list[str] = []
    failed = False
    if smart.get("passed") is False:
        failed = True
        reasons.append("SMART overall status FAILED")
    if (smart.get("critical_warning") or 0) != 0:
        failed = True
        reasons.append(f"NVMe critical warning {smart['critical_warning']}")
    for key, text in (("reallocated_sectors", "reallocated sectors"), ("pending_sectors", "pending sectors"),
                      ("offline_uncorrectable", "offline uncorrectable sectors"), ("media_errors", "media errors")):
        if (smart.get(key) or 0) > 0:
            reasons.append(f"{smart[key]} {text}")
    if (smart.get("percentage_used") or 0) >= 100:
        reasons.append(f"{smart['percentage_used']}% of rated endurance used")
    if failed:
        return "failed", reasons
    if reasons:
        return "warning", reasons
    return "ok", reasons


LEVEL_RANK = {"ok": 0, "warning": 1, "critical": 2}


def temp_limits(disk_type: str, thresholds: Thresholds | None) -> tuple[float, float]:
    """(warning, critical) °C for a disk type, from the thresholds saved in Settings (D-63)."""
    t = thresholds or Thresholds()
    kind = disk_type if disk_type in ("hdd", "ssd", "nvme") else "ssd"
    return getattr(t, f"disk_{kind}_temp_warning"), getattr(t, f"disk_{kind}_temp_critical")


def temp_level(temp: float | None, disk_type: str, thresholds: Thresholds | None) -> str:
    """ok, warning or critical; strictly above a limit, like the alert rules."""
    if temp is None:
        return "ok"
    warn, crit = temp_limits(disk_type, thresholds)
    return "critical" if temp > crit else "warning" if temp > warn else "ok"


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


async def sync_rows(db: AsyncSession, device: Device, sample: MetricsSample, received: datetime) -> dict[str, DeviceDisk]:
    """Upsert one row per disk in the sample. Rows of disks no longer reported are kept (last_seen_at says when)."""
    rows = {r.disk_id: r for r in (await db.scalars(select(DeviceDisk).where(DeviceDisk.device_id == device.id))).all()}
    for d in sample.physical_disks:
        row = rows.get(d.id)
        if row is None:
            row = DeviceDisk(device_id=device.id, disk_id=d.id, first_seen_at=received)
            db.add(row)
            rows[d.id] = row
        smart = d.smart.model_dump()
        if smart["state"] == "unavailable" and row.smart:
            # Keep the last values next to the current reason, so a failing read does not hide a bad disk.
            smart = {**{k: v for k, v in row.smart.items() if k not in ("state", "reason", "hint", "checked_at")},
                     **{k: smart[k] for k in ("state", "reason", "hint", "checked_at")}}
        values = {
            "name": d.name, "model": d.model, "serial": d.serial, "wwn": d.wwn, "id_source": d.id_source,
            "size_bytes": float(d.size_bytes), "disk_type": d.type, "transport": d.transport, "mounts": d.mounts,
            "smart": smart,
        }
        for key, value in values.items():
            if getattr(row, key) != value:
                setattr(row, key, value)
        if d.smart.state in ("ok", "standby"):
            ok_at = _parse(d.smart.checked_at)
            if ok_at and (row.smart_ok_at is None or ok_at > row.smart_ok_at):
                row.smart_ok_at = ok_at
        row.last_seen_at = received
    return rows


def series(device_id: str, sample: MetricsSample, rows: dict[str, DeviceDisk], received: datetime,
           ts_ms: int) -> list[Series]:
    out: list[Series] = []

    def add(name: str, value: float | int | None, **labels: str) -> None:
        if value is not None:
            out.append(Series(name, {"device_id": device_id, **labels}, float(value), ts_ms))

    for d in sample.physical_disks:
        disk = {"disk_id": d.id}
        add("teraops_disk_temperature_celsius", d.temperature_c, **disk, disk_type=d.type)
        if d.io is not None:
            add("teraops_disk_read_bytes_per_second", d.io.read_bytes_per_s, **disk)
            add("teraops_disk_write_bytes_per_second", d.io.write_bytes_per_s, **disk)
            add("teraops_disk_read_iops", d.io.read_iops, **disk)
            add("teraops_disk_write_iops", d.io.write_iops, **disk)
            add("teraops_disk_busy_percent", d.io.busy_percent, **disk)
            add("teraops_disk_latency_milliseconds", d.io.latency_ms, **disk)
        # SMART values are re-sent every sample from the latest snapshot, so rules see a continuous gauge.
        s = d.smart
        if s.state in ("ok", "standby"):
            if s.passed is not None:
                add("teraops_disk_smart_passed", 1 if s.passed else 0, **disk)
            add("teraops_disk_power_on_hours", s.power_on_hours, **disk)
            add("teraops_disk_reallocated_sectors", s.reallocated_sectors, **disk)
            add("teraops_disk_pending_sectors", s.pending_sectors, **disk)
            add("teraops_disk_offline_uncorrectable", s.offline_uncorrectable, **disk)
            add("teraops_disk_udma_crc_errors", s.udma_crc_errors, **disk)
            add("teraops_disk_nvme_critical_warning", s.critical_warning, **disk)
            add("teraops_disk_nvme_media_errors", s.media_errors, **disk)
            add("teraops_disk_nvme_percentage_used", s.percentage_used, **disk)
            add("teraops_disk_nvme_unsafe_shutdowns", s.unsafe_shutdowns, **disk)
        row = rows.get(d.id)
        if row is not None and row.smart_ok_at is not None:
            add("teraops_disk_smart_age_seconds", max(0.0, (received - row.smart_ok_at).total_seconds()), **disk)
    for c in sample.container_io:
        add("teraops_container_disk_read_bytes_per_second", c.read_bytes_per_s, container=c.name)
        add("teraops_container_disk_write_bytes_per_second", c.write_bytes_per_s, container=c.name)
    return out


def public(device: Device, rows: list[DeviceDisk], thresholds: Thresholds | None = None) -> list[dict[str, Any]]:
    """Disk cards: stored identity and SMART joined with the live values of the latest sample."""
    live = {d.get("id"): d for d in (device.last_metrics or {}).get("physical_disks") or []}
    out = []
    for r in rows:
        d = live.get(r.disk_id)
        smart = (d or {}).get("smart") or r.smart or {}
        state, reasons = health(smart)
        temperature = (d or {}).get("temperature_c")
        warn, crit = temp_limits(r.disk_type, thresholds)
        out.append({
            "id": r.disk_id,
            "present": d is not None,
            "name": r.name,
            "model": r.model,
            "serial": r.serial,
            "id_source": r.id_source,
            "size_bytes": int(r.size_bytes),
            "type": r.disk_type,
            "transport": r.transport,
            "kind_label": kind_label(r.disk_type, r.transport),
            "mounts": r.mounts or [],
            "temperature_c": temperature,
            "temp_warning_c": warn,
            "temp_critical_c": crit,
            "temperature_level": temp_level(temperature, r.disk_type, thresholds),
            "temperature_source": (d or {}).get("temperature_source", "none"),
            "temperature_at": (d or {}).get("temperature_at"),
            "io": (d or {}).get("io"),
            "smart": smart,
            "health": state,
            "health_reasons": reasons,
            "first_seen_at": iso(r.first_seen_at),
            "last_seen_at": iso(r.last_seen_at),
        })
    # Present disks first, then by mount ("/" first) and name.
    out.sort(key=lambda x: (not x["present"], (x["mounts"] or ["~"])[0], x["name"]))
    return out


def live_disks(m: dict[str, Any]) -> list[dict[str, Any]]:
    return m.get("physical_disks") or []


def summary_fields(m: dict[str, Any], thresholds: Thresholds | None = None) -> dict[str, Any]:
    disks = live_disks(m)
    temps = [d["temperature_c"] for d in disks if d.get("temperature_c") is not None]
    levels = [temp_level(d.get("temperature_c"), d.get("type", ""), thresholds) for d in disks]
    unhealthy = sum(1 for d in disks if health(d.get("smart") or {})[0] in ("failed", "warning"))
    return {
        "disk_count": len(disks),
        "disk_max_temperature_c": max(temps, default=None),
        # The worst level over all disks, each against its own type's thresholds: an HDD at 52 °C is a
        # warning even when an NVMe drive at 60 °C is the hottest disk.
        "disk_temperature_level": max(levels, key=LEVEL_RANK.__getitem__, default="ok"),
        "disks_unhealthy": unhealthy,
    }

