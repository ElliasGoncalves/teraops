"""Read the audit log, newest first, with keyset pagination."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..deps import AuthContext, get_db, require_user
from ..envelope import ApiError, page
from ..models import AuditEntry
from ..pagination import decode_cursor, encode_cursor

router = APIRouter(prefix="/v1/audit", tags=["audit"])


@router.get("")
async def list_audit(
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=200),
    device_id: str | None = Query(default=None, max_length=40),
    action: str | None = Query(default=None, max_length=64),
    auth: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(AuditEntry)
    if device_id:
        query = query.where(AuditEntry.device_id == device_id)
    if action:
        query = query.where(AuditEntry.action == action)
    if cursor:
        try:
            ts, last_id = decode_cursor(cursor)
        except ValueError:
            raise ApiError("VALIDATION_ERROR", details=[{"field": "cursor", "issue": "invalid"}]) from None
        query = query.where(or_(AuditEntry.ts < ts, and_(AuditEntry.ts == ts, AuditEntry.id < last_id)))
    rows = (await db.scalars(query.order_by(AuditEntry.ts.desc(), AuditEntry.id.desc()).limit(limit + 1))).all()
    next_cursor = encode_cursor(rows[limit - 1].ts, rows[limit - 1].id) if len(rows) > limit else None
    return page([audit.to_public(r) for r in rows[:limit]], next_cursor)
