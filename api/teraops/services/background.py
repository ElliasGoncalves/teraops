"""Background loops started with the application. Each block registers its loop here."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI


def start(app: FastAPI) -> list[asyncio.Task]:
    return []
