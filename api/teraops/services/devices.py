"""Device presentation, online state and command dispatch."""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any

from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..db import now
from ..envelope import ApiError, iso, new_id
from ..models import Command, Device
from . import disks as disk_svc
from .settings_store import Thresholds
from .signing import CommandSigner

log = logging.getLogger("teraops.devices")

AGENT_ONLINE_SECONDS = 45
RIG_ONLINE_SECONDS = 180
# A GPU above this utilization counts as working (D-66).
GPU_BUSY_PERCENT = 5.0


def is_online(app: FastAPI, device: Device) -> bool:
    if device.last_seen_at is None:
        return False
    age = (now() - device.last_seen_at).total_seconds()
    if device.source == "hiveos":
        return bool(device.last_metrics.get("rig", {}).get("online")) and age < RIG_ONLINE_SECONDS
    return app.state.hub.is_connected(device.id) and age < AGENT_ONLINE_SECONDS


def gpu_state(gpu: dict[str, Any], thresholds: Thresholds | None = None) -> str:
    """critical, warning, working, idle or unknown. Temperature wins: strictly above the Settings limits, like the
    alert rules; otherwise working above GPU_BUSY_PERCENT utilization (D-66)."""
    t = thresholds or Thresholds()
    temp = gpu.get("temperature_c")
    if temp is not None and temp > t.gpu_temp_critical:
        return "critical"
    if temp is not None and temp > t.gpu_temp_warning:
        return "warning"
    util = gpu.get("utilization_percent")
    if util is None:
        return "unknown"
    return "working" if util > GPU_BUSY_PERCENT else "idle"


def gpu_states(device: Device, thresholds: Thresholds | None = None) -> list[dict[str, Any]]:
    """One entry per GPU in the latest sample, with its service label and state, for status dots."""
    labels = device.gpu_labels or {}
    out = []
    for g in (device.last_metrics or {}).get("gpus") or []:
        uuid = g.get("uuid") or ""
        out.append({
            "index": g.get("index"),
            "uuid": uuid,
            "label": labels.get(uuid, ""),
            "utilization_percent": g.get("utilization_percent"),
            "temperature_c": g.get("temperature_c"),
            "power_w": g.get("power_w"),
            "state": gpu_state(g, thresholds),
        })
    return out


def summary(device: Device, thresholds: Thresholds | None = None) -> dict[str, Any]:
    m = device.last_metrics or {}
    gpus = m.get("gpus") or []
    t = thresholds or Thresholds()
    temps = [g["temperature_c"] for g in gpus if g.get("temperature_c") is not None]
    disks = m.get("disks") or []
    rig = m.get("rig") or {}
    return {
        "cpu_usage_percent": (m.get("cpu") or {}).get("usage_percent"),
        "cpu_temperature_c": (m.get("cpu") or {}).get("temperature_c"),
        "memory_used_percent": (m.get("memory") or {}).get("used_percent"),
        "disk_max_used_percent": max((d["used_percent"] for d in disks), default=None),
        "gpu_count": len(gpus),
        "gpu_max_temperature_c": max(temps, default=None),
        "gpu_temp_warning_c": t.gpu_temp_warning,
        "gpu_temp_critical_c": t.gpu_temp_critical,
        "gpus": gpu_states(device, t),
        "power_w": m.get("power_w"),
        "hashrate_hs": rig.get("hashrate_hs"),
        "uptime_seconds": m.get("uptime_seconds"),
        **disk_svc.summary_fields(m, thresholds),
    }


