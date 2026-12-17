"""Background loops started with the application."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI

from . import status


def start(app: FastAPI) -> list[asyncio.Task]:
    tasks = [
        asyncio.create_task(app.state.writer.run(), name="remote-write"),
        asyncio.create_task(status.run(app), name="status-tick"),
    ]
    for extra in getattr(app.state, "extra_loops", []):
        tasks.append(asyncio.create_task(extra(app)))
    return tasks
