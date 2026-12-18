"""Alertmanager webhook, alert list and acknowledgement, Web Push subscriptions and delivery."""

from __future__ import annotations

import secrets

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from teraops.models import Device
from teraops.security.crypto import b64url
from teraops.services.push import MemoryPushSender, PushSender

from .conftest import csrf_headers

TOKEN = {"Authorization": "Bearer am-test-token-0123456789"}


def am_alert(status="firing", name="GpuTemperatureCritical", fp="a1b2c3d4e5f60718", device_id="dev_00000000000000000001",
             severity="critical", **labels):
    return {
        "status": status,
        "labels": {"alertname": name, "severity": severity, "device_id": device_id, "gpu_index": "2", **labels},
        "annotations": {"summary": "GPU 2 at 86 °C"},
        "startsAt": "2026-12-17T10:00:00Z",
        "endsAt": "2026-12-17T10:05:00Z" if status == "resolved" else "0001-01-01T00:00:00Z",
        "fingerprint": fp,
    }


def notification(*alerts, status="firing"):
    return {"version": "4", "status": status, "receiver": "teraops", "alerts": list(alerts)}


@pytest.fixture
async def setup_env(app, client, admin):
    push = MemoryPushSender()
    app.state.push = push
    async with app.state.db.sessionmaker() as s:
        s.add(Device(id="dev_00000000000000000001", name="gpu-server", device_type="server", os="linux"))
        await s.commit()
    r = await client.post("/v1/push/subscriptions", headers=csrf_headers(client), json={
        "endpoint": "https://push.example.invalid/sub/1", "keys": {"p256dh": "B" * 87, "auth": "A" * 22}})
    assert r.status_code == 201, r.text
    return push


