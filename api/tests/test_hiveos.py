"""HiveOS: worker parsing, the read-only client, the mock rigs and the poller."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from teraops.models import Device, EnergyDaily
from teraops.services import hiveos, status
from teraops.services.remote_write import MemoryWriter

from .conftest import csrf_headers, make_settings

WORKER = {
    "id": 4242,
    "name": "rig-a",
    "stats": {"online": True, "power_draw": 700},
    "gpu_info": [
        {"bus_number": 1, "index": 0, "model": "GeForce RTX 3070"},
        {"bus_number": 3, "index": 1, "model": "GeForce RTX 3060 Ti"},
    ],
    "gpu_stats": [
        {"bus_num": 1, "temp": 61, "fan": 70, "power": 118.5, "hash": 61234.5},
        {"bus_num": 3, "temp": "N/A", "fan": 66, "power": 121, "hash": 59000},
    ],
    "miners_summary": {"hashrates": [{"miner": "lolminer", "algo": "etchash", "hash": 120234.5}]},
}


def test_parse_worker_normalizes_units_and_bad_values():
    rig = hiveos.parse_worker(WORKER)
    assert rig.worker_id == "4242" and rig.name == "rig-a" and rig.online
    assert rig.hashrate_hs == pytest.approx(120_234_500)
    assert rig.algo == "etchash" and rig.miner == "lolminer"
    assert rig.gpus[0].name == "GeForce RTX 3070" and rig.gpus[0].hashrate_hs == pytest.approx(61_234_500)
    assert rig.gpus[1].temperature_c is None and rig.gpus[1].index == 1


def test_parse_worker_tolerates_missing_sections():
    rig = hiveos.parse_worker({"id": 7})
    assert rig.name == "rig-7" and not rig.online and rig.gpus == [] and rig.hashrate_hs is None
    assert hiveos.parse_worker({"name": "no id"}) is None
    assert hiveos.parse_worker("junk") is None
    # Without a miner summary, the GPU hashrates are summed.
    rig = hiveos.parse_worker({**WORKER, "miners_summary": None})
    assert rig.hashrate_hs == pytest.approx(120_234_500)


async def test_client_is_read_only_and_authenticated():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [WORKER, {"bad": True}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = hiveos.HiveClient("https://hive.example.invalid/api/v2/", "tok-123", "99", http)
    rigs = await client.fetch_rigs()
    assert [r.name for r in rigs] == ["rig-a"]
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/api/v2/farms/99/workers"
    assert seen[0].headers["authorization"] == "Bearer tok-123"


@pytest.mark.parametrize("response,message", [
    (httpx.Response(401, json={"message": "Unauthenticated"}), "HTTP 401"),
    (httpx.Response(200, text="<html>"), "invalid JSON"),
    (httpx.Response(200, json={"items": []}), "no worker list"),
])
async def test_client_errors_are_reported_without_the_token(app, response, message):
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response))
    poller = hiveos.HivePoller(hiveos.HiveClient("https://hive.example.invalid/api/v2", "secret-token", "1", http), "live")
    assert await poller.poll(app) == 0
    assert message in poller.last_error and "secret-token" not in poller.last_error


async def test_network_failure_is_reported(app):
    def boom(request):
        raise httpx.ConnectError("no route")

    http = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    poller = hiveos.HivePoller(hiveos.HiveClient("https://hive.example.invalid/api/v2", "t", "1", http), "live")
    await poller.poll(app)
    assert poller.last_error == "HiveOS API unreachable (ConnectError)"


def test_mode_selection():
    assert hiveos.HivePoller.from_settings(make_settings()).mode == "disabled"
    assert hiveos.HivePoller.from_settings(make_settings(simulator_enabled=True)).mode == "mock"
    live = hiveos.HivePoller.from_settings(make_settings(hiveos_api_token="t", hiveos_farm_id="5"))
    assert live.mode == "live" and live.configured


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def mock_poller(app):
    app.state.writer = MemoryWriter()
    poller = hiveos.HivePoller(hiveos.MockHiveClient(Clock()), "mock")
    app.state.hiveos = poller
    return poller


async def devices_of(app):
    async with app.state.db.sessionmaker() as db:
        return list((await db.scalars(select(Device).order_by(Device.name))).all())


async def test_mock_rigs_become_simulated_devices(app, mock_poller):
    assert await mock_poller.poll(app) == 2
    assert await mock_poller.poll(app) == 2  # no duplicates
    rigs = await devices_of(app)
    assert [d.name for d in rigs] == ["rig-1", "rig-2"]
    rig1 = rigs[0]
    assert rig1.source == "hiveos" and rig1.simulated and rig1.device_type == "rig"
    assert rig1.external_id == "hiveos:mock:1001"
    assert rig1.last_metrics["rig"]["online"] and rig1.last_metrics["rig"]["hashrate_hs"] > 300_000_000
    assert len(rig1.last_metrics["gpus"]) == 6
    # 6 GPUs near 120 W + 40 W baseline.
    assert 700 < rig1.last_metrics["power_w"] < 800
    assert mock_poller.rig_count == 2 and mock_poller.last_poll_at and mock_poller.last_error is None

    writer = app.state.writer
    assert writer.find("teraops_rig_hashrate_hs", device_id=rig1.id)
    assert len({s.labels["gpu_index"] for s in writer.find("teraops_gpu_temperature_celsius", device_id=rig1.id)}) == 6
    assert writer.find("teraops_device_power_watts", device_id=rig1.id)


async def test_rig_online_state_and_offline_rig(app, mock_poller):
    mock_poller.client.offline.add("rig-2")
    await mock_poller.poll(app)
    app.state.writer = MemoryWriter()
    await status.tick(app)
    up = {s.labels["device_id"]: s.value for s in app.state.writer.find("teraops_device_up", device_type="rig")}
    rigs = {d.name: d.id for d in await devices_of(app)}
    assert up[rigs["rig-1"]] == 1.0 and up[rigs["rig-2"]] == 0.0


async def test_rig_energy_accumulates_between_polls(app, mock_poller):
    from datetime import timedelta

    await mock_poller.poll(app)
    meter = app.state.energy
    # Pretend the previous reading was 60 s ago.
    for device_id, (ts, watts) in list(meter._last.items()):
        meter._last[device_id] = (ts - timedelta(seconds=60), watts)
    await mock_poller.poll(app)
    async with app.state.db.sessionmaker() as db:
        rows = (await db.scalars(select(EnergyDaily))).all()
    assert len(rows) == 2 and all(0.005 < r.kwh < 0.02 for r in rows)


async def test_rigs_in_api_and_no_remote_actions(app, client, admin, mock_poller):
    await mock_poller.poll(app)
    devices = (await client.get("/v1/devices")).json()["data"]
    rig = next(d for d in devices if d["name"] == "rig-1")
    assert rig["online"] and rig["summary"]["hashrate_hs"] > 0 and rig["summary"]["gpu_count"] == 6
    r = await client.post(f"/v1/devices/{rig['id']}/actions", headers=csrf_headers(client),
                          json={"action": "reboot", "params": {}})
    assert r.status_code in (403, 409, 422)
    settings = (await client.get("/v1/settings")).json()["data"]
    assert settings["hiveos"]["mode"] == "mock" and settings["hiveos"]["rigs"] == 2
