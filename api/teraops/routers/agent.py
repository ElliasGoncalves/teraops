"""Agent endpoints: pairing (exchange a code for a device token) and the WebSocket channel."""

from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..db import now
from ..deps import client_ip, get_db, settings_of
from ..envelope import ApiError, new_id, ok
from ..models import Command, Device, PairingCode
from ..schemas import HelloMessage, MetricsSample, ReportData, ResultMessage
from ..security import ratelimit
from ..security.crypto import new_token, token_hash
from ..services import disks as disk_svc
from ..services import energy, ingest
from .devices import normalize_pairing_code

log = logging.getLogger("teraops.agent")
router = APIRouter(prefix="/v1/agent", tags=["agent"])

MAX_MESSAGE_BYTES = 512 * 1024
METRICS_INTERVAL = 15
REPORT_INTERVAL = 6 * 3600


class PairIn(BaseModel):
    code: str = Field(min_length=8, max_length=16)
    hostname: str = Field(default="", max_length=128)
    os: str = Field(default="", pattern="^(linux|windows|)$")
    agent_version: str = Field(default="", max_length=32)


@router.post("/pair")
async def pair(body: PairIn, request: Request, db: AsyncSession = Depends(get_db)):
    settings = settings_of(request)
    ip = client_ip(request)
    ratelimit.pairing_ip.check(ip)
    ratelimit.pairing_ip.hit(ip)
    code = normalize_pairing_code(body.code)
    row = await db.scalar(
        select(PairingCode).where(PairingCode.code_hash == token_hash(settings.secret_key, code, "pairing"))
    )
    if row is None or row.used_at is not None or row.expires_at <= now():
        await audit.record(db, action="device_pair", result="failure", actor_type="device", ip=ip,
                           target=body.hostname, details={"reason": "invalid_or_expired_code"})
        raise ApiError("UNAUTHENTICATED", "Pairing code is invalid, used or expired")
    token = new_token(32)
    device = Device(
        id=new_id("dev"),
        name=row.name,
        device_type=row.device_type,
        os=body.os,
        hostname=body.hostname,
        simulated=row.simulated,
        source="agent",
        token_hash=token_hash(settings.secret_key, token, "device"),
        agent_version=body.agent_version,
        baseline_watts=energy.DEFAULT_BASELINE_WATTS.get(row.device_type, 50.0),
        capabilities={"actions": [], "services": [], "dry_run": True},
    )
    db.add(device)
    row.used_at = now()
    row.device_id = device.id
    await audit.record(db, action="device_pair", result="success", actor_type="device", actor_id=device.id,
                       actor_name=device.name, device_id=device.id, target=body.hostname, ip=ip,
                       details={"os": body.os, "agent_version": body.agent_version, "simulated": row.simulated},
                       commit=False)
    await db.commit()
    return ok({
        "device_id": device.id,
        "device_token": token,
        "server_public_key": request.app.state.signer.public_key,
        "ws_path": "/v1/agent/ws",
        "metrics_interval_seconds": METRICS_INTERVAL,
        "report_interval_seconds": REPORT_INTERVAL,
    }, status_code=201)


async def _authenticate(ws: WebSocket) -> Device | None:
    settings = ws.app.state.settings
    header = ws.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    token = header[7:].strip()
    async with ws.app.state.db.sessionmaker() as db:
        return await db.scalar(select(Device).where(Device.token_hash == token_hash(settings.secret_key, token, "device")))


@router.websocket("/ws")
async def agent_ws(ws: WebSocket):
    device = await _authenticate(ws)
    if device is None:
        await ws.close(code=4401)
        return
    app = ws.app
    hub = app.state.hub
    await ws.accept()
    previous = hub.register(device.id, ws)
    if previous is not None:
        try:
            await previous.close(code=4409, reason="replaced")
        except Exception:
            pass
    await ws.send_text(json.dumps({"type": "welcome", "device_id": device.id, "server_time": int(time.time())}))
    try:
        while True:
            text = await ws.receive_text()
            if len(text) > MAX_MESSAGE_BYTES:
                await ws.close(code=1009)
                break
            try:
                await handle_message(app, device.id, json.loads(text))
            except (ValueError, ValidationError) as exc:
                log.info("invalid agent message from %s: %s", device.id, type(exc).__name__)
                await ws.send_text(json.dumps({"type": "error", "message": "invalid message"}))
            except DeviceGone:
                await ws.close(code=4403, reason="removed")
                break
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister(device.id, ws)


class DeviceGone(Exception):
    pass


async def handle_message(app, device_id: str, msg: dict) -> None:
    kind = msg.get("type") if isinstance(msg, dict) else None
    async with app.state.db.sessionmaker() as db:
        device = await db.get(Device, device_id)
        if device is None:
            raise DeviceGone()
        received = now()
        if kind == "hello":
            hello = HelloMessage.model_validate(msg)
            device.agent_version = hello.agent_version or device.agent_version
            device.os = hello.os or device.os
            device.hostname = hello.hostname or device.hostname
            device.capabilities = hello.capabilities.model_dump()
            device.last_seen_at = received
            await db.commit()
        elif kind == "metrics":
            sample = MetricsSample.model_validate(msg.get("data") or {})
            _, power = ingest.apply_metrics(device, sample, received)
            await app.state.energy.accumulate(db, device, power, received)
            disk_rows = await disk_svc.sync_rows(db, device, sample, received)
            await db.commit()
            ts_ms = int(received.timestamp() * 1000)
            series = ingest.sample_to_series(device.id, sample, power, ts_ms)
            series += disk_svc.series(device.id, sample, disk_rows, received, ts_ms)
            await app.state.writer.write(series)
        elif kind == "report":
            report = ReportData.model_validate(msg.get("data") or {})
            if report.inventory:
                device.inventory = report.inventory
            if report.updates is not None:
                device.updates = ingest.merge_updates(device.updates, report.updates, received)
            device.last_seen_at = received
            await db.commit()
        elif kind == "result":
            await handle_result(db, device, ResultMessage.model_validate(msg))
        elif kind == "ping":
            device.last_seen_at = received
            await db.commit()
        else:
            raise ValueError("unknown message type")


def _audit_commands(details: dict) -> dict:
    """The exact command lines (with their environment) for the audit entry; the message may be shortened."""
    commands = details.get("commands")
    if not isinstance(commands, list) or not all(isinstance(c, str) for c in commands):
        return {}
    return {"commands": [c[:4000] for c in commands[:20]]}


async def handle_result(db: AsyncSession, device: Device, result: ResultMessage) -> None:
    cmd = await db.get(Command, result.command_id)
    if cmd is None or cmd.device_id != device.id or cmd.finished_at is not None:
        return
    cmd.finished_at = now()
    cmd.dry_run = result.dry_run
    cmd.status = "dry_run" if (result.dry_run and result.status == "succeeded") else result.status
    cmd.result = {"message": result.message, "details": result.details}
    audit_result = {"succeeded": "success", "failed": "failure", "rejected": "denied"}[result.status]
    if cmd.status == "dry_run":
        audit_result = "dry_run"
    await audit.record(db, action=f"action_{cmd.action}_result", result=audit_result, actor_type="device",
                       actor_id=device.id, actor_name=device.name, device_id=device.id, target=device.name,
                       details={"command_id": cmd.id, "message": result.message, "dry_run": result.dry_run,
                                **_audit_commands(result.details)},
                       commit=False)
    await db.commit()
