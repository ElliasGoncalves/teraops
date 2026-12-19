"""Shared fixtures: an app on in-memory SQLite, an HTTPS test client and a controllable TOTP clock."""

from __future__ import annotations

import time

import httpx
import pyotp
import pytest
import pytest_asyncio

from teraops.config import Settings
from teraops.db import Database
from teraops.main import create_app
from teraops.security import crypto, ratelimit

# Fixed test-only values; never used outside the test suite.
TEST_SECRET = "test-secret-key-0123456789-abcdefghijklmnopqrstuvwxyz"
TEST_SIGNING_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"  # gitleaks:allow (bytes 0x00-0x1f, a fixed test vector)
PASSWORD = "correct horse battery staple"


class TotpClock:
    """Moves forward 30 s for every code generated, so each code is fresh for the replay check."""

    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now

    def code(self, secret: str) -> str:
        self.now += 30
        return pyotp.TOTP(secret).at(self.now)


def make_settings(**overrides) -> Settings:
    values = dict(
        teraops_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        secret_key=TEST_SECRET,
        command_signing_key=TEST_SIGNING_KEY,
        alertmanager_webhook_token="am-test-token-0123456789",
        simulator_token="sim-test-token-0123456789",
        background_tasks_enabled=False,
        cookie_secure=True,
        public_base_url="https://localhost",
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def clock(monkeypatch) -> TotpClock:
    c = TotpClock()
    monkeypatch.setattr(crypto, "_clock", c)
    return c


@pytest.fixture(autouse=True)
def _reset_limits():
    ratelimit.reset_all()
    yield
    ratelimit.reset_all()


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest_asyncio.fixture
async def app(settings):
    database = Database(settings.database_url)
    await database.create_all()
    application = create_app(settings, database)
    yield application
    await database.dispose()


def client_for(app, ip: str = "127.0.0.1", host: str = "localhost") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))
    return httpx.AsyncClient(transport=transport, base_url=f"https://{host}")


@pytest_asyncio.fixture
async def client(app):
    async with client_for(app) as c:
        yield c


def csrf_headers(c: httpx.AsyncClient) -> dict[str, str]:
    return {"X-CSRF-Token": c.cookies.get("teraops_csrf", "")}


async def run_setup(c: httpx.AsyncClient, clock: TotpClock, username: str = "admin",
                    timezone: str | None = None) -> dict:
    r = await c.post("/v1/setup/start", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    start = r.json()["data"]
    r = await c.post(
        "/v1/setup/complete",
        json={"enrolment_token": start["enrolment_token"], "totp_code": clock.code(start["totp_secret"]),
              **({"timezone": timezone} if timezone else {})},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    data["totp_secret"] = start["totp_secret"]
    return data


@pytest_asyncio.fixture
async def admin(client, clock) -> dict:
    """An admin created through setup; the client holds its session cookies."""
    return await run_setup(client, clock)


async def step_up(c: httpx.AsyncClient, clock: TotpClock, secret: str, action: str, target: str = "") -> str:
    r = await c.post(
        "/v1/auth/step-up",
        json={"password": PASSWORD, "totp_code": clock.code(secret), "action": action, "target": target},
        headers=csrf_headers(c),
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]["step_up_token"]
