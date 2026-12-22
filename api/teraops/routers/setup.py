"""First-run setup: create the admin account and enrol TOTP. Only while no confirmed admin exists, only locally.

/start stores the admin as pending (TOTP not confirmed yet, D-62) with a 30-minute enrolment window; /complete
confirms the first code and opens the account. If the enrolment is interrupted or expires, /restart-enrolment
replaces the pending account with a new secret, under the same local-only rules (D-12).
"""

from __future__ import annotations

import ipaddress
import json
from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..db import now
from ..deps import check_origin, client_ip, get_db, settings_of
from ..envelope import ApiError, iso, new_id, ok
from ..models import User
from ..security import crypto, ratelimit
from ..services import settings_store
from .auth import create_session, replace_recovery_codes, set_session_cookies, user_public

router = APIRouter(prefix="/v1/setup", tags=["setup"])

LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "[::1]", "::1"}
ENROLMENT_TTL = 1800  # 30 minutes to scan the QR code and confirm the first code
USERNAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{2,31}$"


def is_local_request(request: Request) -> bool:
    """True when the request comes from the machine running the stack (see docs/decisions.md D-12)."""
    settings = settings_of(request)
    if request.headers.get("cf-connecting-ip") or request.headers.get("tailscale-user-login"):
        return False
    host = (request.headers.get("host") or "").lower()
    hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    if hostname not in LOCAL_HOSTNAMES:
        return False
    try:
        ip = ipaddress.ip_address(client_ip(request))
    except ValueError:
        return False
    return any(ip in net for net in settings.setup_networks)


async def user_count(db: AsyncSession) -> int:
    return await db.scalar(select(func.count()).select_from(User)) or 0


async def confirmed_count(db: AsyncSession) -> int:
    """Accounts that finished setup. Setup stays open (locally) until there is one."""
    return await db.scalar(
        select(func.count()).select_from(User).where(User.totp_confirmed_at.is_not(None))
    ) or 0


async def pending_admin(db: AsyncSession) -> User | None:
    """The account created by /start whose TOTP was never confirmed, if any."""
    return await db.scalar(select(User).where(User.totp_confirmed_at.is_(None)).order_by(User.created_at).limit(1))


