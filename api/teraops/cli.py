"""Command line maintenance tasks, run inside the API container (that is, with shell access to the server):

    docker compose exec api python -m teraops.cli remove-simulated
    docker compose exec api python -m teraops.cli reset-admin --yes
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from . import audit
from .config import get_settings
from .db import Database
from .services.devices import remove_simulated


async def _remove_simulated(database_url: str) -> int:
    database = Database(database_url)
    try:
        async with database.sessionmaker() as db:
            ids = await remove_simulated(None, db)
            await audit.record(db, action="remove_simulated", result="success", actor_type="cli",
                               actor_name="cli", target="fleet", details={"removed": len(ids)}, commit=False)
            await db.commit()
        return len(ids)
    finally:
        await database.dispose()


async def _reset_admin(database_url: str) -> tuple[int, int]:
    """Delete the admin account(s) with their sessions, recovery codes and push subscriptions; setup reopens.

    Covers both a lost second factor and an enrolment that was never confirmed (D-62). Returns
    (accounts removed, of which pending enrolments).
    """
    from sqlalchemy import delete, func, select

    from .models import PushSubscription, RecoveryCode, Session, StepUpToken, User

    database = Database(database_url)
    try:
        async with database.sessionmaker() as db:
            count = await db.scalar(select(func.count()).select_from(User)) or 0
            pending = await db.scalar(
                select(func.count()).select_from(User).where(User.totp_confirmed_at.is_(None))
            ) or 0
            for model in (StepUpToken, Session, RecoveryCode, PushSubscription, User):
                await db.execute(delete(model))
            await audit.record(db, action="admin_reset", result="success", actor_type="cli", actor_name="cli",
                               details={"users_removed": count, "pending_enrolments_removed": pending},
                               commit=False)
            await db.commit()
        return count, pending
    finally:
        await database.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="teraops.cli", description="TeraOps maintenance commands")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("remove-simulated", help="Delete every simulated device, its energy rows and alerts")
    reset = sub.add_parser("reset-admin", help="Delete the admin account so /setup can run again (lost 2FA, "
                                               "or a 2FA enrolment that was never confirmed)")
    reset.add_argument("--yes", action="store_true", help="confirm")
    args = parser.parse_args(argv)
    if args.command == "remove-simulated":
        removed = asyncio.run(_remove_simulated(get_settings().database_url))
        print(f"Removed {removed} simulated device(s).")
        print("Stop the simulator too: docker compose --profile simulator stop simulator")
    elif args.command == "reset-admin":
        if not args.yes:
            print("This deletes the admin account, its sessions and recovery codes. Devices, history and the audit")
            print("log are kept. Run again with --yes, then open http://localhost:7950/setup on the server.")
            print("An interrupted 2FA enrolment does not need this: /setup offers to restart it.")
            return 1
        removed, pending = asyncio.run(_reset_admin(get_settings().database_url))
        note = f" ({pending} with a 2FA enrolment that was never confirmed)" if pending else ""
        print(f"Removed {removed} account(s){note}. Setup is open again at http://localhost:7950/setup (local only).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
