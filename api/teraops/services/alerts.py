"""Alertmanager webhook processing, alert serialization and push fan-out."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import now
from ..envelope import iso, new_id
from ..models import Alert, Device, DeviceDisk, PushSubscription
from .push import PushSender

log = logging.getLogger("teraops.alerts")

SEVERITIES = {"info", "warning", "critical"}
TITLES = {
    "DeviceOffline": "Device offline",
    "GpuTemperatureHigh": "GPU temperature high",
    "GpuTemperatureCritical": "GPU temperature critical",
    "CpuTemperatureHigh": "CPU temperature high",
    "DiskAlmostFull": "Disk almost full",
    "MemoryHigh": "Memory usage high",
    "ServiceDown": "Service down",
    "SecurityUpdatesPending": "Security updates pending",
    "RigOffline": "Rig offline",
    "RigHashrateDrop": "Rig hashrate dropped",
    "DiskTemperatureHigh": "Disk temperature high",
    "DiskTemperatureCritical": "Disk temperature critical",
    "DiskReallocatedSectorsIncreased": "Disk reallocated sectors increased",
    "DiskPendingSectors": "Disk has pending sectors",
    "DiskOfflineUncorrectableIncreased": "Disk offline uncorrectable sectors increased",
    "DiskCrcErrorsIncreasing": "Disk CRC errors increasing",
    "DiskSmartFailed": "Disk SMART health failed",
    "DiskSmartStale": "Disk SMART data stale",
}
# Labels kept on a stored alert. Anything else Alertmanager sends is dropped.
KEPT_LABELS = {"alertname", "severity", "device_id", "device_type", "gpu_index", "gpu_uuid", "gpu_name", "mount",
               "service", "category", "disk_id", "disk_type", "disk"}


def title_of(alertname: str) -> str:
    if alertname in TITLES:
        return TITLES[alertname]
    words = re.sub(r"(?<!^)(?=[A-Z])", " ", alertname).split()
    return " ".join([words[0], *[w.lower() for w in words[1:]]]) if words else "Alert"


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value or value.startswith("0001-"):
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _clip(value: Any, size: int) -> str:
    return str(value)[:size] if value is not None else ""


async def ingest(db: AsyncSession, payload: dict[str, Any]) -> tuple[list[Alert], list[Alert]]:
    """Store or resolve the alerts in one Alertmanager notification.

    Returns (newly firing, newly resolved). Repeat notifications for an alert that is already stored as firing
    only refresh it, so a push goes out once per incident.
    """
    fired: list[Alert] = []
    resolved: list[Alert] = []
    items = payload.get("alerts")
    if not isinstance(items, list):
        return fired, resolved
    for item in items[:500]:
        if not isinstance(item, dict):
            continue
        labels = item.get("labels") if isinstance(item.get("labels"), dict) else {}
        annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
        fingerprint = _clip(item.get("fingerprint"), 64)
        alertname = _clip(labels.get("alertname"), 64)
        if not fingerprint or not alertname:
            continue
        severity = labels.get("severity") if labels.get("severity") in SEVERITIES else "warning"
        status = "resolved" if item.get("status") == "resolved" else "firing"
        current = await db.scalar(
            select(Alert).where(Alert.fingerprint == fingerprint, Alert.status == "firing")
            .order_by(Alert.starts_at.desc()).limit(1)
        )
        if status == "firing":
            if current is None:
                current = Alert(
                    id=new_id("alr"),
                    fingerprint=fingerprint,
                    alertname=alertname,
                    severity=severity,
                    status="firing",
                    device_id=_clip(labels.get("device_id"), 40) or None,
                    starts_at=_parse_time(item.get("startsAt")) or now(),
                )
                db.add(current)
                fired.append(current)
            summary = annotations.get("summary") or title_of(alertname)
            kept = {k: _clip(v, 128) for k, v in labels.items() if k in KEPT_LABELS}
            disk = await disk_label(db, kept.get("device_id"), kept.get("disk_id"))
            if disk:
                # Labels carry only the opaque disk id: name the disk for people (and push notifications).
                kept["disk"] = _clip(disk, 128)
                summary = f"{disk}: {summary}"
            current.summary = _clip(summary, 255)
            current.labels = kept
            current.severity = severity
        elif current is not None:
            current.status = "resolved"
            current.ends_at = _parse_time(item.get("endsAt")) or now()
            resolved.append(current)
    await db.commit()
    return fired, resolved


async def disk_label(db: AsyncSession, device_id: str | None, disk_id: str | None) -> str | None:
    """"Samsung SSD 870 EVO 1TB (/, /boot/efi)" for an alert about one disk."""
    if not device_id or not disk_id:
        return None
    row = await db.get(DeviceDisk, (device_id, disk_id))
    if row is None:
        return None
    where = f" ({', '.join(row.mounts)})" if row.mounts else f" ({row.name})" if row.name else ""
    return f"{row.model or 'Disk'}{where}"


async def device_names(db: AsyncSession, device_ids: set[str]) -> dict[str, str]:
    ids = {d for d in device_ids if d}
    if not ids:
        return {}
    rows = await db.execute(select(Device.id, Device.name).where(Device.id.in_(ids)))
    return dict(rows.all())


def to_public(alert: Alert, names: dict[str, str]) -> dict[str, Any]:
    return {
        "id": alert.id,
        "alertname": alert.alertname,
        "title": title_of(alert.alertname),
        "severity": alert.severity,
        "status": alert.status,
        "device_id": alert.device_id,
        "device_name": names.get(alert.device_id or ""),
        "summary": alert.summary,
        "labels": alert.labels or {},
        "starts_at": iso(alert.starts_at),
        "ends_at": iso(alert.ends_at),
        "acknowledged_at": iso(alert.acknowledged_at),
    }


def push_payload(alert: Alert, device_name: str | None, resolved: bool = False) -> dict[str, Any]:
    where = device_name or "TeraOps"
    prefix = "Resolved: " if resolved else ("" if alert.severity == "info" else f"[{alert.severity.upper()}] ")
    return {
        "title": f"{prefix}{title_of(alert.alertname)} on {where}",
        "body": alert.summary,
        "tag": f"teraops-{alert.fingerprint}",
        "url": f"/devices/{alert.device_id}" if alert.device_id and not resolved else "/alerts",
    }


async def broadcast(db: AsyncSession, sender: PushSender, payloads: list[dict[str, Any]]) -> int:
    """Send each payload to every subscription. Drops subscriptions the push service reports as gone."""
    if not payloads or not sender.enabled:
        return 0
    subs = (await db.scalars(select(PushSubscription))).all()
    delivered = 0
    gone: set[str] = set()
    for sub in subs:
        info = {"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}
        for payload in payloads:
            result = await sender.send(info, payload)
            if result.gone:
                gone.add(sub.id)
                break
            if result.ok:
                delivered += 1
                sub.last_success_at = now()
            else:
                log.warning("push delivery failed (status %s)", result.status)
    if gone:
        await db.execute(delete(PushSubscription).where(PushSubscription.id.in_(gone)))
    await db.commit()
    return delivered


async def notify(db: AsyncSession, sender: PushSender, fired: list[Alert], resolved: list[Alert]) -> int:
    """Push new alerts, and the resolution of critical ones."""
    worth = [a for a in resolved if a.severity == "critical"]
    names = await device_names(db, {a.device_id or "" for a in [*fired, *worth]})
    payloads = [push_payload(a, names.get(a.device_id or "")) for a in fired]
    payloads += [push_payload(a, names.get(a.device_id or ""), resolved=True) for a in worth]
    return await broadcast(db, sender, payloads)
