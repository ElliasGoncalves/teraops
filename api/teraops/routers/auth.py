"""Login with password + TOTP, logout, sessions, step-up confirmation and recovery codes."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, useragent
from ..config import Settings
from ..db import now
from ..deps import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    STEP_UP_ACTIONS,
    AuthContext,
    check_origin,
    client_ip,
    consume_step_up,
    csrf_value,
    get_db,
    require_user,
    settings_of,
)
from ..envelope import ApiError, iso, new_id, ok
from ..models import RecoveryCode, Session, StepUpToken, User
from ..security import crypto, ratelimit

router = APIRouter(prefix="/v1/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    totp_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=20)


class StepUpIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    totp_code: str = Field(min_length=6, max_length=12)
    action: str = Field(max_length=40)
    target: str = Field(default="", max_length=64)


def user_public(user: User) -> dict:
    return {"id": user.id, "username": user.username, "role": user.role, "created_at": iso(user.created_at)}


def set_session_cookies(response: Response, settings: Settings, token: str) -> None:
    max_age = settings.session_absolute_days * 86400
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, httponly=True, secure=settings.cookie_secure,
        samesite="strict", path="/",
    )
    # Readable by the web app so it can echo it in X-CSRF-Token (double submit).
    response.set_cookie(
        CSRF_COOKIE, csrf_value(settings, token), max_age=max_age, httponly=False,
        secure=settings.cookie_secure, samesite="strict", path="/",
    )


def clear_session_cookies(response: Response, settings: Settings) -> None:
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        response.delete_cookie(name, path="/", secure=settings.cookie_secure, samesite="strict")


async def create_session(db: AsyncSession, settings: Settings, user: User, request: Request) -> tuple[Session, str]:
    token = crypto.new_token()
    current = now()
    session = Session(
        id=new_id("ses"),
        user_id=user.id,
        token_hash=crypto.token_hash(settings.secret_key, token, "session"),
        ip=client_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:255],
        created_at=current,
        last_seen_at=current,
        expires_at=current + timedelta(days=settings.session_absolute_days),
    )
    db.add(session)
    return session, token


async def verify_second_factor(
    db: AsyncSession, settings: Settings, user: User, totp_code: str | None, recovery_code: str | None
) -> str | None:
    """Return "totp" or "recovery" when the second factor is valid, else None. Burns what it uses."""
    if totp_code:
        secret = crypto.decrypt(settings.secret_key, user.totp_secret_enc, "totp")
        counter = crypto.totp_match(secret, totp_code, user.totp_last_counter)
        if counter is not None:
            user.totp_last_counter = counter
            return "totp"
        return None
    if recovery_code:
        normalized = crypto.normalize_recovery_code(recovery_code)
        rows = (
            await db.scalars(
                select(RecoveryCode).where(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None))
            )
        ).all()
        for row in rows:
            if crypto.verify_password(row.code_hash, normalized):
                row.used_at = now()
                return "recovery"
    return None


@router.post("/login")
async def login(body: LoginIn, request: Request, db: AsyncSession = Depends(get_db)):
    settings = settings_of(request)
    check_origin(request)
    ip = client_ip(request)
    username = body.username.strip().lower()
    ratelimit.login_ip.check(ip)
    ratelimit.login_user.check(username)
    ratelimit.login_ip.hit(ip)

    user = await db.scalar(select(User).where(User.username == username))
    if user is None or user.disabled:
        crypto.burn_password_check(body.password)
        ratelimit.login_user.hit(username)
        await audit.record(db, action="login", result="failure", actor_name=username, ip=ip,
                           details={"reason": "invalid_credentials"})
        raise ApiError("UNAUTHENTICATED", "Invalid username, password or code")
    if not crypto.verify_password(user.password_hash, body.password):
        ratelimit.login_user.hit(username)
        await audit.record(db, action="login", result="failure", actor_id=user.id, actor_name=username, ip=ip,
                           details={"reason": "invalid_credentials"})
        raise ApiError("UNAUTHENTICATED", "Invalid username, password or code")
    if user.totp_confirmed_at is None:
        # Setup created the account but its first TOTP code was never confirmed (D-62): finish setup first.
        ratelimit.login_user.hit(username)
        await audit.record(db, action="login", result="failure", actor_id=user.id, actor_name=username, ip=ip,
                           details={"reason": "enrolment_not_confirmed"})
        raise ApiError("UNAUTHENTICATED", "Invalid username, password or code")
    if not body.totp_code and not body.recovery_code:
        raise ApiError("TOTP_REQUIRED")
    factor = await verify_second_factor(db, settings, user, body.totp_code, body.recovery_code)
    if factor is None:
        ratelimit.login_user.hit(username)
        await audit.record(db, action="login", result="failure", actor_id=user.id, actor_name=username, ip=ip,
                           details={"reason": "invalid_second_factor"})
        raise ApiError("UNAUTHENTICATED", "Invalid username, password or code")

    ratelimit.login_user.reset(username)
    session, token = await create_session(db, settings, user, request)
    await audit.record(db, action="login", result="success", actor_id=user.id, actor_name=username, ip=ip,
                       details={"second_factor": factor}, commit=False)
    await db.commit()
    response = ok({"user": user_public(user), "session_id": session.id})
    set_session_cookies(response, settings, token)
    return response


@router.post("/logout")
async def logout(request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    session = await db.get(Session, auth.session.id)
    if session is not None:
        session.revoked_at = now()
    await audit.record(db, action="logout", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, ip=auth.ip)
    response = ok({"logged_out": True})
    clear_session_cookies(response, settings_of(request))
    return response


@router.get("/me")
async def me(auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    remaining = len(
        (
            await db.scalars(
                select(RecoveryCode.id).where(RecoveryCode.user_id == auth.user.id, RecoveryCode.used_at.is_(None))
            )
        ).all()
    )
    return ok({"user": user_public(auth.user), "session_id": auth.session.id, "recovery_codes_left": remaining})


@router.get("/security")
async def security(auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    """Account security summary for the Settings page."""
    codes = (await db.scalars(select(RecoveryCode).where(RecoveryCode.user_id == auth.user.id))).all()
    sessions = await db.scalar(
        select(func.count()).select_from(Session)
        .where(Session.user_id == auth.user.id, Session.revoked_at.is_(None), Session.expires_at > now())
    )
    return ok({
        "recovery_codes_left": sum(1 for c in codes if c.used_at is None),
        "recovery_codes_total": len(codes),
        "active_sessions": sessions or 0,
    })


@router.post("/step-up")
async def step_up(
    body: StepUpIn, request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    settings = settings_of(request)
    if body.action not in STEP_UP_ACTIONS:
        raise ApiError("VALIDATION_ERROR", details=[{"field": "action", "issue": "unknown_action"}])
    ratelimit.step_up_user.check(auth.user.id)
    user = await db.get(User, auth.user.id)
    valid = crypto.verify_password(user.password_hash, body.password)
    factor = await verify_second_factor(db, settings, user, body.totp_code, None) if valid else None
    if factor is None:
        ratelimit.step_up_user.hit(auth.user.id)
        await audit.record(db, action="step_up", result="failure", actor_id=user.id, actor_name=user.username,
                           ip=auth.ip, target=body.action, device_id=body.target or None)
        raise ApiError("UNAUTHENTICATED", "Invalid password or code")
    token = crypto.new_token()
    expires = now() + timedelta(seconds=settings.step_up_ttl_seconds)
    db.add(
        StepUpToken(
            id=new_id("stp"),
            user_id=user.id,
            session_id=auth.session.id,
            token_hash=crypto.token_hash(settings.secret_key, token, "step_up"),
            action=body.action,
            target=body.target,
            expires_at=expires,
        )
    )
    await audit.record(db, action="step_up", result="success", actor_id=user.id, actor_name=user.username,
                       ip=auth.ip, target=body.action, device_id=body.target or None, commit=False)
    await db.commit()
    return ok({"step_up_token": token, "action": body.action, "target": body.target, "expires_at": iso(expires)})


@router.get("/sessions")
async def list_sessions(auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    rows = (
        await db.scalars(
            select(Session)
            .where(Session.user_id == auth.user.id, Session.revoked_at.is_(None), Session.expires_at > now())
            .order_by(Session.last_seen_at.desc())
        )
    ).all()
    return ok(
        [
            {
                "id": s.id,
                "ip": s.ip,
                "user_agent": s.user_agent,
                "device_label": useragent.describe(s.user_agent),
                "created_at": iso(s.created_at),
                "last_seen_at": iso(s.last_seen_at),
                "expires_at": iso(s.expires_at),
                "current": s.id == auth.session.id,
            }
            for s in rows
        ]
    )


@router.delete("/sessions/{session_id}")
async def revoke_session(
    session_id: str, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    session = await db.get(Session, session_id)
    if session is None or session.user_id != auth.user.id:
        raise ApiError("RESOURCE_NOT_FOUND")
    session.revoked_at = now()
    await audit.record(db, action="session_revoke", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, ip=auth.ip, target=session_id)
    return ok({"id": session_id, "revoked": True})


@router.post("/sessions/revoke-others")
async def revoke_other_sessions(auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        update(Session)
        .where(Session.user_id == auth.user.id, Session.id != auth.session.id, Session.revoked_at.is_(None))
        .values(revoked_at=now())
    )
    await audit.record(db, action="session_revoke_others", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, ip=auth.ip, details={"count": result.rowcount})
    return ok({"revoked": result.rowcount})


async def replace_recovery_codes(db: AsyncSession, user: User) -> list[str]:
    old = (await db.scalars(select(RecoveryCode).where(RecoveryCode.user_id == user.id))).all()
    for row in old:
        await db.delete(row)
    codes = crypto.new_recovery_codes()
    for code in codes:
        db.add(RecoveryCode(id=new_id("rcv"), user_id=user.id, code_hash=crypto.hash_password(code)))
    return codes


@router.post("/recovery-codes")
async def regenerate_recovery_codes(
    request: Request, auth: AuthContext = Depends(require_user), db: AsyncSession = Depends(get_db)
):
    await consume_step_up(request, db, auth, "regenerate_recovery_codes")
    codes = await replace_recovery_codes(db, auth.user)
    await audit.record(db, action="recovery_codes_regenerate", result="success", actor_id=auth.user.id,
                       actor_name=auth.user.username, ip=auth.ip, commit=False)
    await db.commit()
    return ok({"recovery_codes": codes})