def to_public(app: FastAPI, device: Device, active_alerts: int = 0, detail: bool = False,
              thresholds: Thresholds | None = None) -> dict[str, Any]:
    updates = device.updates or {}
    out: dict[str, Any] = {
        "id": device.id,
        "name": device.name,
        "device_type": device.device_type,
        "os": device.os,
        "hostname": device.hostname,
        "tags": device.tags or [],
        "simulated": device.simulated,
        "source": device.source,
        "online": is_online(app, device),
        "last_seen_at": iso(device.last_seen_at),
        "agent_version": device.agent_version,
        "dry_run": bool((device.capabilities or {}).get("dry_run", True)),
        "baseline_watts": device.baseline_watts,
        "power_source": device.power_source,
        "summary": summary(device, thresholds),
        "updates": {"counts": updates.get("counts", {}), "total": updates.get("total", 0),
                    "checked_at": updates.get("checked_at")},
        "active_alerts": active_alerts,
        "created_at": iso(device.created_at),
    }
    if detail:
        out["metrics"] = device.last_metrics or {}
        out["capabilities"] = device.capabilities or {"actions": [], "services": [], "dry_run": True}
        out["inventory"] = device.inventory or {}
        out["updates"] = updates or {"counts": {}, "total": 0, "items": []}
        out["power_source_config"] = device.power_source_config or {}
        out["gpu_labels"] = device.gpu_labels or {}
    return out


GPU_UUID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
GPU_LABEL_MAX = 48


def merge_gpu_labels(device: Device, updates: dict[str, str | None]) -> dict[str, str]:
    """Apply label edits keyed by GPU UUID. Empty or null removes a label; new labels need a known GPU."""
    known = {g.get("uuid") for g in (device.last_metrics or {}).get("gpus") or []}
    labels = dict(device.gpu_labels or {})
    for uuid, value in updates.items():
        if not GPU_UUID_PATTERN.match(uuid):
            raise ApiError("VALIDATION_ERROR", details=[{"field": f"gpu_labels.{uuid[:40]}", "issue": "invalid",
                                                         "message": "Not a GPU UUID"}])
        text_value = " ".join(str(value or "").split())
        if not text_value:
            labels.pop(uuid, None)
            continue
        if len(text_value) > GPU_LABEL_MAX:
            raise ApiError("VALIDATION_ERROR", details=[{"field": f"gpu_labels.{uuid}", "issue": "too_long",
                                                         "message": f"At most {GPU_LABEL_MAX} characters"}])
        if uuid not in known and uuid not in labels:
            raise ApiError("VALIDATION_ERROR", details=[{"field": f"gpu_labels.{uuid}", "issue": "unknown_gpu"}])
        labels[uuid] = text_value
    return labels


def command_public(cmd: Command) -> dict[str, Any]:
    return {
        "id": cmd.id,
        "device_id": cmd.device_id,
        "action": cmd.action,
        "params": cmd.params,
        "status": cmd.status,
        "dry_run": cmd.dry_run,
        "requested_by": cmd.requested_by,
        "created_at": iso(cmd.created_at),
        "sent_at": iso(cmd.sent_at),
        "finished_at": iso(cmd.finished_at),
        "expires_at": iso(cmd.expires_at),
        "result": cmd.result,
        "batch_id": cmd.batch_id,
    }


def validate_action(device: Device, action: str, params: dict[str, Any]) -> dict[str, Any]:
    """Check the action against what the device allows and its current hardware; return clean params."""
    caps = device.capabilities or {}
    if action not in (caps.get("actions") or []):
        raise ApiError("FORBIDDEN", f"This device does not allow '{action}' (see its agent.yaml)")
    if action in ("shutdown", "reboot", "apply_security_updates"):
        return {}
    if action == "restart_service":
        name = str(params.get("name", ""))
        allowed = {s.get("name") for s in caps.get("services") or []}
        if name not in allowed:
            raise ApiError("VALIDATION_ERROR", "Service is not in this device's list",
                           details=[{"field": "name", "issue": "not_allowed"}])
        return {"name": name}
    gpus = (device.last_metrics or {}).get("gpus") or []
    if not gpus:
        raise ApiError("CONFLICT", "No GPU data reported by this device")
    if action == "set_power_limit":
        uuid = str(params.get("gpu_uuid", ""))
        gpu = next((g for g in gpus if g.get("uuid") == uuid), None)
        if gpu is None:
            raise ApiError("VALIDATION_ERROR", details=[{"field": "gpu_uuid", "issue": "unknown_gpu"}])
        try:
            watts = int(params.get("watts"))
        except (TypeError, ValueError):
            raise ApiError("VALIDATION_ERROR", details=[{"field": "watts", "issue": "not_integer"}]) from None
        low, high = gpu.get("power_limit_min_w"), gpu.get("power_limit_max_w")
        if low is None or high is None or not (low <= watts <= high):
            raise ApiError("VALIDATION_ERROR", f"Power limit must be between {low} and {high} W",
                           details=[{"field": "watts", "issue": "out_of_range"}])
        return {"gpu_uuid": uuid, "watts": watts}
    if action == "reduce_all_gpus":
        try:
            percent = int(params.get("percent"))
        except (TypeError, ValueError):
            raise ApiError("VALIDATION_ERROR", details=[{"field": "percent", "issue": "not_integer"}]) from None
        if not 50 <= percent <= 100:
            raise ApiError("VALIDATION_ERROR", "Percent must be between 50 and 100",
                           details=[{"field": "percent", "issue": "out_of_range"}])
        return {"percent": percent}
    raise ApiError("VALIDATION_ERROR", details=[{"field": "action", "issue": "unknown_action"}])


