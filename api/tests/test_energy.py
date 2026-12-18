"""Energy math, the energy summary endpoint, settings and per-device power sources."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from sqlalchemy import select

from teraops.models import Device, EnergyDaily
from teraops.schemas import MetricsSample
from teraops.routers.energy import build_summary
from teraops.services import energy
from teraops.services.ingest import apply_metrics
from teraops.services.settings_store import Tariff

from .conftest import csrf_headers


def dev(id="dev_a", name="gpu-server", **kw):
    values = dict(id=id, name=name, device_type="server", os="linux", simulated=False, power_source="estimate",
                  baseline_watts=60.0, last_metrics={})
    values.update(kw)
    return Device(**values)


# --- Pure math ---


def test_estimate_adds_gpus_cpu_and_baseline():
    sample = {"gpus": [{"power_w": 80.4}, {"power_w": 110}, {"power_w": None}], "cpu": {"package_power_w": 35.2}}
    assert energy.estimate_watts(sample, 60) == 285.6
    assert energy.estimate_watts({}, 15) == 15


def test_gpu_server_simulator_power_budget():
    """2x GTX 1660 SUPER at 80 W + 3x RTX 3070 at 110 W + 60 W baseline."""
    sample = {"gpus": [{"power_w": 80}] * 2 + [{"power_w": 110}] * 3}
    assert energy.estimate_watts(sample, 60) == 550


def test_trapezoid_integration_and_gap_cap():
    assert energy.integrate_wh(100, 300, 3600) == pytest.approx(200 * 60 / 3600)  # capped at 60 s
    assert energy.integrate_wh(100, 300, 15) == pytest.approx(200 * 15 / 3600)
    assert energy.integrate_wh(100, 100, 0) == 0
    assert energy.integrate_wh(100, 100, -5) == 0


def test_one_hour_at_550_watts_is_0_55_kwh():
    wh = sum(energy.integrate_wh(550, 550, 15) for _ in range(240))
    assert wh / 1000 == pytest.approx(0.55)


def test_tariff_rate_split():
    assert Tariff().rate() == 0.252
    assert Tariff(supply_per_kwh=0.12, delivery_per_kwh=0.1).rate() == 0.22
    assert Tariff(supply_per_kwh=0.12).rate() == 0.252  # needs both parts


def test_projection_uses_measured_average_power_and_hours_left():
    # 10 kWh measured over 20 hours = 0.5 kW average; 2026-12-11 00:00 UTC leaves 21 days = 504 h in December.
    at = datetime(2026, 12, 11, 0, 0, tzinfo=UTC)
    hours_left = energy.hours_left_in_month(at, "UTC")
    assert hours_left == pytest.approx(504.0)
    assert energy.project_month(10.0, 20 * 3600, hours_left) == pytest.approx(10.0 + 0.5 * 504)


def test_projection_ignores_days_without_data():
    # 2.2 kW running for the last 2 hours of the 17th: the empty days before must not dilute the average.
    at = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
    hours_left = energy.hours_left_in_month(at, "UTC")  # 14 days = 336 h
    projected = energy.project_month(4.4, 2 * 3600, hours_left)
    assert projected == pytest.approx(4.4 + 2.2 * 336)


def test_projection_needs_an_hour_of_data():
    assert energy.project_month(0.5, 3599, 100.0) is None
    assert energy.project_month(0.0, 0, 100.0) is None
    assert energy.project_month(1.0, 3600, 0.0) == pytest.approx(1.0)


def test_hours_left_at_a_new_york_month_boundary():
    # 2026-12-01 04:30 UTC is 2026-11-30 23:30 in New York (EST): half an hour of November is left.
    assert energy.hours_left_in_month(datetime(2026, 12, 1, 4, 30, tzinfo=UTC), "America/New_York") == pytest.approx(0.5)
    # One hour later it is December there: 31 days minus 30 minutes.
    assert energy.hours_left_in_month(datetime(2026, 12, 1, 5, 30, tzinfo=UTC), "America/New_York") == \
        pytest.approx(31 * 24 - 0.5)
    # In UTC the same instant is already December.
    assert energy.hours_left_in_month(datetime(2026, 12, 1, 4, 30, tzinfo=UTC), "UTC") == pytest.approx(31 * 24 - 4.5)


def test_hours_left_counts_real_hours_across_dst():
    # November 2026 in New York has the DST change on Nov 1 (one 25-hour day): 721 real hours in the month.
    start = datetime(2026, 11, 1, 4, 0, tzinfo=UTC)  # Nov 1 00:00 EDT
    assert energy.hours_left_in_month(start, "America/New_York") == pytest.approx(30 * 24 + 1)


def test_summary_projection_at_a_new_york_month_boundary():
    # 23:30 on Nov 30 in New York: November data counts, half an hour is left.
    at = datetime(2026, 12, 1, 4, 30, tzinfo=UTC)
    a = dev("dev_a", "gpu-server", last_metrics={"power_w": 2200.0})
    rows = [EnergyDaily(device_id="dev_a", day="2026-11-30", kwh=4.4, seconds=7200.0),
            EnergyDaily(device_id="dev_a", day="2026-12-01", kwh=9.9, seconds=3600.0)]  # not November
    out = build_summary([a], rows, {"dev_a": True}, 0.252, "USD", "America/New_York", at)
    t = out["totals"]
    assert t["month_kwh"] == pytest.approx(4.4)
    assert t["hours_left_in_month"] == pytest.approx(0.5)
    assert t["projection_kwh"] == pytest.approx(4.4 + 2.2 * 0.5)
    assert out["devices"][0]["projection_cost"] == pytest.approx(round((4.4 + 1.1) * 0.252, 2))


def test_summary_projection_not_enough_data():
    at = datetime(2026, 12, 11, 0, 0, tzinfo=UTC)
    a = dev("dev_a", "gpu-server")
    b = dev("dev_b", "notebook-1")
    rows = [EnergyDaily(device_id="dev_a", day="2026-12-10", kwh=0.1, seconds=1800.0)]
    out = build_summary([a, b], rows, {}, 0.252, "USD", "UTC", at)
    assert out["totals"]["projection_kwh"] is None and out["totals"]["projection_cost"] is None
    assert all(d["projection_kwh"] is None for d in out["devices"])
    # Once one device has an hour, the fleet projection adds the others' energy so far.
    rows.append(EnergyDaily(device_id="dev_b", day="2026-12-10", kwh=0.02, seconds=3600.0))
    out = build_summary([a, b], rows, {}, 0.252, "USD", "UTC", at)
    by_id = {d["device_id"]: d for d in out["devices"]}
    assert by_id["dev_a"]["projection_kwh"] is None
    assert by_id["dev_b"]["projection_kwh"] == pytest.approx(0.02 + 0.02 * 504, rel=1e-3)
    assert out["totals"]["projection_kwh"] == pytest.approx(0.1 + 0.02 + 0.02 * 504, rel=1e-3)


def test_period_uses_local_timezone():
    at = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)  # still Nov 30 in New York
    p = energy.period_for(at, "America/New_York")
    assert p.today == "2026-11-30" and p.month_prefix == "2026-11-" and p.days_in_month == 30


def test_smart_plug_mock_replaces_estimate():
    d = dev(power_source="smart_plug", power_source_config={"mock_watts": 412})
    assert energy.device_watts(d, 550) == 412
    d.power_source_config = {}
    assert energy.device_watts(d, 550) == 550
    d.power_source = "unknown"
    assert energy.device_watts(d, 550) == 550


def test_apply_metrics_records_source_and_estimate():
    d = dev(power_source="smart_plug", power_source_config={"mock_watts": 300})
    sample = MetricsSample.model_validate({
        "cpu": {"usage_percent": 5}, "memory": {"total_bytes": 1, "used_bytes": 0, "used_percent": 0},
        "gpus": [{"uuid": "GPU-1", "index": 0, "power_w": 100}]})
    data, power = apply_metrics(d, sample, datetime.now(UTC))
    assert power == 300
    assert data["power_estimate_w"] == 160 and data["power_source"] == "smart_plug"


async def test_meter_accumulates_per_local_day(app):
    meter = energy.EnergyMeter("UTC")
    d = dev()
    start = datetime(2026, 12, 16, 23, 59, 30, tzinfo=UTC)
    async with app.state.db.sessionmaker() as db:
        db.add(d)
        await db.commit()
        for i in range(5):  # 23:59:30 .. 00:00:30, 15 s apart, crossing midnight
            await meter.accumulate(db, d, 360.0, start + timedelta(seconds=15 * i))
        await db.commit()
        rows = {r.day: r.kwh for r in (await db.scalars(select(EnergyDaily))).all()}
    assert rows["2026-12-16"] == pytest.approx(360 * 30 / 3600 / 1000)
    assert rows["2026-12-17"] == pytest.approx(360 * 30 / 3600 / 1000)


# --- Summary ---


def test_build_summary_totals_costs_and_days():
    at = datetime(2026, 12, 11, 0, 0, tzinfo=UTC)
    a = dev("dev_a", "gpu-server", last_metrics={"power_w": 550.0})
    b = dev("dev_b", "notebook-1", last_metrics={"power_w": 20.0})
    rows = [EnergyDaily(device_id="dev_a", day="2026-12-10", kwh=13.2, seconds=24 * 3600.0),
            EnergyDaily(device_id="dev_a", day="2026-12-01", kwh=6.8, seconds=16 * 3600.0),
            EnergyDaily(device_id="dev_b", day="2026-12-10", kwh=0.4),
            EnergyDaily(device_id="dev_b", day="2026-11-30", kwh=1.0)]
    # A day still in progress is "today" only when it matches the local date.
    out = build_summary([a, b], rows, {"dev_a": True, "dev_b": False}, 0.252, "USD", "UTC", at)
    t = out["totals"]
    assert t["current_w"] == 550.0  # offline device contributes nothing
    assert t["today_kwh"] == 0
    assert t["month_kwh"] == pytest.approx(20.4)
    assert t["month_cost"] == pytest.approx(round(20.4 * 0.252, 2))
    # dev_a: 20 kWh over 40 measured hours = 0.5 kW for the 504 h left; dev_b has no measured time.
    assert t["projection_kwh"] == pytest.approx(20.0 + 0.5 * 504 + 0.4, rel=1e-3)
    assert out["devices"][0]["device_id"] == "dev_a" and out["devices"][1]["current_w"] is None
    assert len(out["days"]) == 30 and out["days"][-1]["day"] == "2026-12-11"
    by_day = {d["day"]: d["kwh"] for d in out["days"]}
    assert by_day["2026-12-10"] == pytest.approx(13.6) and by_day["2026-11-30"] == pytest.approx(1.0)


async def test_energy_summary_endpoint(app, client, admin):
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    async with app.state.db.sessionmaker() as db:
        db.add(dev())
        db.add(EnergyDaily(device_id="dev_a", day=today, kwh=2.5))
        await db.commit()
    data = (await client.get("/v1/energy/summary")).json()["data"]
    assert data["currency"] == "USD" and data["rate_per_kwh"] == 0.252 and data["timezone"] == "UTC"
    assert data["totals"]["today_kwh"] == 2.5 and data["totals"]["today_cost"] == 0.63
    assert data["devices"][0]["today_kwh"] == 2.5 and data["devices"][0]["online"] is False


# --- Settings ---


async def test_settings_defaults_and_status(client, admin):
    data = (await client.get("/v1/settings")).json()["data"]
    assert data["tariff"]["effective_per_kwh"] == 0.252
    assert data["thresholds"]["gpu_temp_critical"] == 85
    assert data["general"]["timezone"] == "UTC"
    assert data["push"] == {"enabled": False, "subscriptions": 0}
    assert data["simulator"] == {"enabled": False, "devices": 0}
    assert data["hiveos"]["mode"] in {"disabled", "mock", "live"}


async def test_tariff_update_changes_cost_and_is_audited(app, client, admin):
    r = await client.patch("/v1/settings/tariff", headers=csrf_headers(client),
                           json={"currency": "EUR", "supply_per_kwh": 0.15, "delivery_per_kwh": 0.1})
    assert r.status_code == 200, r.text
    summary = (await client.get("/v1/energy/summary")).json()["data"]
    assert summary["rate_per_kwh"] == 0.25 and summary["currency"] == "EUR"
    entry = (await client.get("/v1/audit", params={"action": "settings_update"})).json()["data"][0]
    assert entry["target"] == "tariff" and entry["details"]["currency"] == {"from": "USD", "to": "EUR"}


async def test_settings_validation(client, admin):
    h = csrf_headers(client)
    r = await client.patch("/v1/settings/thresholds", headers=h, json={"gpu_temp_warning": 90, "gpu_temp_critical": 85})
    assert r.status_code == 422
    r = await client.patch("/v1/settings/thresholds", headers=h, json={"disk_used_percent": 200})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["field"] == "disk_used_percent"
    r = await client.patch("/v1/settings/general", headers=h, json={"timezone": "Mars/Olympus"})
    assert r.status_code == 422
    detail = r.json()["error"]["details"][0]
    assert detail["field"] == "timezone" and "IANA" in detail["message"]
    assert r.json()["error"]["message"].startswith("timezone: Unknown time zone")
    r = await client.patch("/v1/settings/thresholds", headers=h, json={"gpu_temp_warning": 90, "gpu_temp_critical": 85})
    assert r.json()["error"]["details"][0]["field"] == "gpu_temp_critical"
    r = await client.patch("/v1/settings/tariff", headers=h, json={"bogus": 1})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["issue"] == "unknown_field"
    assert r.json()["error"]["details"][0]["message"] == "Unknown field"
    r = await client.patch("/v1/settings/tariff", headers=h, json={"supply_per_kwh": -1})
    detail = r.json()["error"]["details"][0]
    assert detail["field"] == "supply_per_kwh" and "greater than or equal to 0" in detail["message"]
    r = await client.patch("/v1/settings/nope", headers=h, json={})
    assert r.status_code == 404
    r = await client.patch("/v1/settings/tariff", json={"currency": "EUR"})  # no CSRF header
    assert r.status_code == 403


async def test_tariff_accepts_empty_optional_prices(client, admin):
    """Regression: a form with Supply and Delivery left empty must save (sent as "" or null)."""
    h = csrf_headers(client)
    r = await client.patch("/v1/settings/tariff", headers=h,
                           json={"currency": "USD", "effective_per_kwh": 0.2, "supply_per_kwh": "", "delivery_per_kwh": " "})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["supply_per_kwh"] is None and r.json()["data"]["delivery_per_kwh"] is None
    r = await client.patch("/v1/settings/tariff", headers=h,
                           json={"effective_per_kwh": 0.2, "supply_per_kwh": None, "delivery_per_kwh": None})
    assert r.status_code == 200, r.text
    assert (await client.get("/v1/energy/summary")).json()["data"]["rate_per_kwh"] == 0.2


async def test_timezone_update_moves_the_energy_meter(app, client, admin):
    r = await client.patch("/v1/settings/general", headers=csrf_headers(client), json={"timezone": "America/Sao_Paulo"})
    assert r.status_code == 200
    assert app.state.energy.timezone == "America/Sao_Paulo"
    assert (await client.get("/v1/energy/summary")).json()["data"]["timezone"] == "America/Sao_Paulo"


async def test_device_power_source_patch(app, client, admin):
    async with app.state.db.sessionmaker() as db:
        db.add(Device(id="dev_00000000000000000009", name="trading-pc", device_type="desktop", os="windows"))
        await db.commit()
    h = csrf_headers(client)
    r = await client.patch("/v1/devices/dev_00000000000000000009", headers=h,
                           json={"power_source": "smart_plug", "power_source_config": {"mock_watts": 140}})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["power_source"] == "smart_plug"
    assert r.json()["data"]["power_source_config"] == {"mock_watts": 140}
    r = await client.patch("/v1/devices/dev_00000000000000000009", headers=h, json={"power_source": "solar"})
    assert r.status_code == 422
    r = await client.patch("/v1/devices/dev_00000000000000000009", headers=h,
                           json={"power_source_config": {"mock_watts": -3}})
    assert r.status_code == 422
