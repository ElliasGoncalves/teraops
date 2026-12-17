"""Health, envelope, configuration and audit pagination."""

from __future__ import annotations

import pytest

from teraops.db import Database
from teraops.main import create_app

from .conftest import client_for, make_settings


async def test_health(client):
    for path in ("/health", "/v1/health"):
        r = await client.get(path)
        assert r.status_code == 200
        body = r.json()["data"]
        assert body["status"] == "ok" and body["database"] == "ok"
        assert body["time"].endswith("Z")
        assert r.headers["x-request-id"].startswith("req_")


async def test_unknown_route_uses_error_envelope(client):
    r = await client.get("/v1/nope", headers={"X-Request-ID": "3f1b8a2c-1111-2222-3333-444455556666"})
    assert r.status_code == 404
    err = r.json()["error"]
    assert err["code"] == "RESOURCE_NOT_FOUND"
    assert err["retryable"] is False
    assert err["request_id"] == r.headers["x-request-id"] == "req_3f1b8a2c111122223333444455556666"


async def test_validation_error_envelope(client):
    r = await client.post("/v1/auth/login", json={"username": ""})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert {d["field"] for d in err["details"]} >= {"username", "password"}


async def test_security_headers(client):
    r = await client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("env,expected", [("production", 404), ("development", 200)])
async def test_openapi_only_outside_production(env, expected):
    settings = make_settings(teraops_env=env)
    database = Database(settings.database_url)
    await database.create_all()
    app = create_app(settings, database)
    async with client_for(app) as c:
        assert (await c.get("/v1/openapi.json")).status_code == expected
    await database.dispose()


def test_missing_secrets_refuse_to_start():
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app(make_settings(secret_key=""))


async def test_test_helpers_not_mounted_by_default(client):
    r = await client.post("/v1/internal/test/admin", json={"username": "x-admin", "password": "x" * 12})
    assert r.status_code == 404


async def test_audit_pagination(client, admin):
    # setup created one entry; add more through logins
    for _ in range(4):
        await client.get("/v1/auth/me")
    r = await client.post("/v1/auth/sessions/revoke-others", headers={"X-CSRF-Token": client.cookies["teraops_csrf"]})
    assert r.status_code == 200
    r = await client.get("/v1/audit", params={"limit": 1})
    body = r.json()
    assert len(body["data"]) == 1 and body["next_cursor"]
    first = body["data"][0]
    r = await client.get("/v1/audit", params={"limit": 1, "cursor": body["next_cursor"]})
    second = r.json()["data"][0]
    assert first["id"] != second["id"]
    assert first["ts"] >= second["ts"]
    r = await client.get("/v1/audit", params={"cursor": "not-a-cursor"})
    assert r.status_code == 422


async def test_audit_requires_login(client):
    r = await client.get("/v1/audit")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHENTICATED"
