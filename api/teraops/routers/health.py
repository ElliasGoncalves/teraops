"""Health endpoints (no authentication, no internal details)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from ..config import VERSION
from ..envelope import iso, utcnow

router = APIRouter(tags=["health"])


async def _health(request: Request) -> JSONResponse:
    database = "ok"
    try:
        async with request.app.state.db.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        database = "unavailable"
    status = "ok" if database == "ok" else "degraded"
    return JSONResponse(
        status_code=200 if status == "ok" else 503,
        content={"data": {"status": status, "version": VERSION, "database": database, "time": iso(utcnow())}},
    )


@router.get("/health")
async def health(request: Request):
    return await _health(request)


@router.get("/v1/health")
async def health_v1(request: Request):
    return await _health(request)
