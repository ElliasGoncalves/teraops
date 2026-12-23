"""GPU status per card (D-66): state from utilization and the Settings temperature limits, and busy in the last minute."""

from __future__ import annotations

from teraops.envelope import ApiError
from teraops.models import Device
from teraops.services import devices as svc
from teraops.services.settings_store import Thresholds

DEV = "dev_00000000000000000001"


def gpu(index: int, util: float | None, temp: float | None = 50, power: float | None = 100) -> dict:
    return {"uuid": f"GPU-test-{index}", "index": index, "name": "NVIDIA GeForce RTX 3070",
            "utilization_percent": util, "temperature_c": temp, "power_w": power}


def test_gpu_state_uses_utilization_then_temperature():
    t = Thresholds(gpu_temp_warning=75, gpu_temp_critical=82)
    assert svc.gpu_state(gpu(0, 5.0), t) == "idle"  # 5 % is still idle
    assert svc.gpu_state(gpu(0, 5.1), t) == "working"
    assert svc.gpu_state(gpu(0, 0.0, temp=75), t) == "idle"  # strictly above, like the alert rules
    assert svc.gpu_state(gpu(0, 0.0, temp=76), t) == "warning"  # an idle GPU that is hot is still shown hot
    assert svc.gpu_state(gpu(0, 99.0, temp=83), t) == "critical"
    assert svc.gpu_state(gpu(0, None, temp=None), t) == "unknown"
    # Defaults (80/85) when Settings were never saved.
    assert svc.gpu_state(gpu(0, 50.0, temp=81)) == "warning"


class FakeProm:
    def __init__(self, result: list | Exception) -> None:
        self.result = result
        self.queries: list[str] = []

    async def query(self, query):
        self.queries.append(query)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def add_device(app) -> None:
    async with app.state.db.sessionmaker() as s:
        s.add(Device(id=DEV, name="gpu-server", device_type="server", os="linux",
                     gpu_labels={"GPU-test-3": "render worker 1"},
                     last_metrics={"gpus": [gpu(0, 1.0, temp=40), gpu(3, 2.0, temp=60)]}))
        await s.commit()


async def test_summary_lists_each_gpu_with_label_and_state(app, client, admin):
    await add_device(app)
    s = (await client.get(f"/v1/devices/{DEV}")).json()["data"]["summary"]
    assert (s["gpu_temp_warning_c"], s["gpu_temp_critical_c"]) == (80, 85)
    assert [(g["index"], g["label"], g["state"]) for g in s["gpus"]] == [(0, "", "idle"), (3, "render worker 1", "idle")]
    assert s["gpus"][1]["power_w"] == 100
    listed = (await client.get("/v1/devices")).json()["data"][0]["summary"]
    assert [g["state"] for g in listed["gpus"]] == ["idle", "idle"]


async def test_gpu_activity_uses_the_last_minute(app, client, admin):
    await add_device(app)
    # GPU 3 is idle right now but worked within the last minute: it counts as busy.
    prom = FakeProm([{"metric": {"gpu_uuid": "GPU-test-0"}, "value": [1, "3.5"]},
                     {"metric": {"gpu_uuid": "GPU-test-3"}, "value": [1, "97"]}])
    app.state.prom = prom
    r = await client.get(f"/v1/devices/{DEV}/gpu-activity")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert (data["window_seconds"], data["busy_above_percent"], data["source"]) == (60, 5.0, "history")
    assert [(g["index"], g["busy"], g["max_utilization_percent"]) for g in data["gpus"]] == [(0, False, 3.5), (3, True, 97.0)]
    assert data["gpus"][1]["label"] == "render worker 1"
    assert prom.queries == [f'max_over_time(teraops_gpu_utilization_percent{{device_id="{DEV}"}}[60s])']


async def test_gpu_activity_falls_back_to_the_latest_sample(app, client, admin):
    await add_device(app)
    app.state.prom = FakeProm(ApiError("SERVICE_UNAVAILABLE", "Metrics store unavailable"))
    data = (await client.get(f"/v1/devices/{DEV}/gpu-activity")).json()["data"]
    assert data["source"] == "live"
    assert [g["busy"] for g in data["gpus"]] == [False, False]
    assert all(g["max_utilization_percent"] is None for g in data["gpus"])


async def test_gpu_activity_needs_a_session(client):
    assert (await client.get(f"/v1/devices/{DEV}/gpu-activity")).status_code == 401
