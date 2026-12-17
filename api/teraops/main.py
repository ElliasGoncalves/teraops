"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from . import envelope
from .config import VERSION, Settings, get_settings
from .db import Database
from .routers import audit_log, auth, health, setup, test_helpers

log = logging.getLogger("teraops")


def create_app(settings: Settings | None = None, database: Database | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.validate_secrets()
    database = database or Database(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks: list[asyncio.Task] = []
        if settings.background_tasks_enabled:
            from .services import background

            tasks = background.start(app)
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await database.dispose()

    docs = not settings.is_production
    app = FastAPI(
        title="TeraOps API",
        version=VERSION,
        lifespan=lifespan,
        docs_url="/v1/docs" if docs else None,
        redoc_url=None,
        openapi_url="/v1/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.db = database
    envelope.install(app)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    for module in (health, setup, auth, audit_log):
        app.include_router(module.router)
    if settings.test_helpers_enabled:
        log.warning("TEST_HELPERS_ENABLED=true: test helper endpoints are mounted")
        app.include_router(test_helpers.router)
    return app
