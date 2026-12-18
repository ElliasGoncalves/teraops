"""First-run setup: create the admin account and enrol TOTP. Only while no user exists, only locally."""

from __future__ import annotations

import ipaddress
import json
import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..deps import check_origin, client_ip, get_db, settings_of
from ..envelope import ApiError, new_id, ok
from ..models import User
from ..security import crypto, ratelimit
from ..services import settings_store
from .auth import create_session, replace_recovery_codes, set_session_cookies, user_public

router = APIRouter(prefix="/v1/setup", tags=["setup"])

LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "[::1]", "::1"}
ENROLMENT_TTL = 900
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
    if await user_count(db) > 0:
        raise ApiError("CONFLICT", "Setup is already complete")


@router.get("/status")
async def status(request: Request, db: AsyncSession = Depends(get_db)):
    return ok({"setup_required": await user_count(db) == 0, "allowed_here": is_local_request(request)})


@router.post("/start")
async def start(body: StartIn, request: Request, db: AsyncSession = Depends(get_db)):
    """Validate the account and return a TOTP secret to enrol; nothing is stored until /complete."""
    await _guard(request, db)
    ratelimit.login_ip.check(client_ip(request))
    ratelimit.login_ip.hit(client_ip(request))
    problems = crypto.password_problems(body.password)
    if problems:
        raise ApiError("VALIDATION_ERROR", "Password needs " + ", ".join(problems),
                       details=[{"field": "password", "issue": "too_weak"}])
    settings = settings_of(request)
    secret = crypto.new_totp_secret()
    payload = {
        "username": body.username,
        "password_hash": crypto.hash_password(body.password),
        "totp_secret": secret,
        "exp": int(time.time()) + ENROLMENT_TTL,
    }
    token = crypto.encrypt(settings.secret_key, json.dumps(payload), "enrolment")
    return ok({
        "enrolment_token": token,
        "totp_secret": secret,
        "otpauth_uri": crypto.totp_uri(secret, body.username),
        "expires_in": ENROLMENT_TTL,
    })


@router.post("/complete")
async def complete(body: CompleteIn, request: Request, db: AsyncSession = Depends(get_db)):
    await _guard(request, db)
    settings = settings_of(request)
    try:
        payload = json.loads(crypto.decrypt(settings.secret_key, body.enrolment_token, "enrolment"))
    except Exception:
        raise ApiError("VALIDATION_ERROR", "Invalid enrolment token") from None
    if payload["exp"] < time.time():
        raise ApiError("VALIDATION_ERROR", "Enrolment expired, start again")
    counter = crypto.totp_match(payload["totp_secret"], body.totp_code, 0)
    if counter is None:
        raise ApiError("VALIDATION_ERROR", "The code does not match; check the authenticator app and the clock",
                       details=[{"field": "totp_code", "issue": "invalid"}])
    user = User(
        id=new_id("usr"),
        username=payload["username"],
        password_hash=payload["password_hash"],
        totp_secret_enc=crypto.encrypt(settings.secret_key, payload["totp_secret"], "totp"),
        totp_last_counter=counter,
        role="admin",
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise ApiError("CONFLICT", "Setup is already complete") from None
    if await user_count(db) > 1:  # a concurrent setup won the race
        await db.rollback()
        raise ApiError("CONFLICT", "Setup is already complete")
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
