"""Physical disks: ingestion, stored inventory and SMART, series, the device views, history, thresholds and alerts."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from teraops.models import Device, DeviceDisk
from teraops.services import disks as disk_svc

from .conftest import csrf_headers
from .helpers import DISK_IDS, disk_sample, hello, physical_disk, sample, smart
from .test_agent_protocol import Env, env, wait_for  # noqa: F401 - env is a fixture
from .test_alerts import TOKEN, am_alert, notification


def send(env: Env, token: str, *samples: dict) -> None:
    with env.ws(token) as ws:
        ws.receive_json()
        ws.send_json(hello())
        for s in samples:
            ws.send_json({"type": "metrics", "data": s})
        expected = len(samples)
        assert wait_for(env, lambda: len(env.app.state.writer.find("teraops_cpu_usage_percent")) >= expected)


def test_disks_are_stored_and_shown_with_live_values(env):
    paired = env.pair()
    send(env, paired["device_token"], disk_sample())
    rows = env.query(select(DeviceDisk).order_by(DeviceDisk.name))
    assert [(r.disk_id, r.name, r.model, r.serial, r.disk_type, r.transport) for r in rows] == [
        (DISK_IDS[0], "sda", "Samsung SSD 870 EVO 1TB", "TESTSERIAL0001", "ssd", "sata"),
        (DISK_IDS[1], "sdb", "Samsung SSD 870 EVO 2TB", "TESTSERIAL0002", "ssd", "sata"),
    ]
    assert rows[0].mounts == ["/", "/boot/efi"] and rows[0].smart_ok_at is not None

    device = env.tc.get(f"/v1/devices/{paired['device_id']}").json()["data"]
    disks = device["disks"]
    assert [d["id"] for d in disks] == [DISK_IDS[0], DISK_IDS[1]]  # "/" first
    first = disks[0]
    assert first["present"] is True and first["kind_label"] == "SATA SSD" and first["health"] == "ok"
    assert first["serial"] == "TESTSERIAL0001" and first["size_bytes"] == 1_000_204_886_016
    assert first["io"]["write_iops"] == 30.0 and first["temperature_c"] == 34.0
    assert first["smart"]["power_on_hours"] == 8123
    assert device["summary"]["disk_count"] == 2
    assert device["summary"]["disk_max_temperature_c"] == 36.0
    assert device["summary"]["disks_unhealthy"] == 0

    live = env.tc.get(f"/v1/devices/{paired['device_id']}/disks").json()["data"]
    assert [u["name"] for u in live["top"]] == ["rsync", "teraops-postgres-1"]
    assert live["monitor"]["supported"] is True and len(live["disks"]) == 2


def test_disk_series_use_opaque_ids_never_serials(env):
    paired = env.pair()
    send(env, paired["device_token"], disk_sample())
    writer = env.app.state.writer
    dev = paired["device_id"]
    temp = writer.find("teraops_disk_temperature_celsius", device_id=dev, disk_id=DISK_IDS[0])
    assert temp and temp[0].value == 34.0 and temp[0].labels["disk_type"] == "ssd"
    assert writer.find("teraops_disk_write_iops", disk_id=DISK_IDS[0])[0].value == 30.0
    assert writer.find("teraops_disk_busy_percent", disk_id=DISK_IDS[0])[0].value == 10.0
    assert writer.find("teraops_disk_latency_milliseconds", disk_id=DISK_IDS[0])[0].value == 1.6
    assert not writer.find("teraops_disk_latency_milliseconds", disk_id=DISK_IDS[1])  # idle: no latency
    assert writer.find("teraops_disk_smart_passed", disk_id=DISK_IDS[0])[0].value == 1.0
    assert writer.find("teraops_disk_udma_crc_errors", disk_id=DISK_IDS[0])[0].value == 0.0
    assert writer.find("teraops_disk_smart_age_seconds", disk_id=DISK_IDS[0])
    assert writer.find("teraops_container_disk_write_bytes_per_second", container="teraops-postgres-1")[0].value == 3_145_728.0
    # Per-process I/O is a live snapshot only: no series carries a pid or process name.
    for s in writer.series:
        assert "pid" not in s.labels and s.labels.get("container") != "rsync"
        assert not any("TESTSERIAL" in v or "5002538f" in v for v in s.labels.values())


def test_nvme_counters_and_unhealthy_disks(env):
    paired = env.pair()
    bad = physical_disk(1, smart=smart(reallocated_sectors=8, pending_sectors=1, udma_crc_errors=17))
    nvme = physical_disk(2, smart={**physical_disk(2)["smart"], "critical_warning": 4})
    send(env, paired["device_token"], disk_sample([physical_disk(0), bad, nvme]))
    writer = env.app.state.writer
    assert writer.find("teraops_disk_nvme_critical_warning", disk_id=DISK_IDS[2])[0].value == 4.0
    assert writer.find("teraops_disk_nvme_percentage_used", disk_id=DISK_IDS[2])[0].value == 3.0
    assert writer.find("teraops_disk_pending_sectors", disk_id=DISK_IDS[1])[0].value == 1.0
    device = env.tc.get(f"/v1/devices/{paired['device_id']}").json()["data"]
    by_id = {d["id"]: d for d in device["disks"]}
    assert by_id[DISK_IDS[1]]["health"] == "warning"
    assert by_id[DISK_IDS[1]]["health_reasons"] == ["8 reallocated sectors", "1 pending sectors"]
    assert by_id[DISK_IDS[2]]["health"] == "failed" and by_id[DISK_IDS[2]]["kind_label"] == "NVMe"
    assert device["summary"]["disks_unhealthy"] == 2


def test_standby_and_unavailable_keep_the_last_values(env):
    paired = env.pair()
    first = disk_sample([physical_disk(1, smart=smart(udma_crc_errors=17))])
    standby = disk_sample([physical_disk(1, smart=smart(state="standby", udma_crc_errors=17,
                                                         checked_at="2026-12-21T10:10:00Z"))])
    broken = disk_sample([physical_disk(1, smart={"state": "unavailable", "reason": "error",
                                                  "hint": "could not read smartctl output",
                                                  "checked_at": "2026-12-21T10:20:00Z"})])
    send(env, paired["device_token"], first, standby, broken)
    row = env.query(select(DeviceDisk))[0]
    assert row.smart["state"] == "unavailable" and row.smart["reason"] == "error"
    assert row.smart["udma_crc_errors"] == 17 and row.smart["collected_at"] == "2026-12-21T10:00:00Z"
    # The standby check counted as a successful check; the failed read did not.
    assert row.smart_ok_at.isoformat().startswith("2026-12-21T10:10:00")
    # SMART gauges are only sent from ok or standby snapshots.
    crc = env.app.state.writer.find("teraops_disk_udma_crc_errors", disk_id=DISK_IDS[1])
    assert len(crc) == 2


def test_disk_that_disappears_stays_listed(env):
    paired = env.pair()
    send(env, paired["device_token"], disk_sample(), disk_sample([physical_disk(0)]))
    disks = env.tc.get(f"/v1/devices/{paired['device_id']}").json()["data"]["disks"]
    assert [(d["id"], d["present"]) for d in disks] == [(DISK_IDS[0], True), (DISK_IDS[1], False)]
    assert disks[1]["temperature_c"] is None and disks[1]["io"] is None


def test_old_agent_without_disks_still_works(env):
    paired = env.pair()
    send(env, paired["device_token"], sample())
    device = env.tc.get(f"/v1/devices/{paired['device_id']}").json()["data"]
    assert device["disks"] == [] and device["summary"]["disk_count"] == 0
    assert device["summary"]["disk_max_temperature_c"] is None


def test_bad_disk_entries_are_rejected(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        ws.receive_json()
        ws.send_json({"type": "metrics", "data": disk_sample([physical_disk(0, id="sda")])})
        reply = ws.receive_json()
        assert reply["type"] == "error"
    assert env.query(select(DeviceDisk)) == []


def test_removing_a_device_removes_its_disks(env):
    paired = env.pair()
    send(env, paired["device_token"], disk_sample())
    device_id = paired["device_id"]
    headers = {**env.csrf, "X-Step-Up-Token": env.step_up("remove_device", device_id)}
    assert env.tc.delete(f"/v1/devices/{device_id}", headers=headers).status_code == 200
    assert env.query(select(DeviceDisk)) == []


# --- History ---


class FakeProm:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def query_range(self, query, start, end, step):
        self.queries.append(query)
        return [{"metric": {"disk_id": DISK_IDS[0], "direction": "read", "device_id": "x"}, "values": [[1, "2.5"]]}]


async def test_disk_history_templates_filter_by_disk(app, client, admin):
    prom = FakeProm()
    app.state.prom = prom
    dev = "dev_00000000000000000001"
    async with app.state.db.sessionmaker() as s:
        s.add(Device(id=dev, name="gpu-server", device_type="server", os="linux"))
        await s.commit()
    r = await client.get(f"/v1/devices/{dev}/history", params={"metric": "disk_throughput", "range": "1h",
                                                                "disk": DISK_IDS[0]})
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert body["unit"] == "bytes_per_second"
    assert body["series"][0]["labels"] == {"disk_id": DISK_IDS[0], "direction": "read"}
    assert f'disk_id="{DISK_IDS[0]}"' in prom.queries[0] and "teraops_disk_write_bytes_per_second" in prom.queries[0]
    for metric in ("disk_temperature", "disk_iops", "disk_busy", "container_disk_io"):
        assert (await client.get(f"/v1/devices/{dev}/history", params={"metric": metric})).status_code == 200
    # Anything but a disk id is refused before it can reach PromQL.
    r = await client.get(f"/v1/devices/{dev}/history", params={"metric": "disk_busy", "disk": 'x"} or vector(1)'})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "disk"


# --- Thresholds ---


async def test_disk_temperature_thresholds(client, admin):
    data = (await client.get("/v1/settings")).json()["data"]["thresholds"]
    assert (data["disk_hdd_temp_warning"], data["disk_hdd_temp_critical"]) == (50, 55)
    assert (data["disk_ssd_temp_warning"], data["disk_ssd_temp_critical"]) == (65, 70)
    assert (data["disk_nvme_temp_warning"], data["disk_nvme_temp_critical"]) == (70, 75)
    h = csrf_headers(client)
    r = await client.patch("/v1/settings/thresholds", headers=h, json={"disk_hdd_temp_warning": 48,
                                                                        "disk_hdd_temp_critical": 52})
    assert r.status_code == 200, r.text
    r = await client.patch("/v1/settings/thresholds", headers=h, json={"disk_nvme_temp_warning": 80,
                                                                        "disk_nvme_temp_critical": 78})
    assert r.status_code == 422
    detail = r.json()["error"]["details"][0]
    assert detail["field"] == "disk_nvme_temp_critical"
    assert detail["message"] == "Must be above the NVMe temperature warning"


def test_temperature_levels_follow_the_saved_thresholds(env):
    """Disk cards and the device card colour temperatures by the Settings thresholds for each disk's type (D-63)."""
    paired = env.pair()
    dev = paired["device_id"]
    hdd = physical_disk(1, type="hdd", model="WDC WD80EFZZ", temperature_c=47.0)
    nvme = physical_disk(2, temperature_c=60.0)
    send(env, paired["device_token"], disk_sample([physical_disk(0), hdd, nvme]))

    def views():
        disks = {d["id"]: d for d in env.tc.get(f"/v1/devices/{dev}/disks").json()["data"]["disks"]}
        card = next(d for d in env.tc.get("/v1/devices").json()["data"] if d["id"] == dev)["summary"]
        return disks, card

    disks, card = views()
    assert (disks[DISK_IDS[1]]["temp_warning_c"], disks[DISK_IDS[1]]["temp_critical_c"]) == (50, 55)
    assert (disks[DISK_IDS[2]]["temp_warning_c"], disks[DISK_IDS[2]]["temp_critical_c"]) == (70, 75)
    assert {k: d["temperature_level"] for k, d in disks.items()} == {
        DISK_IDS[0]: "ok", DISK_IDS[1]: "ok", DISK_IDS[2]: "ok"}
    assert card["disk_max_temperature_c"] == 60.0 and card["disk_temperature_level"] == "ok"

    r = env.tc.patch("/v1/settings/thresholds", headers=env.csrf, json={
        "disk_hdd_temp_warning": 45, "disk_hdd_temp_critical": 52,
        "disk_nvme_temp_warning": 55, "disk_nvme_temp_critical": 58})
    assert r.status_code == 200, r.text
    disks, card = views()
    assert (disks[DISK_IDS[1]]["temp_warning_c"], disks[DISK_IDS[1]]["temp_critical_c"]) == (45, 52)
    assert disks[DISK_IDS[1]]["temperature_level"] == "warning"   # HDD 47 > 45
    assert disks[DISK_IDS[2]]["temperature_level"] == "critical"  # NVMe 60 > 58
    assert disks[DISK_IDS[0]]["temperature_level"] == "ok"        # SATA SSD 34, SSD limits unchanged
    assert card["disk_temperature_level"] == "critical"
    detail = env.tc.get(f"/v1/devices/{dev}").json()["data"]
    assert detail["summary"]["disk_temperature_level"] == "critical"
    assert {d["id"]: d["temperature_level"] for d in detail["disks"]}[DISK_IDS[1]] == "warning"


