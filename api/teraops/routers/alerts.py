"""Alerts: the Alertmanager webhook, the alert list, acknowledgement and Web Push subscriptions."""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..db import now
from ..deps import AuthContext, get_db, require_user, settings_of
from ..envelope import ApiError, new_id, ok, page
from ..models import Alert, PushSubscription
from ..pagination import decode_cursor, encode_cursor
from ..security.crypto import constant_eq
from ..services import alerts as svc

router = APIRouter(prefix="/v1", tags=["alerts"])

MAX_WEBHOOK_BYTES = 1024 * 1024


@router.post("/alerts/webhook")
async def alertmanager_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    expected = settings_of(request).alertmanager_webhook_token
    header = request.headers.get("authorization", "")
    supplied = header[7:] if header.lower().startswith("bearer ") else ""
    if not expected or not supplied or not constant_eq(supplied, expected):
        raise ApiError("UNAUTHENTICATED")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise ApiError("PAYLOAD_TOO_LARGE")
    try:
        payload = json.loads(body)
    except ValueError:
        raise ApiError("VALIDATION_ERROR", details=[{"field": "body", "issue": "invalid_json"}]) from None
    if not isinstance(payload, dict):
        raise ApiError("VALIDATION_ERROR", details=[{"field": "body", "issue": "not_an_object"}])
    fired, resolved = await svc.ingest(db, payload)
    pushed = await svc.notify(db, request.app.state.push, fired, resolved)
    return ok({"fired": len(fired), "resolved": len(resolved), "pushed": pushed})


@router.get("/alerts")
async def list_alerts(
    status: str = Query(default="firing", pattern="^(firing|resolved|all)$"),
    device_id: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=200),
    auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Alert)
    if status != "all":
        query = query.where(Alert.status == status)
    if device_id:
        query = query.where(Alert.device_id == device_id)
    if cursor:
        try:
            ts, last_id = decode_cursor(cursor)
        except ValueError:
            raise ApiError("VALIDATION_ERROR", details=[{"field": "cursor", "issue": "invalid"}]) from None
        query = query.where(or_(Alert.starts_at < ts, and_(Alert.starts_at == ts, Alert.id < last_id)))
    rows = (await db.scalars(query.order_by(Alert.starts_at.desc(), Alert.id.desc()).limit(limit + 1))).all()
    next_cursor = encode_cursor(rows[limit - 1].starts_at, rows[limit - 1].id) if len(rows) > limit else None
    names = await svc.device_names(db, {r.device_id or "" for r in rows})
    return page([svc.to_public(r, names) for r in rows[:limit]], next_cursor)


@router.get("/alerts/summary")
async def alerts_summary(auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    rows = await db.execute(
        select(Alert.severity, func.count()).where(Alert.status == "firing").group_by(Alert.severity)
    )
    by_severity = {s: 0 for s in sorted(svc.SEVERITIES)}
    by_severity.update(dict(rows.all()))
    unacked = await db.scalar(
        select(func.count()).select_from(Alert).where(Alert.status == "firing", Alert.acknowledged_at.is_(None))
    )
    return ok({"firing": sum(by_severity.values()), "unacknowledged": unacked or 0, "by_severity": by_severity})


@router.post("/alerts/{alert_id}/ack")
async def acknowledge_alert(alert_id: str, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    alert = await db.get(Alert, alert_id)
    if alert is None:
        raise ApiError("RESOURCE_NOT_FOUND")
    if alert.acknowledged_at is None:
        alert.acknowledged_at = now()
        await audit.record(db, action="alert_acknowledged", result="success", actor_id=auth.user.id,
                           actor_name=auth.user.username, ip=auth.ip, device_id=alert.device_id,
                           target=alert.alertname, commit=False)
        await db.commit()
    names = await svc.device_names(db, {alert.device_id or ""})
    return ok(svc.to_public(alert, names))


# --- Web Push subscriptions ---


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=20, max_length=255)
    auth: str = Field(min_length=8, max_length=255)


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2048, pattern="^https://")
    keys: PushKeys


class PushRemoveIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode()).hexdigest()


@router.get("/push/public-key")
async def push_public_key(request: Request, auth: AuthContext = Depends(require_user)):
    sender = request.app.state.push
    return ok({"enabled": sender.enabled, "public_key": sender.public_key})


@router.post("/push/subscriptions")
async def add_push_subscription(
    body: PushSubscriptionIn, request: Request, auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    digest = endpoint_hash(body.endpoint)
    sub = await db.scalar(select(PushSubscription).where(PushSubscription.endpoint_hash == digest))
    created = sub is None
    if sub is None:
        sub = PushSubscription(id=new_id("psh"), endpoint=body.endpoint, endpoint_hash=digest)
        db.add(sub)
    sub.user_id = auth.user.id
    sub.p256dh = body.keys.p256dh
    sub.auth = body.keys.auth
    sub.user_agent = request.headers.get("user-agent", "")[:255]
    if created:
        await audit.record(db, action="push_subscribed", result="success", actor_id=auth.user.id,
                           actor_name=auth.user.username, ip=auth.ip, commit=False)
    await db.commit()
    return ok({"id": sub.id, "created": created}, status_code=201 if created else 200)


@router.post("/push/subscriptions/remove")
async def remove_push_subscription(
    body: PushRemoveIn, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    sub = await db.scalar(select(PushSubscription).where(PushSubscription.endpoint_hash == endpoint_hash(body.endpoint)))
    if sub is not None:
        await db.delete(sub)
        await audit.record(db, action="push_unsubscribed", result="success", actor_id=auth.user.id,
                           actor_name=auth.user.username, ip=auth.ip, commit=False)
        await db.commit()
    return ok({"removed": sub is not None})


@router.post("/push/test")
async def push_test(request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    sender = request.app.state.push
    if not sender.enabled:
        raise ApiError("SERVICE_UNAVAILABLE", message="Push is not configured (VAPID_PRIVATE_KEY missing)")
    sent = await svc.broadcast(db, sender, [{
        "title": "TeraOps test notification",
        "body": "Push notifications work on this device.",
        "tag": "teraops-test",
        "url": "/settings",
    }])
    return ok({"sent": sent})
