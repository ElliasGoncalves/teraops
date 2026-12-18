"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from . import envelope
from .config import VERSION, Settings, get_settings
from .db import Database
from .routers import agent, alerts, audit_log, auth, devices, energy, health, setup, test_helpers
from .routers import settings as settings_router
from .routers import simulator as simulator_router
from .services import hiveos
from .services.energy import EnergyMeter
from .services.hub import Hub
from .services.prom import PromClient
from .services.push import PushSender
from .services.remote_write import RemoteWriter
from .services.signing import CommandSigner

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
    app.state.hub = Hub()
    app.state.signer = CommandSigner(settings.command_signing_key)
    app.state.writer = RemoteWriter(settings.prometheus_url)
    app.state.prom = PromClient(settings.prometheus_url)
    app.state.energy = EnergyMeter()
    app.state.push = PushSender(settings.vapid_private_key, settings.vapid_subject)
    app.state.extra_loops = []
    app.state.hiveos = hiveos.HivePoller.from_settings(settings)
    if app.state.hiveos.mode != "disabled":
        app.state.extra_loops.append(hiveos.run)
    envelope.install(app)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    for module in (health, setup, auth, audit_log, devices, agent, alerts, energy, settings_router):
        app.include_router(module.router)
    if settings.simulator_enabled:
        log.warning("SIMULATOR_ENABLED=true: simulated devices and mock rigs are allowed")
        app.include_router(simulator_router.router)
    if settings.test_helpers_enabled:
        log.warning("TEST_HELPERS_ENABLED=true: test helper endpoints are mounted")
        app.include_router(test_helpers.router)
    return app
