"""GPU service labels: stored per device and GPU UUID, edited by the admin, pre-filled by the simulator."""

from __future__ import annotations

from teraops.models import Device

from .conftest import client_for, csrf_headers, run_setup
from .helpers import GPU_UUIDS, gpu
from .test_simulator import SIM, pair_simulated, sim_app  # noqa: F401 - fixture

DEV = "dev_00000000000000000042"


async def add_gpu_device(app, simulated: bool = False) -> None:
    async with app.state.db.sessionmaker() as db:
        db.add(Device(id=DEV, name="gpu-server", device_type="server", os="linux", simulated=simulated,
                      last_metrics={"gpus": [gpu(0), gpu(1), gpu(2)]}))
        await db.commit()


async def test_labels_are_keyed_by_uuid_and_merged(app, client, admin):
    await add_gpu_device(app)
    h = csrf_headers(client)
    r = await client.patch(f"/v1/devices/{DEV}", headers=h, json={"gpu_labels": {GPU_UUIDS[2]: "  Tributune   worker 1 "}})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["gpu_labels"] == {GPU_UUIDS[2]: "Tributune worker 1"}
    r = await client.patch(f"/v1/devices/{DEV}", headers=h, json={"gpu_labels": {GPU_UUIDS[0]: "Teralink STT"}})
    assert r.json()["data"]["gpu_labels"] == {GPU_UUIDS[2]: "Tributune worker 1", GPU_UUIDS[0]: "Teralink STT"}
    # Empty or null removes one label and keeps the others.
    r = await client.patch(f"/v1/devices/{DEV}", headers=h, json={"gpu_labels": {GPU_UUIDS[2]: "", GPU_UUIDS[0]: None}})
    assert r.json()["data"]["gpu_labels"] == {}
    entry = (await client.get("/v1/audit", params={"action": "device_update"})).json()["data"][0]
    assert entry["details"]["gpu_labels"] == {}


async def test_labels_survive_a_change_of_gpu_order(app, client, admin):
    """Labels follow the card, not its index: after a reorder the label stays with the same UUID."""
    await add_gpu_device(app)
    h = csrf_headers(client)
    await client.patch(f"/v1/devices/{DEV}", headers=h, json={"gpu_labels": {GPU_UUIDS[1]: "LLM"}})
    async with app.state.db.sessionmaker() as db:
        d = await db.get(Device, DEV)
        swapped = [dict(gpu(1), index=0), dict(gpu(0), index=1)]
        d.last_metrics = {"gpus": swapped}
        await db.commit()
    data = (await client.get(f"/v1/devices/{DEV}")).json()["data"]
    by_uuid = {g["uuid"]: g["index"] for g in data["metrics"]["gpus"]}
    assert data["gpu_labels"] == {GPU_UUIDS[1]: "LLM"} and by_uuid[GPU_UUIDS[1]] == 0


async def test_label_validation(app, client, admin):
    await add_gpu_device(app)
    h = csrf_headers(client)
    r = await client.patch(f"/v1/devices/{DEV}", headers=h, json={"gpu_labels": {"GPU-not-on-this-device": "x"}})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["issue"] == "unknown_gpu"
    r = await client.patch(f"/v1/devices/{DEV}", headers=h, json={"gpu_labels": {GPU_UUIDS[0]: "x" * 49}})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["message"] == "At most 48 characters"
    r = await client.patch(f"/v1/devices/{DEV}", headers=h, json={"gpu_labels": {"bad uuid!": "x"}})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["message"] == "Not a GPU UUID"


async def test_simulator_prefills_labels_once(sim_app, clock):
    async with client_for(sim_app) as c:
        await run_setup(c, clock)
        device_id = await pair_simulated(c)
        async with sim_app.state.db.sessionmaker() as db:
            d = await db.get(Device, device_id)
            d.last_metrics = {"gpus": [gpu(0), gpu(1)]}
            await db.commit()
        body = {"device_id": device_id, "labels": {GPU_UUIDS[0]: "Teralink STT", GPU_UUIDS[1]: "spare"}}
        assert (await c.post("/v1/internal/simulator/gpu-labels", json=body)).status_code == 401
        r = await c.post("/v1/internal/simulator/gpu-labels", headers=SIM, json=body)
        assert r.status_code == 200 and r.json()["data"]["applied"] is True
        # The admin's edits win: a second pre-fill changes nothing.
        await c.patch(f"/v1/devices/{device_id}", headers=csrf_headers(c), json={"gpu_labels": {GPU_UUIDS[1]: "LLM"}})
        r = await c.post("/v1/internal/simulator/gpu-labels", headers=SIM, json=body)
        assert r.json()["data"]["applied"] is False
        assert r.json()["data"]["gpu_labels"] == {GPU_UUIDS[0]: "Teralink STT", GPU_UUIDS[1]: "LLM"}


async def test_simulator_cannot_label_real_devices(sim_app, clock):
    await add_gpu_device(sim_app, simulated=False)
    async with client_for(sim_app) as c:
        r = await c.post("/v1/internal/simulator/gpu-labels", headers=SIM,
                         json={"device_id": DEV, "labels": {GPU_UUIDS[0]: "x"}})
        assert r.status_code == 404
