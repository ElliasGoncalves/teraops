"""Audit log: who did what, on which device, when, and with which result."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from .envelope import iso, new_id
from .models import AuditEntry

# Keys never stored in audit details, whatever the caller passes.
_REDACT = {"password", "totp_code", "recovery_code", "token", "secret", "code", "step_up_token"}


def _clean(details: dict[str, Any] | None) -> dict[str, Any]:
    if not details:
        return {}
    return {k: ("[redacted]" if k in _REDACT else v) for k, v in details.items()}


async def record(
    db: AsyncSession,
    *,
    action: str,
    result: str,
    actor_type: str = "user",
    actor_id: str = "",
    actor_name: str = "",
    device_id: str | None = None,
    target: str = "",
    ip: str = "",
    details: dict[str, Any] | None = None,
    commit: bool = True,
) -> AuditEntry:
    entry = AuditEntry(
        id=new_id("aud"),
        actor_type=actor_type,
        actor_id=actor_id,
        actor_name=actor_name,
        action=action,
        device_id=device_id,
        target=target[:255],
        result=result,
        ip=ip,
        details=_clean(details),
    )
    db.add(entry)
    if commit:
        await db.commit()
    return entry


def to_public(entry: AuditEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "ts": iso(entry.ts),
        "actor_type": entry.actor_type,
        "actor_id": entry.actor_id,
        "actor_name": entry.actor_name,
        "action": entry.action,
        "device_id": entry.device_id,
        "target": entry.target,
        "result": entry.result,
        "ip": entry.ip,
        "details": entry.details,
    }
