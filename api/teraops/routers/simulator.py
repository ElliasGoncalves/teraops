"""Internal endpoint for the dev simulator. Mounted only when SIMULATOR_ENABLED=true.

The simulator authenticates with SIMULATOR_TOKEN and gets pairing codes flagged simulated, so every device it
creates is marked as such and can be removed in one step.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..deps import client_ip, get_db, settings_of
from ..envelope import ApiError, iso, ok
from ..security.crypto import constant_eq
from .devices import create_pairing

router = APIRouter(prefix="/v1/internal/simulator", tags=["simulator"])


class SimPairingIn(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern="^[a-z0-9][a-z0-9-]{0,63}$")
    device_type: str = Field(default="server", pattern="^(server|desktop|notebook)$")


@router.post("/pairing-codes")
async def simulator_pairing_code(body: SimPairingIn, request: Request, db: AsyncSession = Depends(get_db)):
    settings = settings_of(request)
    header = request.headers.get("authorization", "")
    supplied = header[7:] if header.lower().startswith("bearer ") else ""
    if not settings.simulator_token or not supplied or not constant_eq(supplied, settings.simulator_token):
        raise ApiError("UNAUTHENTICATED")
    row, code = await create_pairing(db, settings, body.name, body.device_type, "simulator", simulated=True)
    await audit.record(db, action="pairing_code_created", result="success", actor_type="simulator",
                       actor_name="simulator", ip=client_ip(request), target=body.name,
                       details={"simulated": True}, commit=False)
    await db.commit()
    return ok({"id": row.id, "code": code, "expires_at": iso(row.expires_at)}, status_code=201)
