"""Application settings: tariff, alert thresholds, timezone, and read-only integration status."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..deps import AuthContext, get_db, require_user, settings_of
from ..envelope import ApiError, iso, ok
from ..models import Device, PushSubscription
from ..services import settings_store

router = APIRouter(prefix="/v1/settings", tags=["settings"])


def hiveos_status(request: Request) -> dict[str, Any]:
    poller = getattr(request.app.state, "hiveos", None)
    if poller is None:
        return {"mode": "disabled", "configured": False, "last_poll_at": None, "last_error": None, "rigs": 0}
    return {
        "mode": poller.mode,
        "configured": poller.configured,
        "last_poll_at": iso(poller.last_poll_at),
        "last_error": poller.last_error,
        "rigs": poller.rig_count,
    }


@router.get("")
async def get_settings(request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    sections = {name: (await settings_store.get_section(db, name)).model_dump() for name in settings_store.SECTIONS}
    subs = await db.scalar(select(func.count()).select_from(PushSubscription))
    simulated = await db.scalar(select(func.count()).select_from(Device).where(Device.simulated.is_(True)))
    return ok({
        **sections,
        "hiveos": hiveos_status(request),
        "push": {"enabled": request.app.state.push.enabled, "subscriptions": subs or 0},
        "simulator": {"enabled": settings_of(request).simulator_enabled, "devices": simulated or 0},
    })


@router.patch("/{section}")
async def update_settings(
    section: str, request: Request, values: dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db),
):
    if section not in settings_store.SECTIONS:
        raise ApiError("RESOURCE_NOT_FOUND")
    model = settings_store.SECTIONS[section]
    unknown = sorted(set(values) - set(model.model_fields))
    if unknown:
        raise ApiError("VALIDATION_ERROR", details=[{"field": k, "issue": "unknown_field"} for k in unknown])
    before = (await settings_store.get_section(db, section)).model_dump()
    try:
        updated = await settings_store.set_section(db, section, values)
    except ValidationError as exc:
        details = [{"field": ".".join(str(p) for p in e["loc"]) or section, "issue": e["type"]} for e in exc.errors()]
        raise ApiError("VALIDATION_ERROR", details=details) from None
    after = updated.model_dump()
    changed = {k: {"from": before.get(k), "to": v} for k, v in after.items() if before.get(k) != v}
    await audit.record(db, action="settings_update", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, ip=auth.ip, target=section, details=changed, commit=False)
    await db.commit()
    if section == "general":
        request.app.state.energy.timezone = after["timezone"]
    return ok(after)
