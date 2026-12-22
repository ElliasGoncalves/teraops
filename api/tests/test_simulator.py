"""Simulator pairing endpoint, removal of simulated devices (API and CLI)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from teraops import cli
from teraops.db import Database
from teraops.main import create_app
from teraops.models import Alert, AuditEntry, Device, EnergyDaily

from .conftest import PASSWORD, client_for, csrf_headers, make_settings, run_setup, step_up

SIM = {"Authorization": "Bearer sim-test-token-0123456789"}


@pytest.fixture
async def sim_app(tmp_path):
    settings = make_settings(simulator_enabled=True, database_url=f"sqlite+aiosqlite:///{tmp_path / 'sim.db'}")
    database = Database(settings.database_url)
    await database.create_all()
    app = create_app(settings, database)
    yield app
    await database.dispose()


async def pair_simulated(c, name="gpu-server", device_type="server") -> str:
    r = await c.post("/v1/internal/simulator/pairing-codes", headers=SIM, json={"name": name, "device_type": device_type})
    assert r.status_code == 201, r.text
    r = await c.post("/v1/agent/pair", json={"code": r.json()["data"]["code"], "os": "linux"})
    assert r.status_code == 201, r.text
    return r.json()["data"]["device_id"]


async def test_endpoint_absent_unless_enabled(client):
    r = await client.post("/v1/internal/simulator/pairing-codes", headers=SIM, json={"name": "x"})
    assert r.status_code == 404


async def test_simulator_token_required(sim_app):
    async with client_for(sim_app) as c:
        r = await c.post("/v1/internal/simulator/pairing-codes", json={"name": "x"})
        assert r.status_code == 401
        r = await c.post("/v1/internal/simulator/pairing-codes", json={"name": "x"},
                         headers={"Authorization": "Bearer wrong"})
        assert r.status_code == 401


async def test_simulator_devices_are_flagged_and_removable(sim_app, clock):
    async with client_for(sim_app) as c:
        admin = await run_setup(c, clock)
        sim_id = await pair_simulated(c)
        # A real device paired the normal way must survive.
        r = await c.post("/v1/devices/pairing-codes", headers=csrf_headers(c), json={"name": "real", "device_type": "desktop"})
        real = (await c.post("/v1/agent/pair", json={"code": r.json()["data"]["code"], "os": "windows"})).json()["data"]
        async with sim_app.state.db.sessionmaker() as db:
            db.add(EnergyDaily(device_id=sim_id, day="2026-12-17", kwh=1.0))
            db.add(Alert(id="alr_x", fingerprint="f", alertname="X", device_id=sim_id))
            await db.commit()
        devices = {d["id"]: d for d in (await c.get("/v1/devices")).json()["data"]}
        assert devices[sim_id]["simulated"] and not devices[real["device_id"]]["simulated"]

        r = await c.request("DELETE", "/v1/devices/simulated", headers=csrf_headers(c))
        assert r.status_code == 403 and r.json()["error"]["code"] == "STEP_UP_REQUIRED"
        token = await step_up(c, clock, admin["totp_secret"], "remove_simulated", "fleet")
        r = await c.request("DELETE", "/v1/devices/simulated", headers={**csrf_headers(c), "X-Step-Up-Token": token})
        assert r.status_code == 200 and r.json()["data"]["removed"] == 1
        remaining = [d["id"] for d in (await c.get("/v1/devices")).json()["data"]]
        assert remaining == [real["device_id"]]
        async with sim_app.state.db.sessionmaker() as db:
            assert (await db.scalars(select(EnergyDaily))).all() == []
            assert (await db.scalars(select(Alert))).all() == []


async def test_cli_remove_simulated(sim_app, clock, tmp_path):
    async with client_for(sim_app) as c:
        await pair_simulated(c, "notebook-1", "notebook")
        await pair_simulated(c, "notebook-2", "notebook")
    url = sim_app.state.settings.database_url
    removed = await cli._remove_simulated(url)
    assert removed == 2
    async with sim_app.state.db.sessionmaker() as db:
        assert (await db.scalars(select(Device))).all() == []
        entry = await db.scalar(select(AuditEntry).where(AuditEntry.action == "remove_simulated"))
        assert entry.actor_type == "cli" and entry.details["removed"] == 2


async def test_cli_reset_admin_reopens_setup(sim_app, clock):
    async with client_for(sim_app) as c:
        await run_setup(c, clock)
        assert (await c.get("/v1/setup/status")).json()["data"]["setup_required"] is False
        sim_id = await pair_simulated(c)
    assert await cli._reset_admin(sim_app.state.settings.database_url) == (1, 0)
    async with client_for(sim_app) as c:
        assert (await c.get("/v1/setup/status")).json()["data"]["setup_required"] is True
        assert (await c.get("/v1/auth/me")).status_code == 401
    async with sim_app.state.db.sessionmaker() as db:
        assert await db.get(Device, sim_id) is not None  # devices are kept


async def test_cli_reset_admin_covers_an_unconfirmed_enrolment(sim_app):
    async with client_for(sim_app) as c:
        r = await c.post("/v1/setup/start", json={"username": "admin", "password": PASSWORD})
        assert r.status_code == 200
    assert await cli._reset_admin(sim_app.state.settings.database_url) == (1, 1)
    async with client_for(sim_app) as c:
        status = (await c.get("/v1/setup/status")).json()["data"]
        assert status["setup_required"] is True and status["enrolment_pending"] is False
    async with sim_app.state.db.sessionmaker() as db:
        entry = await db.scalar(select(AuditEntry).where(AuditEntry.action == "admin_reset"))
        assert entry.details == {"users_removed": 1, "pending_enrolments_removed": 1}


def test_cli_reset_admin_needs_confirmation(capsys):
    assert cli.main(["reset-admin"]) == 1
    assert "--yes" in capsys.readouterr().out
