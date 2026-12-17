"""Request dependencies: settings, database session, client address, authentication, CSRF, step-up."""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import Settings
from .db import now
from .envelope import ApiError
from .models import Session, StepUpToken, User
from .security.crypto import constant_eq, token_hash

SESSION_COOKIE = "teraops_session"
CSRF_COOKIE = "teraops_csrf"
CSRF_HEADER = "x-csrf-token"
STEP_UP_HEADER = "x-step-up-token"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Actions that need a fresh password + TOTP confirmation, valid once.
STEP_UP_ACTIONS = {
    "shutdown",
    "reboot",
    "restart_service",
    "set_power_limit",
    "reduce_all_gpus",
    "apply_security_updates",
    "remove_device",
    "remove_simulated",
    "regenerate_recovery_codes",
}


def settings_of(request: Request) -> Settings:
    return request.app.state.settings


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db.sessionmaker() as session:
        yield session


def _parse_ip(value: str):
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def client_ip(request: Request) -> str:
    """Client address, honouring X-Forwarded-For only from trusted proxies (rightmost untrusted hop)."""
    settings = settings_of(request)
    peer = request.client.host if request.client else ""
    peer_ip = _parse_ip(peer)
    trusted = settings.trusted_proxies
    if peer_ip is None or not any(peer_ip in net for net in trusted):
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [h.strip() for h in forwarded.split(",") if h.strip()]
    for hop in reversed(hops):
        hop_ip = _parse_ip(hop)
        if hop_ip is None:
            return peer
        if not any(hop_ip in net for net in trusted):
            return hop
    return hops[0] if hops else peer


def check_origin(request: Request) -> None:
    """Reject cross-site requests: when Origin is present it must be this site or PUBLIC_BASE_URL."""
    origin = request.headers.get("origin")
    if not origin or request.method not in UNSAFE_METHODS:
        return
    settings = settings_of(request)
    allowed = {_origin_of(settings.public_base_url)}
    host = request.headers.get("host")
    if host:
        allowed.add(f"http://{host}")
        allowed.add(f"https://{host}")
    forwarded_host = request.headers.get("x-forwarded-host")
    if forwarded_host:
        allowed.add(f"https://{forwarded_host}")
        allowed.add(f"http://{forwarded_host}")
    if origin.rstrip("/") not in allowed:
        raise ApiError("FORBIDDEN", "Cross-origin request refused")


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def csrf_value(settings: Settings, session_token: str) -> str:
    return token_hash(settings.secret_key, session_token, "csrf")


@dataclass
class AuthContext:
    user: User
    session: Session
    ip: str


async def require_user(request: Request, db: AsyncSession = Depends(get_db)) -> AuthContext:
    settings = settings_of(request)
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise ApiError("UNAUTHENTICATED")
    session = await db.scalar(
        select(Session).where(Session.token_hash == token_hash(settings.secret_key, token, "session"))
    )
    current = now()
    if (
        session is None
        or session.revoked_at is not None
        or session.expires_at <= current
        or session.last_seen_at + timedelta(hours=settings.session_idle_hours) <= current
    ):
        raise ApiError("UNAUTHENTICATED", "Session expired, sign in again")
    user = await db.get(User, session.user_id)
    if user is None or user.disabled:
        raise ApiError("UNAUTHENTICATED")
    if request.method in UNSAFE_METHODS:
        check_origin(request)
        header = request.headers.get(CSRF_HEADER, "")
        if not header or not constant_eq(header, csrf_value(settings, token)):
            raise ApiError("CSRF_FAILED")
    if current - session.last_seen_at > timedelta(seconds=60):
        session.last_seen_at = current
        await db.commit()
    return AuthContext(user=user, session=session, ip=client_ip(request))


async def consume_step_up(
    request: Request, db: AsyncSession, auth: AuthContext, action: str, target: str = ""
) -> None:
    """Validate and burn the single-use step-up token for this action and target."""
    if action not in STEP_UP_ACTIONS:  # pragma: no cover - programming error
        raise ValueError(f"unknown step-up action {action}")
    settings = settings_of(request)
    token = request.headers.get(STEP_UP_HEADER, "")
    if not token:
        raise ApiError("STEP_UP_REQUIRED")
    row = await db.scalar(
        select(StepUpToken).where(StepUpToken.token_hash == token_hash(settings.secret_key, token, "step_up"))
    )
    if (
        row is None
        or row.used_at is not None
        or row.expires_at <= now()
        or row.user_id != auth.user.id
        or row.session_id != auth.session.id
        or row.action != action
        or row.target != target
    ):
        raise ApiError("STEP_UP_REQUIRED", "Step-up confirmation is missing, expired, used or for another action")
    row.used_at = now()
    await db.flush()
