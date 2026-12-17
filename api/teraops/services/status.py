"""Periodic status tick: device up/down, alert thresholds, update metrics and stale commands."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy import select, update

from ..db import now
from ..models import Command, Device
from . import devices as device_svc
from . import settings_store
from .remote_write import Series

log = logging.getLogger("teraops.status")
TICK_SECONDS = 15
COMMAND_RESULT_TIMEOUT = timedelta(minutes=30)


def _age_seconds(iso_text: str | None, reference) -> float:
    from datetime import datetime

    if not iso_text:
        return 0.0
    try:
        ts = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return max(0.0, (reference - ts).total_seconds())


async def tick(app: FastAPI) -> list[Series]:
    current = now()
    ts_ms = int(current.timestamp() * 1000)
    series: list[Series] = []
    async with app.state.db.sessionmaker() as db:
        devices = (await db.scalars(select(Device))).all()
        for d in devices:
            up = device_svc.is_online(app, d)
            series.append(Series("teraops_device_up", {"device_id": d.id, "device_type": d.device_type},
                                 1.0 if up else 0.0, ts_ms))
            updates = d.updates or {}
            for category, count in (updates.get("counts") or {}).items():
                series.append(Series("teraops_updates_pending", {"device_id": d.id, "category": category},
                                     float(count), ts_ms))
            if updates:
                security = [i for i in updates.get("items", []) if i.get("category") == "security" and not i.get("held")]
                oldest = max((_age_seconds(i.get("first_seen"), current) for i in security), default=0.0)
                series.append(Series("teraops_updates_security_oldest_age_seconds", {"device_id": d.id}, oldest, ts_ms))
        thresholds = await settings_store.get_section(db, "thresholds")
        for name, value in thresholds.model_dump().items():
            series.append(Series("teraops_alert_threshold", {"name": name}, float(value), ts_ms))
        general = await settings_store.get_section(db, "general")
        app.state.energy.timezone = general.timezone
        await db.execute(
            update(Command)
            .where(Command.status == "sent", Command.sent_at < current - COMMAND_RESULT_TIMEOUT)
            .values(status="no_result", finished_at=current)
        )
        await db.commit()
    await app.state.writer.write(series)
    return series


async def run(app: FastAPI) -> None:
    while True:
        try:
            await tick(app)
        except Exception:
            log.exception("status tick failed")
        await asyncio.sleep(TICK_SECONDS)