async def test_webhook_requires_token(client):
    r = await client.post("/v1/alerts/webhook", json=notification(am_alert()))
    assert r.status_code == 401
    r = await client.post("/v1/alerts/webhook", json=notification(am_alert()),
                          headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


async def test_firing_alert_is_stored_and_pushed_once(client, setup_env):
    push = setup_env
    r = await client.post("/v1/alerts/webhook", json=notification(am_alert()), headers=TOKEN)
    assert r.status_code == 200 and r.json()["data"] == {"fired": 1, "resolved": 0, "pushed": 1}
    endpoint, payload = push.sent[0]
    assert payload["title"] == "[CRITICAL] GPU temperature critical on gpu-server"
    assert payload["body"] == "GPU 2 at 86 °C"
    assert payload["url"] == "/devices/dev_00000000000000000001"

    # Alertmanager repeats the notification: refreshed, not pushed again.
    r = await client.post("/v1/alerts/webhook", json=notification(am_alert()), headers=TOKEN)
    assert r.json()["data"]["fired"] == 0 and len(push.sent) == 1

    data = (await client.get("/v1/alerts")).json()["data"]
    assert len(data) == 1
    alert = data[0]
    assert alert["device_name"] == "gpu-server" and alert["severity"] == "critical"
    assert alert["starts_at"] == "2026-12-17T10:00:00Z" and alert["ends_at"] is None
    assert alert["labels"]["gpu_index"] == "2"
    summary = (await client.get("/v1/alerts/summary")).json()["data"]
    assert summary["firing"] == 1 and summary["by_severity"]["critical"] == 1

    devices = (await client.get("/v1/devices")).json()["data"]
    assert devices[0]["active_alerts"] == 1


async def test_resolution_closes_the_alert(client, setup_env):
    push = setup_env
    await client.post("/v1/alerts/webhook", json=notification(am_alert()), headers=TOKEN)
    r = await client.post("/v1/alerts/webhook", json=notification(am_alert("resolved"), status="resolved"),
                          headers=TOKEN)
    assert r.json()["data"]["resolved"] == 1
    assert push.sent[-1][1]["title"].startswith("Resolved: GPU temperature critical")
    assert (await client.get("/v1/alerts")).json()["data"] == []
    resolved = (await client.get("/v1/alerts", params={"status": "resolved"})).json()["data"]
    assert resolved[0]["ends_at"] == "2026-12-17T10:05:00Z"
    # The same fingerprint firing again is a new incident.
    r = await client.post("/v1/alerts/webhook", json=notification(am_alert()), headers=TOKEN)
    assert r.json()["data"]["fired"] == 1
    assert len((await client.get("/v1/alerts", params={"status": "all"})).json()["data"]) == 2


async def test_warning_resolution_is_not_pushed(client, setup_env):
    push = setup_env
    warn = dict(name="DiskAlmostFull", fp="ffff000011112222", severity="warning", mount="/")
    await client.post("/v1/alerts/webhook", json=notification(am_alert(**warn)), headers=TOKEN)
    await client.post("/v1/alerts/webhook", json=notification(am_alert("resolved", **warn)), headers=TOKEN)
    assert len(push.sent) == 1


async def test_unknown_labels_dropped_and_bad_items_skipped(client, setup_env):
    item = am_alert(secret_label="x")
    payload = notification(item, {"labels": "nope"}, "garbage", {"fingerprint": "x"})
    r = await client.post("/v1/alerts/webhook", json=payload, headers=TOKEN)
    assert r.json()["data"]["fired"] == 1
    alert = (await client.get("/v1/alerts")).json()["data"][0]
    assert "secret_label" not in alert["labels"]
    r = await client.post("/v1/alerts/webhook", content=b"not json", headers=TOKEN)
    assert r.status_code == 422


async def test_ack_is_audited(client, setup_env):
    await client.post("/v1/alerts/webhook", json=notification(am_alert()), headers=TOKEN)
    alert_id = (await client.get("/v1/alerts")).json()["data"][0]["id"]
    r = await client.post(f"/v1/alerts/{alert_id}/ack", headers=csrf_headers(client))
    assert r.status_code == 200 and r.json()["data"]["acknowledged_at"]
    assert (await client.get("/v1/alerts/summary")).json()["data"]["unacknowledged"] == 0
    audit = (await client.get("/v1/audit", params={"action": "alert_acknowledged"})).json()["data"]
    assert audit[0]["device_id"] == "dev_00000000000000000001"
    r = await client.post("/v1/alerts/alr_missing/ack", headers=csrf_headers(client))
    assert r.status_code == 404


async def test_alert_list_paginates(client, setup_env):
    for i in range(5):
        await client.post("/v1/alerts/webhook", headers=TOKEN, json=notification(
            am_alert(fp=f"{i:016x}", name="ServiceDown", severity="warning", service=f"svc{i}")))
    first = (await client.get("/v1/alerts", params={"limit": 3})).json()
    assert len(first["data"]) == 3 and first["next_cursor"]
    second = (await client.get("/v1/alerts", params={"limit": 3, "cursor": first["next_cursor"]})).json()
    assert len(second["data"]) == 2 and second["next_cursor"] is None
    ids = {a["id"] for a in first["data"]} | {a["id"] for a in second["data"]}
    assert len(ids) == 5


async def test_alerts_need_login(client):
    assert (await client.get("/v1/alerts")).status_code == 401
    assert (await client.get("/v1/push/public-key")).status_code == 401


async def test_push_subscription_lifecycle(client, setup_env):
    push = setup_env
    r = await client.post("/v1/push/subscriptions", headers=csrf_headers(client), json={
        "endpoint": "https://push.example.invalid/sub/1", "keys": {"p256dh": "C" * 87, "auth": "A" * 22}})
    assert r.status_code == 200 and r.json()["data"]["created"] is False
    r = await client.post("/v1/push/subscriptions", headers=csrf_headers(client), json={
        "endpoint": "http://insecure.example.invalid/x", "keys": {"p256dh": "C" * 87, "auth": "A" * 22}})
    assert r.status_code == 422
    r = await client.post("/v1/push/test", headers=csrf_headers(client))
    assert r.json()["data"]["sent"] == 1
    # A subscription the push service reports as gone is deleted.
    push.gone.add("https://push.example.invalid/sub/1")
    r = await client.post("/v1/push/test", headers=csrf_headers(client))
    assert r.json()["data"]["sent"] == 0
    r = await client.post("/v1/push/subscriptions/remove", headers=csrf_headers(client),
                          json={"endpoint": "https://push.example.invalid/sub/1"})
    assert r.json()["data"]["removed"] is False


async def test_public_key_reports_disabled_push(client, admin):
    data = (await client.get("/v1/push/public-key")).json()["data"]
    assert data == {"enabled": False, "public_key": ""}
    r = await client.post("/v1/push/test", headers=csrf_headers(client))
    assert r.status_code == 503


def _scalar() -> str:
    while True:
        raw = secrets.token_bytes(32)
        if raw[0] < 0xFF and any(raw):
            return b64url(raw)


def test_vapid_public_key_derived_from_private_scalar():
    key = _scalar()
    sender = PushSender(key, "mailto:admin@example.invalid")
    assert sender.enabled
    from teraops.security.crypto import b64url_decode

    point = b64url_decode(sender.public_key)
    assert len(point) == 65 and point[0] == 4
    # The derived key matches the one cryptography computes from the same scalar.
    scalar = int.from_bytes(b64url_decode(key), "big")
    expected = ec.derive_private_key(scalar, ec.SECP256R1()).public_key()
    assert point == expected.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    assert not PushSender("not-a-key", "mailto:a@example.invalid").enabled


def test_real_webpush_encryption_and_vapid_headers(monkeypatch):
    """Runs the real pywebpush path (payload encryption + VAPID JWT) with the HTTP call captured."""
    import pywebpush

    captured = {}

    class Resp:
        status_code = 201
        text = ""
        headers: dict = {}

    def fake_post(url, data=None, headers=None, timeout=None, **_):
        captured.update(url=url, data=data, headers=headers)
        return Resp()

    monkeypatch.setattr(pywebpush.requests, "post", fake_post)
    browser = ec.generate_private_key(ec.SECP256R1())
    p256dh = b64url(browser.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))
    sub = {"endpoint": "https://push.example.invalid/sub/9", "keys": {"p256dh": p256dh, "auth": b64url(secrets.token_bytes(16))}}
    sender = PushSender(_scalar(), "mailto:admin@example.invalid")
    result = sender._send_sync(sub, {"title": "t", "body": "b"})
    assert result.ok, result
    assert captured["url"] == sub["endpoint"]
    assert captured["headers"]["content-encoding"] == "aes128gcm"
    assert captured["headers"]["Authorization"].startswith("vapid t=")
    assert sender.public_key in captured["headers"]["Authorization"]
    assert b'"title"' not in captured["data"]  # encrypted
