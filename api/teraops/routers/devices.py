"""Devices: pairing codes, list and detail, edit, remove, actions, commands and history."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..db import now
from ..deps import AuthContext, consume_step_up, get_db, require_user, settings_of
from ..envelope import ApiError, iso, new_id, ok, page
from ..models import Alert, Command, Device, DeviceDisk, PairingCode
from ..schemas import DEVICE_TYPES, KNOWN_ACTIONS
from ..security.crypto import token_hash
from ..services import devices as svc
from ..services import disks as disk_svc
from ..services import settings_store
from ..services.prom import GPU_ACTIVITY_WINDOW, device_history, gpu_max_utilization

router = APIRouter(prefix="/v1", tags=["devices"])

PAIRING_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
TAG_PATTERN = r"^[a-z0-9][a-z0-9-]{0,23}$"


def new_pairing_code() -> str:
    raw = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_pairing_code(code: str) -> str:
    raw = (code or "").strip().upper().replace("-", "").replace(" ", "")
    return f"{raw[:4]}-{raw[4:]}" if len(raw) == 8 else raw


def install_commands(server: str, code: str) -> dict[str, str]:
    return {
        "linux": (
            "sudo install -m 0755 teraops-agent-linux-amd64 /usr/local/bin/teraops-agent\n"
            f"sudo teraops-agent pair --server {server} --code {code} --config /etc/teraops/agent.yaml\n"
            "sudo install -m 0644 teraops-agent.service /etc/systemd/system/teraops-agent.service\n"
            "sudo systemctl daemon-reload && sudo systemctl enable --now teraops-agent"
        ),
        "windows": (
            "New-Item -ItemType Directory -Force C:\\ProgramData\\TeraOps | Out-Null\n"
            f".\\teraops-agent.exe pair --server {server} --code {code} --config C:\\ProgramData\\TeraOps\\agent.yaml\n"
            ".\\teraops-agent.exe run --config C:\\ProgramData\\TeraOps\\agent.yaml"
        ),
    }


async def get_device(db: AsyncSession, device_id: str) -> Device:
    device = await db.get(Device, device_id)
    if device is None:
        raise ApiError("RESOURCE_NOT_FOUND")
    return device


async def alert_counts(db: AsyncSession) -> dict[str, int]:
    rows = await db.execute(
        select(Alert.device_id, func.count()).where(Alert.status == "firing").group_by(Alert.device_id)
    )
    return {device_id: count for device_id, count in rows.all() if device_id}


# --- Pairing codes ---


class PairingCodeIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    device_type: str = Field(default="server", pattern="^(server|desktop|notebook)$")


async def create_pairing(
    db: AsyncSession, settings, name: str, device_type: str, created_by: str, simulated: bool = False
) -> tuple[PairingCode, str]:
    code = new_pairing_code()
    row = PairingCode(
        id=new_id("pair"),
        code_hash=token_hash(settings.secret_key, code, "pairing"),
        name=name.strip(),
        device_type=device_type,
        simulated=simulated,
        created_by=created_by,
        expires_at=now() + timedelta(seconds=settings.pairing_code_ttl_seconds),
    )
    db.add(row)
    return row, code


@router.post("/devices/pairing-codes")
async def create_pairing_code(
    body: PairingCodeIn, request: Request, auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    settings = settings_of(request)
    row, code = await create_pairing(db, settings, body.name, body.device_type, auth.user.id)
    await audit.record(db, action="pairing_code_created", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, ip=auth.ip, target=body.name, commit=False)
    await db.commit()
    return ok({
        "id": row.id,
        "code": code,
        "name": row.name,
        "device_type": row.device_type,
        "expires_at": iso(row.expires_at),
        "server_url": settings.agent_api_url,
        "install": install_commands(settings.agent_api_url, code),
    }, status_code=201)


@router.get("/devices/pairing-codes/{pairing_id}")
async def pairing_code_status(
    pairing_id: str, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    row = await db.get(PairingCode, pairing_id)
    if row is None:
        raise ApiError("RESOURCE_NOT_FOUND")
    return ok({"id": row.id, "name": row.name, "expires_at": iso(row.expires_at), "used_at": iso(row.used_at),
               "device_id": row.device_id})


# --- Devices ---


@router.get("/devices")
async def list_devices(request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    devices = (await db.scalars(select(Device).order_by(Device.name))).all()
    counts = await alert_counts(db)
    thresholds = await settings_store.get_section(db, "thresholds")
    return page([svc.to_public(request.app, d, counts.get(d.id, 0), thresholds=thresholds) for d in devices])


@router.get("/devices/{device_id}")
async def device_detail(
    device_id: str, request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    device = await get_device(db, device_id)
    counts = await alert_counts(db)
    thresholds = await settings_store.get_section(db, "thresholds")
    out = svc.to_public(request.app, device, counts.get(device.id, 0), detail=True, thresholds=thresholds)
    out["disks"] = await device_disks(db, device)
    return ok(out)


async def device_disks(db: AsyncSession, device: Device) -> list[dict]:
    """Disk cards, with temperature levels from the thresholds saved in Settings (D-63)."""
    rows = (await db.scalars(select(DeviceDisk).where(DeviceDisk.device_id == device.id))).all()
    thresholds = await settings_store.get_section(db, "thresholds")
    return disk_svc.public(device, list(rows), thresholds)


@router.get("/devices/{device_id}/disks")
async def device_disks_live(
    device_id: str, request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    """Disk cards plus the live top disk users, for the Disks section's own refresh."""
    device = await get_device(db, device_id)
    m = device.last_metrics or {}
    return ok({
        "disks": await device_disks(db, device),
        "top": m.get("disk_top") or [],
        "monitor": m.get("disk_monitor"),
        "received_at": m.get("received_at"),
        "online": svc.is_online(request.app, device),
    })


class DevicePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    device_type: str | None = Field(default=None, pattern="^(server|desktop|notebook|rig)$")
    tags: list[str] | None = Field(default=None, max_length=16)
    baseline_watts: float | None = Field(default=None, ge=0, le=5000)
    power_source: str | None = Field(default=None, pattern="^(estimate|smart_plug)$")
    # Smart plug settings. Only `mock_watts` is used until a real plug driver exists (see docs/roadmap.md).
    power_source_config: dict[str, float | str | None] | None = Field(default=None, max_length=8)
    # Service label per GPU UUID ("Tributune worker 1"); "" or null removes it. Merged with existing labels.
    gpu_labels: dict[str, str | None] | None = Field(default=None, max_length=32)


@router.patch("/devices/{device_id}")
async def update_device(
    device_id: str, body: DevicePatch, request: Request, auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    import re

    device = await get_device(db, device_id)
    changes: dict[str, Any] = {}
    if body.tags is not None:
        tags = sorted({t.strip().lower() for t in body.tags})
        if any(not re.match(TAG_PATTERN, t) for t in tags):
            raise ApiError("VALIDATION_ERROR", details=[{"field": "tags", "issue": "invalid_tag"}])
        changes["tags"] = tags
    if body.power_source_config is not None:
        config = body.power_source_config
        mock = config.get("mock_watts")
        if mock is not None and (not isinstance(mock, (int, float)) or not 0 <= mock <= 10000):
            raise ApiError("VALIDATION_ERROR", details=[{"field": "power_source_config.mock_watts", "issue": "out_of_range"}])
        if any(not isinstance(v, (int, float, type(None))) and len(str(v)) > 128 for v in config.values()):
            raise ApiError("VALIDATION_ERROR", details=[{"field": "power_source_config", "issue": "too_long"}])
        changes["power_source_config"] = config
    if body.gpu_labels is not None:
        changes["gpu_labels"] = svc.merge_gpu_labels(device, body.gpu_labels)
    for field in ("name", "device_type", "baseline_watts", "power_source"):
        value = getattr(body, field)
        if value is not None:
            changes[field] = value.strip() if isinstance(value, str) else value
    for field, value in changes.items():
        setattr(device, field, value)
    await audit.record(db, action="device_update", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, device_id=device.id, target=device.name, ip=auth.ip,
                       details=changes, commit=False)
    await db.commit()
    thresholds = await settings_store.get_section(db, "thresholds")
    return ok(svc.to_public(request.app, device, detail=True, thresholds=thresholds))


@router.delete("/devices/simulated")
async def remove_simulated_devices(
    request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    await consume_step_up(request, db, auth, "remove_simulated", "fleet")
    ids = await svc.remove_simulated(request.app, db)
    await audit.record(db, action="remove_simulated", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, target="fleet", ip=auth.ip,
                       details={"removed": len(ids)}, commit=False)
    await db.commit()
    return ok({"removed": len(ids)})


@router.delete("/devices/{device_id}")
async def remove_device(
    device_id: str, request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    device = await get_device(db, device_id)
    await consume_step_up(request, db, auth, "remove_device", device.id)
    await request.app.state.hub.disconnect(device.id)
    name = device.name
    await db.execute(delete(DeviceDisk).where(DeviceDisk.device_id == device.id))
    await db.delete(device)
    await audit.record(db, action="device_remove", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, device_id=device_id, target=name, ip=auth.ip, commit=False)
    await db.commit()
    return ok({"id": device_id, "removed": True})


# --- Actions and commands ---


class ActionIn(BaseModel):
    action: str = Field(max_length=40)
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/devices/{device_id}/actions")
async def request_action(
    device_id: str, body: ActionIn, request: Request, auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    if body.action not in KNOWN_ACTIONS:
        raise ApiError("VALIDATION_ERROR", details=[{"field": "action", "issue": "unknown_action"}])
    device = await get_device(db, device_id)
    await consume_step_up(request, db, auth, body.action, device.id)
    try:
        params = svc.validate_action(device, body.action, body.params)
        if not svc.is_online(request.app, device):
            raise ApiError("CONFLICT", "Device is offline")
    except ApiError as err:
        await audit.record(db, action=f"action_{body.action}", result="denied", actor_id=auth.user.id,
                           actor_name=auth.user.username, device_id=device.id, target=device.name, ip=auth.ip,
                           details={"reason": err.message, "params": body.params})
        raise
    cmd = await svc.dispatch(request.app, db, device, body.action, params, user_id=auth.user.id,
                             user_name=auth.user.username, ip=auth.ip)
    return ok(svc.command_public(cmd), status_code=202)


class FleetReduceIn(BaseModel):
    percent: int = Field(ge=50, le=100)


@router.post("/actions/reduce-all-gpus")
async def fleet_reduce_gpus(
    body: FleetReduceIn, request: Request, auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Peak-demand helper: reduce every GPU on every online device that allows it."""
    await consume_step_up(request, db, auth, "reduce_all_gpus", "fleet")
    batch_id = new_id("bat")
    results = []
    for device in (await db.scalars(select(Device).order_by(Device.name))).all():
        allowed = "reduce_all_gpus" in ((device.capabilities or {}).get("actions") or [])
        has_gpus = bool((device.last_metrics or {}).get("gpus"))
        if not (allowed and has_gpus and svc.is_online(request.app, device)):
            continue
        cmd = await svc.dispatch(request.app, db, device, "reduce_all_gpus", {"percent": body.percent},
                                 user_id=auth.user.id, user_name=auth.user.username, ip=auth.ip, batch_id=batch_id)
        results.append(svc.command_public(cmd))
    return ok({"batch_id": batch_id, "commands": results}, status_code=202)


@router.post("/devices/{device_id}/refresh-report")
async def refresh_report(
    device_id: str, request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    device = await get_device(db, device_id)
    sent = await request.app.state.hub.send(device.id, {"type": "request_report"})
    if not sent:
        raise ApiError("CONFLICT", "Device is offline")
    return ok({"requested": True}, status_code=202)


@router.get("/devices/{device_id}/commands")
async def device_commands(
    device_id: str, limit: int = Query(default=20, ge=1, le=100), auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    await get_device(db, device_id)
    rows = (
        await db.scalars(
            select(Command).where(Command.device_id == device_id).order_by(Command.created_at.desc()).limit(limit)
        )
    ).all()
    return page([svc.command_public(c) for c in rows])


@router.get("/commands/{command_id}")
async def command_detail(command_id: str, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    cmd = await db.get(Command, command_id)
    if cmd is None:
        raise ApiError("RESOURCE_NOT_FOUND")
    return ok(svc.command_public(cmd))


# --- History ---


@router.get("/devices/{device_id}/history")
async def history(
    device_id: str,
    request: Request,
    metric: str = Query(max_length=32),
    range: str = Query(default="24h", max_length=4),  # noqa: A002 - public query name
    disk: str | None = Query(default=None, max_length=24),
    auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    await get_device(db, device_id)
    return ok(await device_history(request.app.state.prom, device_id, metric, range, disk))


@router.get("/devices/{device_id}/gpu-activity")
async def gpu_activity(
    device_id: str, request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    """Which GPUs worked in the last minute, for the warnings before updates, reboot and shutdown (D-66).

    Busy means utilization above 5 % at any sample in the last minute. When the metrics store cannot answer,
    or has no sample for a GPU yet, the latest reported utilization decides and `source` says so.
    """
    device = await get_device(db, device_id)
    thresholds = await settings_store.get_section(db, "thresholds")
    gpus = svc.gpu_states(device, thresholds)
    try:
        history = await gpu_max_utilization(request.app.state.prom, device.id)
    except ApiError:
        history = {}
    out = []
    for g in gpus:
        peak = history.get(g["uuid"])
        util = peak if peak is not None else g["utilization_percent"]
        out.append({**g, "max_utilization_percent": peak,
                    "busy": util is not None and util > svc.GPU_BUSY_PERCENT})
    source = "history" if gpus and all(g["uuid"] in history for g in gpus) else "live" if not history else "mixed"
    return ok({"window_seconds": GPU_ACTIVITY_WINDOW, "busy_above_percent": svc.GPU_BUSY_PERCENT,
               "source": source, "gpus": out})


__all__ = ["router", "create_pairing", "normalize_pairing_code", "DEVICE_TYPES"]