def test_worst_level_wins_over_the_hottest_disk():
    t = disk_svc.Thresholds(disk_hdd_temp_warning=45, disk_hdd_temp_critical=52)
    m = {"physical_disks": [{"type": "hdd", "temperature_c": 53.0}, {"type": "nvme", "temperature_c": 60.0}]}
    fields = disk_svc.summary_fields(m, t)
    assert fields["disk_max_temperature_c"] == 60.0 and fields["disk_temperature_level"] == "critical"
    assert disk_svc.temp_level(70.0, "nvme", None) == "ok"      # strictly above, like the alert rules
    assert disk_svc.temp_level(70.1, "nvme", None) == "warning"
    assert disk_svc.temp_level(None, "hdd", t) == "ok"
    assert disk_svc.summary_fields({}, t)["disk_temperature_level"] == "ok"


def test_status_tick_writes_disk_thresholds(env):
    from teraops.services import status

    env.run(status.tick, env.app)
    names = {s.labels["name"] for s in env.app.state.writer.find("teraops_alert_threshold")}
    assert {"disk_hdd_temp_warning", "disk_ssd_temp_critical", "disk_nvme_temp_warning"} <= names


# --- Alerts ---


async def test_disk_alert_names_the_disk(app, client, admin):
    dev = "dev_00000000000000000001"
    async with app.state.db.sessionmaker() as s:
        s.add(Device(id=dev, name="backup-box", device_type="server", os="linux"))
        s.add(DeviceDisk(device_id=dev, disk_id=DISK_IDS[1], name="sdb", model="WDC WD40EFRX-68N32N0",
                         serial="WD-TESTSERIAL0002", disk_type="hdd", transport="sata", mounts=["/backup"], smart={}))
        await s.commit()
    alert = am_alert(name="DiskCrcErrorsIncreasing", fp="d15c0000000000aa", device_id=dev, severity="warning",
                     disk_id=DISK_IDS[1])
    alert["labels"].pop("gpu_index")
    alert["annotations"]["summary"] = "UDMA CRC errors rose to 18 within the last hour"
    r = await client.post("/v1/alerts/webhook", json=notification(alert), headers=TOKEN)
    assert r.status_code == 200, r.text
    item = (await client.get("/v1/alerts")).json()["data"][0]
    assert item["title"] == "Disk CRC errors increasing"
    assert item["summary"] == "WDC WD40EFRX-68N32N0 (/backup): UDMA CRC errors rose to 18 within the last hour"
    assert item["labels"]["disk"] == "WDC WD40EFRX-68N32N0 (/backup)"
    assert item["labels"]["disk_id"] == DISK_IDS[1]
    assert "TESTSERIAL" not in str(item)


# --- Health rules ---


@pytest.mark.parametrize(("smart_values", "expected"), [
    ({}, "unknown"),
    ({"state": "pending"}, "unknown"),
    ({"state": "unavailable", "reason": "usb_bridge"}, "unknown"),
    ({"state": "ok", "passed": True, "reallocated_sectors": 0}, "ok"),
    ({"state": "standby", "passed": True, "pending_sectors": 2}, "warning"),
    ({"state": "ok", "passed": False}, "failed"),
    ({"state": "ok", "passed": True, "critical_warning": 1}, "failed"),
    ({"state": "ok", "passed": True, "percentage_used": 104}, "warning"),
])
def test_health_rules(smart_values, expected):
    assert disk_svc.health(smart_values)[0] == expected


def test_kind_labels():
    assert disk_svc.kind_label("ssd", "sata") == "SATA SSD"
    assert disk_svc.kind_label("hdd", "sata") == "HDD"
    assert disk_svc.kind_label("nvme", "nvme") == "NVMe"
    assert disk_svc.kind_label("ssd", "usb") == "USB SSD"