class StartIn(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    password: str = Field(min_length=1, max_length=256)


class CompleteIn(BaseModel):
    enrolment_token: str = Field(min_length=10, max_length=2048)
    totp_code: str = Field(min_length=6, max_length=12)
    # The browser's IANA time zone, stored as the energy timezone. Invalid or missing falls back to UTC.
    timezone: str | None = Field(default=None, max_length=64)


async def _guard(request: Request, db: AsyncSession) -> None:
    check_origin(request)
    if not is_local_request(request):
        raise ApiError("FORBIDDEN", "Setup is only available from the machine running TeraOps")
    if await confirmed_count(db) > 0:
        raise ApiError("CONFLICT", "Setup is already complete")


def _expired(user: User) -> bool:
    return user.enrolment_expires_at is None or user.enrolment_expires_at <= now()


@router.get("/status")
async def status(request: Request, db: AsyncSession = Depends(get_db)):
    setup_required = await confirmed_count(db) == 0
    pending = await pending_admin(db) if setup_required else None
    return ok({
        "setup_required": setup_required,
        "allowed_here": is_local_request(request),
        # An account whose enrolment was interrupted: /setup offers to restart it.
        "enrolment_pending": pending is not None,
        "pending_username": pending.username if pending else None,
        "enrolment_expired": _expired(pending) if pending else None,
    })


def _check_password(password: str) -> None:
    problems = crypto.password_problems(password)
    if problems:
        raise ApiError("VALIDATION_ERROR", "Password needs " + ", ".join(problems),
                       details=[{"field": "password", "issue": "too_weak"}])


def _enrolment(settings, user: User, secret: str) -> dict:
    """Store the new secret on the pending account and return what the browser needs to enrol it."""
    user.totp_secret_enc = crypto.encrypt(settings.secret_key, secret, "totp")
    user.enrolment_expires_at = now() + timedelta(seconds=ENROLMENT_TTL)
    # The token names the account and the secret it enrols, so a token from a replaced enrolment is refused.
    payload = {"user_id": user.id, "totp_secret": secret}
    return {
        "enrolment_token": crypto.encrypt(settings.secret_key, json.dumps(payload), "enrolment"),
        "totp_secret": secret,
        "otpauth_uri": crypto.totp_uri(secret, user.username),
        "expires_in": ENROLMENT_TTL,
        "expires_at": iso(user.enrolment_expires_at),
    }


@router.post("/start")
async def start(body: StartIn, request: Request, db: AsyncSession = Depends(get_db)):
    """Store the admin as pending and return a TOTP secret to enrol; it can log in only after /complete."""
    await _guard(request, db)
    ratelimit.login_ip.check(client_ip(request))
    ratelimit.login_ip.hit(client_ip(request))
    if await pending_admin(db) is not None:
        raise ApiError("CONFLICT", "An admin account is waiting for its 2FA enrolment; restart the enrolment",
                       details=[{"field": "username", "issue": "enrolment_pending"}])
    _check_password(body.password)
    settings = settings_of(request)
    user = User(id=new_id("usr"), username=body.username, password_hash=crypto.hash_password(body.password),
                totp_secret_enc="", role="admin")
    data = _enrolment(settings, user, crypto.new_totp_secret())
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise ApiError("CONFLICT", "Setup is already in progress") from None
    if await user_count(db) > 1:  # a concurrent /start won the race
        await db.rollback()
        raise ApiError("CONFLICT", "Setup is already in progress")
    await audit.record(db, action="setup_enrolment_started", result="success", actor_id=user.id,
                       actor_name=user.username, ip=client_ip(request), commit=False)
    await db.commit()
    return ok(data)


@router.post("/restart-enrolment")
async def restart_enrolment(body: StartIn, request: Request, db: AsyncSession = Depends(get_db)):
    """Replace an unconfirmed admin account (expired or interrupted enrolment) with a new secret.

    Gated like the first /start: only locally, and only while no account has confirmed TOTP. The pending
    account never logged in, so choosing its username and password again gives nothing away.
    """
    await _guard(request, db)
    ratelimit.login_ip.check(client_ip(request))
    ratelimit.login_ip.hit(client_ip(request))
    user = await pending_admin(db)
    if user is None:
        raise ApiError("CONFLICT", "There is no enrolment to restart; start setup instead")
    _check_password(body.password)
    settings = settings_of(request)
    previous, expired = user.username, _expired(user)
    user.username = body.username
    user.password_hash = crypto.hash_password(body.password)
    user.totp_last_counter = 0
    data = _enrolment(settings, user, crypto.new_totp_secret())
    await audit.record(db, action="setup_enrolment_restarted", result="success", actor_id=user.id,
                       actor_name=user.username, ip=client_ip(request), target=previous,
                       details={"previous_username": previous, "previous_expired": expired}, commit=False)
    await db.commit()
    return ok(data)


@router.post("/complete")
async def complete(body: CompleteIn, request: Request, db: AsyncSession = Depends(get_db)):
    await _guard(request, db)
    settings = settings_of(request)
    try:
        payload = json.loads(crypto.decrypt(settings.secret_key, body.enrolment_token, "enrolment"))
        user_id, secret = str(payload["user_id"]), str(payload["totp_secret"])
    except Exception:
        raise ApiError("VALIDATION_ERROR", "Invalid enrolment token") from None
    user = await db.get(User, user_id)
    if user is None or user.totp_confirmed_at is not None:
        raise ApiError("VALIDATION_ERROR", "This enrolment no longer exists; reload setup")
    if crypto.decrypt(settings.secret_key, user.totp_secret_enc, "totp") != secret:
        raise ApiError("VALIDATION_ERROR", "This enrolment was restarted; scan the newest QR code")
    if _expired(user):
        raise ApiError("VALIDATION_ERROR", "Enrolment expired; reload setup and restart the enrolment")
    counter = crypto.totp_match(secret, body.totp_code, 0)
    if counter is None:
        raise ApiError("VALIDATION_ERROR", "The code does not match; check the authenticator app and the clock",
                       details=[{"field": "totp_code", "issue": "invalid"}])
    user.totp_last_counter = counter
    user.totp_confirmed_at = now()
    user.enrolment_expires_at = None
    codes = await replace_recovery_codes(db, user)
    timezone = "UTC"
    if body.timezone:
        try:
            timezone = settings_store.General(timezone=body.timezone).timezone
        except ValidationError:
            timezone = "UTC"
    await settings_store.set_section(db, "general", {"timezone": timezone})
    session, token = await create_session(db, settings, user, request)
    await audit.record(db, action="setup_admin_created", result="success", actor_id=user.id,
                       actor_name=user.username, ip=client_ip(request), commit=False)
    await db.commit()
    energy_meter = getattr(request.app.state, "energy", None)
    if energy_meter is not None:
        energy_meter.timezone = timezone
    response = ok({"user": user_public(user), "recovery_codes": codes, "session_id": session.id,
                   "timezone": timezone})
    set_session_cookies(response, settings, token)
    return response
