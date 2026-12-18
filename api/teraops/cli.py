"""Command line maintenance tasks, run inside the API container:

    docker compose exec api python -m teraops.cli remove-simulated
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="teraops.cli", description="TeraOps maintenance commands")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("remove-simulated", help="Delete every simulated device, its energy rows and alerts")
    args = parser.parse_args(argv)
    if args.command == "remove-simulated":
        removed = asyncio.run(_remove_simulated(get_settings().database_url))
        print(f"Removed {removed} simulated device(s).")
        print("Stop the simulator too: docker compose --profile simulator stop simulator")
    return 0


if __name__ == "__main__":
    sys.exit(main())
