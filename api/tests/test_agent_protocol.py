"""Pairing, the agent WebSocket, signed commands, results, metrics ingestion and reports."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from starlette.websockets import WebSocketDisconnect

from teraops.db import Database
from teraops.main import create_app
from teraops.models import AuditEntry, Command, Device, PairingCode
from teraops.services.remote_write import MemoryWriter
from teraops.services.signing import verify

from .conftest import PASSWORD, make_settings
from .helpers import GPU_UUIDS, hello, sample


class Env:
    """A running app (TestClient thread) with an admin signed in."""

    def __init__(self, clock, db_path) -> None:
        self.settings = make_settings(database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.db = Database(self.settings.database_url)
        self.app = create_app(self.settings, self.db)
        self.app.state.writer = MemoryWriter()
        self.clock = clock
        self.tc = TestClient(self.app, base_url="https://localhost", client=("127.0.0.1", 50000))

    def __enter__(self):
        self.tc.__enter__()
        self.tc.portal.call(self.db.create_all)
        r = self.tc.post("/v1/setup/start", json={"username": "admin", "password": PASSWORD})
        start = r.json()["data"]
        self.secret = start["totp_secret"]
        r = self.tc.post("/v1/setup/complete", json={"enrolment_token": start["enrolment_token"],
                                                     "totp_code": self.clock.code(self.secret)})
        assert r.status_code == 200, r.text
        return self

    def __exit__(self, *exc):
        self.tc.__exit__(*exc)

    @property
    def csrf(self) -> dict:
        return {"X-CSRF-Token": self.tc.cookies.get("teraops_csrf")}

    def run(self, fn, *args):
        return self.tc.portal.call(fn, *args)

    def query(self, statement):
        async def _q():
            async with self.db.sessionmaker() as s:
                return (await s.scalars(statement)).all()

        return self.run(_q)

    def execute(self, statement):
        async def _x():
            async with self.db.sessionmaker() as s:
                await s.execute(statement)
                await s.commit()

        return self.run(_x)

    def pairing_code(self, name="gpu-server") -> str:
        r = self.tc.post("/v1/devices/pairing-codes", json={"name": name, "device_type": "server"}, headers=self.csrf)
        assert r.status_code == 201, r.text
        return r.json()["data"]["code"]

    def pair(self, name="gpu-server") -> dict:
        r = self.tc.post("/v1/agent/pair", json={"code": self.pairing_code(name), "hostname": "gpu-host",
                                                  "os": "linux", "agent_version": "0.1.0"})
        assert r.status_code == 201, r.text
        return r.json()["data"]

    def ws(self, token: str):
        return self.tc.websocket_connect("/v1/agent/ws", headers={"Authorization": f"Bearer {token}"})

    def step_up(self, action: str, target: str) -> str:
        r = self.tc.post("/v1/auth/step-up", headers=self.csrf, json={
            "password": PASSWORD, "totp_code": self.clock.code(self.secret), "action": action, "target": target})
        assert r.status_code == 200, r.text
        return r.json()["data"]["step_up_token"]

    def act(self, device_id: str, action: str, params: dict, step_up: bool = True):
        headers = dict(self.csrf)
        if step_up:
            headers["X-Step-Up-Token"] = self.step_up(action, device_id)
        return self.tc.post(f"/v1/devices/{device_id}/actions", json={"action": action, "params": params},
                            headers=headers)


@pytest.fixture
def env(clock, tmp_path):
    with Env(clock, tmp_path / "teraops.db") as e:
        yield e


def connect_and_report(ws, actions=None, gpus=2, gpu_temp=60.0):
    welcome = ws.receive_json()
    assert welcome["type"] == "welcome"
    ws.send_json(hello(actions))
    ws.send_json({"type": "metrics", "data": sample(gpus=gpus, gpu_temp=gpu_temp)})
    return welcome


def wait_for(env: Env, predicate, attempts: int = 50):
    import time

    for _ in range(attempts):
        if predicate():
            return True
        time.sleep(0.02)
    return False


# --- Pairing ---


def test_pairing_code_is_single_use(env):
    code = env.pairing_code()
    r = env.tc.post("/v1/agent/pair", json={"code": code.lower().replace("-", ""), "os": "linux"})
    assert r.status_code == 201
    data = r.json()["data"]
    assert data["device_id"].startswith("dev_") and len(data["device_token"]) > 30
    assert data["server_public_key"] == env.app.state.signer.public_key
    r = env.tc.post("/v1/agent/pair", json={"code": code, "os": "linux"})
    assert r.status_code == 401


def test_pairing_code_expires(env):
    code = env.pairing_code()
    env.execute(update(PairingCode).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    r = env.tc.post("/v1/agent/pair", json={"code": code, "os": "linux"})
    assert r.status_code == 401


def test_pairing_code_needs_login(env):
    env.tc.cookies.clear()
    r = env.tc.post("/v1/devices/pairing-codes", json={"name": "x"})
    assert r.status_code == 401


def test_pairing_response_includes_install_commands(env):
    r = env.tc.post("/v1/devices/pairing-codes", json={"name": "notebook-1", "device_type": "notebook"},
                    headers=env.csrf)
    data = r.json()["data"]
    assert data["code"] in data["install"]["linux"] and data["code"] in data["install"]["windows"]


def test_device_token_stored_hashed(env):
    paired = env.pair()
    device = env.query(select(Device))[0]
    assert device.token_hash != paired["device_token"] and len(device.token_hash) == 64


# --- WebSocket ---


def test_ws_rejects_bad_token(env):
    with pytest.raises(WebSocketDisconnect) as info:
        with env.ws("not-a-token") as ws:
            ws.receive_json()
    assert info.value.code == 4401


def test_metrics_and_hello_are_ingested(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        connect_and_report(ws)
        ws.send_json({"type": "ping"})
        assert wait_for(env, lambda: env.app.state.writer.find("teraops_gpu_temperature_celsius"))
        r = env.tc.get(f"/v1/devices/{paired['device_id']}")
        device = r.json()["data"]
        assert device["online"] is True
        assert device["summary"]["gpu_count"] == 2
        assert device["capabilities"]["dry_run"] is True
        assert "set_power_limit" in device["capabilities"]["actions"]
        # 2 GPUs x 100 W + 35 W CPU package + 60 W server baseline
        assert device["summary"]["power_w"] == 295.0
    writer = env.app.state.writer
    temps = writer.find("teraops_gpu_temperature_celsius", device_id=paired["device_id"])
    assert {s.labels["gpu_uuid"] for s in temps} == set(GPU_UUIDS[:2])
    assert writer.find("teraops_device_power_watts")[0].value == 295.0
    assert writer.find("teraops_service_up", service="ollama")[0].value == 1.0
    # After disconnect the device is offline.
    r = env.tc.get("/v1/devices")
    assert r.json()["data"][0]["online"] is False


def test_invalid_message_is_answered_not_fatal(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        ws.receive_json()
        ws.send_text("{not json")
        assert ws.receive_json()["type"] == "error"
        bad = sample()
        bad["gpus"][0]["temperature_c"] = 999
        ws.send_json({"type": "metrics", "data": bad})
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "launch_missiles"})
        assert ws.receive_json()["type"] == "error"


def test_updates_report_tracks_first_seen(env):
    paired = env.pair()
    report = {"type": "report", "data": {
        "inventory": {"cpu_model": "AMD Ryzen 9", "os_name": "Ubuntu 24.04"},
        "updates": {"source": "apt", "items": [
            {"name": "openssl", "category": "security", "description": "Secure Sockets Layer toolkit - cryptographic utility",
             "version": "3.0.13-0ubuntu3.5", "current_version": "3.0.13-0ubuntu3.4", "source": "noble-security"},
            {"name": "nvidia-driver-550", "category": "driver", "held": True, "protected": True},
            {"name": "vim", "category": "other"},
            {"name": "linux-image-generic", "category": "security", "protected": True},
        ]}}}
    with env.ws(paired["device_token"]) as ws:
        ws.receive_json()
        ws.send_json(report)
        ws.send_json({"type": "ping"})
        assert wait_for(env, lambda: env.query(select(Device))[0].updates.get("total") == 4)
    device = env.tc.get(f"/v1/devices/{paired['device_id']}").json()["data"]
    assert device["updates"]["counts"] == {"security": 2, "driver": 1, "feature": 0, "other": 1}
    assert device["inventory"]["cpu_model"] == "AMD Ryzen 9"
    first = device["updates"]["items"][0]
    assert first["description"] == "Secure Sockets Layer toolkit - cryptographic utility"
    assert (first["current_version"], first["version"], first["source"]) == \
        ("3.0.13-0ubuntu3.4", "3.0.13-0ubuntu3.5", "noble-security")
    # Older agents send neither field: they default to empty strings.
    assert device["updates"]["items"][2]["source"] == "" and device["updates"]["items"][2]["current_version"] == ""
    # Agent 0.2.2 tells real holds from protected packages; older agents send only "held".
    by_name = {u["name"]: u for u in device["updates"]["items"]}
    assert (by_name["nvidia-driver-550"]["held"], by_name["nvidia-driver-550"]["protected"]) == (True, True)
    assert (by_name["linux-image-generic"]["held"], by_name["linux-image-generic"]["protected"]) == (False, True)
    assert by_name["vim"]["protected"] is False
    first_seen = first["first_seen"]
    # A second report keeps first_seen for the same package.
    with env.ws(paired["device_token"]) as ws:
        ws.receive_json()
        ws.send_json(report)
        ws.send_json({"type": "ping"})
        wait_for(env, lambda: False, attempts=5)
    device = env.tc.get(f"/v1/devices/{paired['device_id']}").json()["data"]
    assert device["updates"]["items"][0]["first_seen"] == first_seen


# --- Actions ---


def test_power_limit_action_full_flow(env):
    paired = env.pair()
    device_id = paired["device_id"]
    with env.ws(paired["device_token"]) as ws:
        connect_and_report(ws)
        ws.send_json({"type": "ping"})
        assert wait_for(env, lambda: env.query(select(Device))[0].last_metrics.get("gpus"))
        r = env.act(device_id, "set_power_limit", {"gpu_uuid": GPU_UUIDS[1], "watts": 150})
        assert r.status_code == 202, r.text
        cmd = r.json()["data"]
        assert cmd["status"] == "sent"
        msg = ws.receive_json()
        assert msg["type"] == "command"
        body = verify(paired["server_public_key"], msg["payload"], msg["signature"])
        assert body["action"] == "set_power_limit" and body["device_id"] == device_id
        assert body["params"] == {"gpu_uuid": GPU_UUIDS[1], "watts": 150}
        assert body["expires_at"] - body["issued_at"] == env.settings.command_ttl_seconds
        assert len(body["nonce"]) == 32
        # Tampered payload does not verify.
        with pytest.raises(Exception):
            verify(paired["server_public_key"], msg["payload"][:-2] + "AA", msg["signature"])
        ws.send_json({"type": "result", "command_id": body["id"], "status": "succeeded", "dry_run": True,
                      "message": "would run: nvidia-smi -i GPU-... -pl 150",
                      "details": {"commands": ["nvidia-smi -i GPU-... -pl 150"]}})
        ws.send_json({"type": "ping"})
        assert wait_for(env, lambda: env.query(select(Command))[0].status == "dry_run")
    # The audit entry keeps the exact command lines, even when the agent had to shorten the message.
    entry = env.query(select(AuditEntry).where(AuditEntry.action == "action_set_power_limit_result"))[0]
    assert entry.details["commands"] == ["nvidia-smi -i GPU-... -pl 150"]
    r = env.tc.get(f"/v1/commands/{cmd['id']}")
    assert r.json()["data"]["status"] == "dry_run" and r.json()["data"]["dry_run"] is True
    actions = [(a.action, a.result) for a in env.query(select(AuditEntry).order_by(AuditEntry.ts))]
    assert ("action_set_power_limit", "requested") in actions
    assert ("action_set_power_limit_result", "dry_run") in actions
    r = env.tc.get(f"/v1/devices/{device_id}/commands")
    assert len(r.json()["data"]) == 1


def test_action_requires_step_up(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        connect_and_report(ws)
        r = env.act(paired["device_id"], "reboot", {}, step_up=False)
        assert r.status_code == 403 and r.json()["error"]["code"] == "STEP_UP_REQUIRED"
        # A token for another device does not work.
        token = env.step_up("reboot", "dev_00000000000000000000")
        r = env.tc.post(f"/v1/devices/{paired['device_id']}/actions", json={"action": "reboot"},
                        headers={**env.csrf, "X-Step-Up-Token": token})
        assert r.status_code == 403


def test_action_not_in_device_allowlist(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        connect_and_report(ws, actions=["set_power_limit"])
        ws.send_json({"type": "ping"})
        wait_for(env, lambda: env.query(select(Device))[0].capabilities.get("actions") == ["set_power_limit"])
        r = env.act(paired["device_id"], "shutdown", {})
        assert r.status_code == 403
        assert "does not allow" in r.json()["error"]["message"]
    denied = [a for a in env.query(select(AuditEntry)) if a.result == "denied"]
    assert denied and denied[0].action == "action_shutdown"


def test_power_limit_out_of_range_rejected(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        connect_and_report(ws)
        ws.send_json({"type": "ping"})
        wait_for(env, lambda: env.query(select(Device))[0].last_metrics.get("gpus"))
        r = env.act(paired["device_id"], "set_power_limit", {"gpu_uuid": GPU_UUIDS[0], "watts": 400})
        assert r.status_code == 422
        r = env.act(paired["device_id"], "set_power_limit", {"gpu_uuid": "GPU-unknown", "watts": 150})
        assert r.status_code == 422
        r = env.act(paired["device_id"], "restart_service", {"name": "sshd"})
        assert r.status_code == 422


def test_action_on_offline_device_conflicts(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        connect_and_report(ws)
        ws.send_json({"type": "ping"})
        wait_for(env, lambda: env.query(select(Device))[0].capabilities.get("actions"))
    r = env.act(paired["device_id"], "reboot", {})
    assert r.status_code == 409


def test_unknown_action_rejected_before_step_up(env):
    paired = env.pair()
    r = env.tc.post(f"/v1/devices/{paired['device_id']}/actions", json={"action": "run_shell", "params": {"cmd": "ls"}},
                    headers=env.csrf)
    assert r.status_code == 422


def test_fleet_reduce_all_gpus(env):
    a, b = env.pair("gpu-a"), env.pair("gpu-b")
    with env.ws(a["device_token"]) as wa, env.ws(b["device_token"]) as wb:
        connect_and_report(wa)
        connect_and_report(wb, actions=["reboot"])  # b does not allow it
        wa.send_json({"type": "ping"})
        wb.send_json({"type": "ping"})
        wait_for(env, lambda: all(d.last_metrics.get("gpus") for d in env.query(select(Device))))
        token = env.step_up("reduce_all_gpus", "fleet")
        r = env.tc.post("/v1/actions/reduce-all-gpus", json={"percent": 80},
                        headers={**env.csrf, "X-Step-Up-Token": token})
        assert r.status_code == 202
        cmds = r.json()["data"]["commands"]
        assert [c["device_id"] for c in cmds] == [a["device_id"]]
        msg = wa.receive_json()
        assert verify(a["server_public_key"], msg["payload"], msg["signature"])["params"] == {"percent": 80}


def test_new_connection_replaces_old(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as first:
        first.receive_json()
        with env.ws(paired["device_token"]) as second:
            second.receive_json()
            with pytest.raises(WebSocketDisconnect) as info:
                first.receive_json()
            assert info.value.code == 4409


def test_remove_device_disconnects_agent(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        ws.receive_json()
        r = env.tc.delete(f"/v1/devices/{paired['device_id']}", headers=env.csrf)
        assert r.status_code == 403
        token = env.step_up("remove_device", paired["device_id"])
        r = env.tc.delete(f"/v1/devices/{paired['device_id']}", headers={**env.csrf, "X-Step-Up-Token": token})
        assert r.status_code == 200
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert env.tc.get("/v1/devices").json()["data"] == []
    # The old token no longer authenticates.
    with pytest.raises(WebSocketDisconnect):
        with env.ws(paired["device_token"]) as ws:
            ws.receive_json()


def test_rename_and_tag_device(env):
    paired = env.pair()
    r = env.tc.patch(f"/v1/devices/{paired['device_id']}", json={"name": "GPU Server", "tags": ["AI", "lab"],
                                                                  "baseline_watts": 75}, headers=env.csrf)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["name"] == "GPU Server" and data["tags"] == ["ai", "lab"] and data["baseline_watts"] == 75
    r = env.tc.patch(f"/v1/devices/{paired['device_id']}", json={"tags": ["bad tag!"]}, headers=env.csrf)
    assert r.status_code == 422


def test_status_tick_writes_up_and_thresholds(env):
    from teraops.services import status

    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        connect_and_report(ws)
        ws.send_json({"type": "ping"})
        wait_for(env, lambda: env.query(select(Device))[0].last_metrics.get("gpus"))
        series = env.run(status.tick, env.app)
    up = [s for s in series if s.name == "teraops_device_up"]
    assert up[0].value == 1.0 and up[0].labels["device_type"] == "server"
    names = {s.labels["name"] for s in series if s.name == "teraops_alert_threshold"}
    assert {"gpu_temp_warning", "gpu_temp_critical"} <= names
    series = env.run(status.tick, env.app)
    assert [s for s in series if s.name == "teraops_device_up"][0].value == 0.0


def test_messages_are_size_limited(env):
    paired = env.pair()
    with env.ws(paired["device_token"]) as ws:
        ws.receive_json()
        ws.send_text(json.dumps({"type": "ping", "pad": "x" * (600 * 1024)}))
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
        assert info.value.code == 1009


def test_pairing_code_status_reports_use(env):
    r = env.tc.post("/v1/devices/pairing-codes", json={"name": "rig-x", "device_type": "server"}, headers=env.csrf)
    created = r.json()["data"]
    r = env.tc.get(f"/v1/devices/pairing-codes/{created['id']}")
    assert r.status_code == 200 and r.json()["data"]["used_at"] is None
    paired = env.tc.post("/v1/agent/pair", json={"code": created["code"], "os": "linux"}).json()["data"]
    data = env.tc.get(f"/v1/devices/pairing-codes/{created['id']}").json()["data"]
    assert data["used_at"] and data["device_id"] == paired["device_id"]
    assert "code" not in data
    assert env.tc.get("/v1/devices/pairing-codes/pair_missing").status_code == 404


async def test_result_arriving_during_send_is_kept(app):
    """A fast agent can answer before dispatch() resumes after hub.send(); the result must not be lost."""
    from teraops.models import Command, Device
    from teraops.routers.agent import handle_result
    from teraops.schemas import ResultMessage
    from teraops.services import devices as svc

    async with app.state.db.sessionmaker() as db:
        db.add(Device(id="dev_00000000000000000042", name="fast", device_type="server", os="linux"))
        await db.commit()

    async def instant_send(device_id, message):
        import base64
        import json as _json

        body = _json.loads(base64.urlsafe_b64decode(message["payload"] + "=="))
        async with app.state.db.sessionmaker() as other:
            device = await other.get(Device, device_id)
            await handle_result(other, device, ResultMessage(command_id=body["id"], status="succeeded", dry_run=True,
                                                             message="would run: nvidia-smi"))
        return True

    app.state.hub.send = instant_send
    async with app.state.db.sessionmaker() as db:
        device = await db.get(Device, "dev_00000000000000000042")
        cmd = await svc.dispatch(app, db, device, "reboot", {}, user_id="usr_x", user_name="admin", ip="127.0.0.1")
    async with app.state.db.sessionmaker() as db:
        stored = await db.get(Command, cmd.id)
    assert stored.status == "dry_run" and stored.finished_at is not None
    assert cmd.status == "dry_run"