async def dispatch(
    app: FastAPI,
    db: AsyncSession,
    device: Device,
    action: str,
    params: dict[str, Any],
    *,
    user_id: str,
    user_name: str,
    ip: str,
    batch_id: str | None = None,
) -> Command:
    """Sign and send a validated command; record it and audit the request."""
    settings = app.state.settings
    signer: CommandSigner = app.state.signer
    cmd_id = new_id("cmd")
    signed = signer.sign(
        command_id=cmd_id, device_id=device.id, action=action, params=params,
        ttl_seconds=settings.command_ttl_seconds,
    )
    current = now()
    cmd = Command(
        id=cmd_id,
        device_id=device.id,
        action=action,
        params=params,
        nonce=signed.body["nonce"],
        status="pending",
        requested_by=user_id,
        created_at=current,
        expires_at=current + timedelta(seconds=settings.command_ttl_seconds),
        batch_id=batch_id,
    )
    db.add(cmd)
    await audit.record(
        db, action=f"action_{action}", result="requested", actor_id=user_id, actor_name=user_name,
        device_id=device.id, target=device.name, ip=ip,
        details={"command_id": cmd_id, "params": params, "batch_id": batch_id}, commit=False,
    )
    # Commit before sending: a fast agent can answer before this coroutine resumes, and its result must find
    # the command row.
    await db.commit()
    delivered = await app.state.hub.send(device.id, signed.message())
    unfinished = (Command.id == cmd_id) & Command.finished_at.is_(None)
    if delivered:
        await db.execute(update(Command).where(unfinished, Command.status == "pending").values(status="sent", sent_at=now()))
    else:
        await db.execute(update(Command).where(unfinished).values(
            status="failed", finished_at=now(), result={"message": "Device is not connected"}))
        await audit.record(
            db, action=f"action_{action}", result="failure", actor_id=user_id, actor_name=user_name,
            device_id=device.id, target=device.name, ip=ip,
            details={"command_id": cmd_id, "reason": "not_connected"}, commit=False,
        )
    await db.commit()
    await db.refresh(cmd)
    return cmd


async def remove_simulated(app: FastAPI | None, db) -> list[str]:
    """Delete every simulated device with its energy rows, alerts and unused simulated pairing codes.

    Returns the ids removed. Connected simulator sessions are closed. Real devices are never touched.
    """
    from sqlalchemy import delete, select

    from ..models import Alert, DeviceDisk, EnergyDaily, PairingCode

    devices = (await db.scalars(select(Device).where(Device.simulated.is_(True)))).all()
    ids = [d.id for d in devices]
    if ids:
        await db.execute(delete(DeviceDisk).where(DeviceDisk.device_id.in_(ids)))
    for d in devices:
        if app is not None:
            await app.state.hub.disconnect(d.id)
            app.state.energy.forget(d.id)
        await db.delete(d)
    if ids:
        await db.execute(delete(EnergyDaily).where(EnergyDaily.device_id.in_(ids)))
        await db.execute(delete(Alert).where(Alert.device_id.in_(ids)))
    await db.execute(delete(PairingCode).where(PairingCode.simulated.is_(True), PairingCode.used_at.is_(None)))
    return ids
