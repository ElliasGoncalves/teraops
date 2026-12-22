"""Test helpers for the automated smoke test. Mounted only when TEST_HELPERS_ENABLED=true.

They are local-only and never available in a normal deployment (the flag defaults to false).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..db import now
from ..deps import get_db, settings_of
from ..envelope import ApiError, new_id, ok
from ..models import User
from ..security import crypto
from .setup import USERNAME_PATTERN, is_local_request

router = APIRouter(prefix="/v1/internal/test", tags=["test"])


class TestAdminIn(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    password: str = Field(min_length=12, max_length=256)


@router.post("/admin")
async def create_test_admin(body: TestAdminIn, request: Request, db: AsyncSession = Depends(get_db)):
    if not is_local_request(request):
        raise ApiError("FORBIDDEN")
    if await db.scalar(select(User).where(User.username == body.username)):
        raise ApiError("CONFLICT", "User already exists")
    settings = settings_of(request)
    secret = crypto.new_totp_secret()
    user = User(
        id=new_id("usr"),
        username=body.username,
        password_hash=crypto.hash_password(body.password),
        totp_secret_enc=crypto.encrypt(settings.secret_key, secret, "totp"),
        totp_confirmed_at=now(),
        role="admin",
    )
    db.add(user)
    await audit.record(db, action="test_admin_created", result="success", actor_type="system",
                       actor_name="test-helper", target=body.username, commit=False)
    await db.commit()
    return ok({"user_id": user.id, "username": user.username, "totp_secret": secret}, status_code=201)
