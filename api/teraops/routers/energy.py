"""Energy summary: power now, kWh and cost today, this month, projection, and the last 30 days."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import now
from ..deps import AuthContext, get_db, require_user
from ..envelope import ok
from ..models import Device, EnergyDaily
from ..services import devices as device_svc
from ..services import energy
from ..services.settings_store import get_section

router = APIRouter(prefix="/v1/energy", tags=["energy"])

HISTORY_DAYS = 30


def _r(value: float, digits: int = 3) -> float:
    return round(value, digits)


def build_summary(devices: list[Device], rows: list[EnergyDaily], online: dict[str, bool], rate: float,
                  currency: str, timezone: str, at: datetime) -> dict:
    period = energy.period_for(at, timezone)
    local_today = at.astimezone(ZoneInfo(timezone)).date()
    days = [(local_today - timedelta(days=i)).isoformat() for i in range(HISTORY_DAYS - 1, -1, -1)]
    per_day = dict.fromkeys(days, 0.0)
    today: dict[str, float] = {}
    month: dict[str, float] = {}
    measured: dict[str, float] = {}
    for row in rows:
        if row.day in per_day:
            per_day[row.day] += row.kwh
        if row.day == period.today:
            today[row.device_id] = today.get(row.device_id, 0.0) + row.kwh
        if row.day.startswith(period.month_prefix):
            month[row.device_id] = month.get(row.device_id, 0.0) + row.kwh
            measured[row.device_id] = measured.get(row.device_id, 0.0) + (row.seconds or 0.0)
    hours_left = energy.hours_left_in_month(at, timezone)

    items = []
    for d in devices:
        is_on = online.get(d.id, False)
        current = (d.last_metrics or {}).get("power_w") if is_on else None
        m_kwh = month.get(d.id, 0.0)
        projection = energy.project_month(m_kwh, measured.get(d.id, 0.0), hours_left)
        items.append({
            "device_id": d.id,
            "name": d.name,
            "online": is_on,
            "simulated": d.simulated,
            "power_source": d.power_source or "estimate",
            "baseline_watts": d.baseline_watts,
            "current_w": current,
            "today_kwh": _r(today.get(d.id, 0.0)),
            "today_cost": _r(today.get(d.id, 0.0) * rate, 2),
            "month_kwh": _r(m_kwh),
            "month_cost": _r(m_kwh * rate, 2),
            "measured_hours": round(measured.get(d.id, 0.0) / 3600.0, 2),
            "projection_kwh": None if projection is None else _r(projection),
            "projection_cost": None if projection is None else _r(projection * rate, 2),
        })
    items.sort(key=lambda i: (-i["month_kwh"], i["name"]))
    current_w = sum(i["current_w"] or 0 for i in items)
    today_kwh = sum(today.values())
    month_kwh = sum(month.values())
    # Fleet projection: each device's own projection, plus the energy so far of devices without enough data.
    # None while no device has an hour of data this month.
    projected = [i["projection_kwh"] for i in items if i["projection_kwh"] is not None]
    projection = None
    if projected:
        projection = sum(projected) + sum(i["month_kwh"] for i in items if i["projection_kwh"] is None)
    return {
        "currency": currency,
        "rate_per_kwh": rate,
        "timezone": timezone,
        "totals": {
            "current_w": round(current_w, 1),
            "today_kwh": _r(today_kwh),
            "today_cost": _r(today_kwh * rate, 2),
            "month_kwh": _r(month_kwh),
            "month_cost": _r(month_kwh * rate, 2),
            "projection_kwh": None if projection is None else _r(projection),
            "projection_cost": None if projection is None else _r(projection * rate, 2),
            "hours_left_in_month": round(hours_left, 2),
        },
        "devices": items,
        "days": [{"day": day, "kwh": _r(kwh), "cost": _r(kwh * rate, 2)} for day, kwh in per_day.items()],
    }


@router.get("/summary")
async def energy_summary(request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    tariff = await get_section(db, "tariff")
    general = await get_section(db, "general")
    at = now()
    local_today = at.astimezone(ZoneInfo(general.timezone)).date()
    first_day = min(local_today - timedelta(days=HISTORY_DAYS - 1), local_today.replace(day=1)).isoformat()
    devices = list((await db.scalars(select(Device))).all())
    rows = list((await db.scalars(select(EnergyDaily).where(EnergyDaily.day >= first_day))).all())
    online = {d.id: device_svc.is_online(request.app, d) for d in devices}
    return ok(build_summary(devices, rows, online, tariff.rate(), tariff.currency, general.timezone, at))
