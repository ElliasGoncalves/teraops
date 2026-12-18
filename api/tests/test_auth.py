"""Setup, login, TOTP, recovery codes, sessions, CSRF, rate limits and step-up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyotp
from sqlalchemy import select, update

from teraops.models import AuditEntry, StepUpToken

from .conftest import PASSWORD, client_for, csrf_headers, run_setup, step_up


# --- First-run setup ---


async def test_setup_status_and_flow(client, clock):
    r = await client.get("/v1/setup/status")
    assert r.json()["data"] == {"setup_required": True, "allowed_here": True}
    data = await run_setup(client, clock)
    assert len(data["recovery_codes"]) == 10
    assert "teraops_session" in client.cookies and "teraops_csrf" in client.cookies
    r = await client.get("/v1/auth/me")
    assert r.status_code == 200
    assert r.json()["data"]["user"]["username"] == "admin"
    assert r.json()["data"]["recovery_codes_left"] == 10
    r = await client.get("/v1/setup/status")
    assert r.json()["data"]["setup_required"] is False


async def test_setup_only_once(client, clock):
    await run_setup(client, clock)
    r = await client.post("/v1/setup/start", json={"username": "second", "password": PASSWORD})
    assert r.status_code == 409


async def test_setup_refused_from_remote_address(app):
    async with client_for(app, ip="203.0.113.7") as c:
        r = await c.post("/v1/setup/start", json={"username": "admin", "password": PASSWORD})
        assert r.status_code == 403
        assert (await c.get("/v1/setup/status")).json()["data"]["allowed_here"] is False


async def test_setup_refused_for_non_local_host_header(app):
    async with client_for(app, host="teraops.example.com") as c:
        r = await c.post("/v1/setup/start", json={"username": "admin", "password": PASSWORD})
        assert r.status_code == 403


async def test_setup_refused_through_tunnel_headers(client):
    r = await client.post(
        "/v1/setup/start", json={"username": "admin", "password": PASSWORD}, headers={"CF-Connecting-IP": "198.51.100.1"}
    )
    assert r.status_code == 403


async def test_setup_forwarded_remote_client_refused(app):
    # The web proxy (a trusted Docker address) forwards a remote client: refused.
    async with client_for(app, ip="172.18.0.5") as c:
        r = await c.post(
            "/v1/setup/start",
            json={"username": "admin", "password": PASSWORD},
            headers={"X-Forwarded-For": "203.0.113.9"},
        )
        assert r.status_code == 403


async def test_setup_rejects_weak_password_and_wrong_code(client, clock):
    r = await client.post("/v1/setup/start", json={"username": "admin", "password": "short"})
    assert r.status_code == 422
    r = await client.post("/v1/setup/start", json={"username": "admin", "password": PASSWORD})
    token = r.json()["data"]["enrolment_token"]
    r = await client.post("/v1/setup/complete", json={"enrolment_token": token, "totp_code": "000000"})
    assert r.status_code == 422
    r = await client.post("/v1/setup/complete", json={"enrolment_token": token + "x", "totp_code": "123456"})
    assert r.status_code == 422


# --- Login ---


async def login(c, clock, secret=None, password=PASSWORD, **extra):
    body = {"username": "admin", "password": password, **extra}
    if secret:
        body["totp_code"] = clock.code(secret)
    return await c.post("/v1/auth/login", json=body)


async def test_login_requires_second_factor(app, admin, clock):
    async with client_for(app) as c:
        r = await login(c, clock)
        assert r.status_code == 401 and r.json()["error"]["code"] == "TOTP_REQUIRED"
        r = await login(c, clock, admin["totp_secret"])
        assert r.status_code == 200
        cookie_header = r.headers.get_list("set-cookie")
        session_cookie = next(h for h in cookie_header if h.startswith("teraops_session="))
        assert "HttpOnly" in session_cookie and "Secure" in session_cookie and "SameSite=strict" in session_cookie
        assert (await c.get("/v1/auth/me")).status_code == 200


async def test_login_wrong_password_and_code(app, admin, clock):
    async with client_for(app) as c:
        r = await login(c, clock, admin["totp_secret"], password="wrong password!!")
        assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHENTICATED"
        r = await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD, "totp_code": "000000"})
        assert r.status_code == 401
        r = await c.post("/v1/auth/login", json={"username": "ghost", "password": PASSWORD, "totp_code": "123456"})
        assert r.status_code == 401


async def test_totp_code_cannot_be_replayed(app, admin, clock):
    secret = admin["totp_secret"]
    code = clock.code(secret)
    async with client_for(app) as c:
        r = await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD, "totp_code": code})
        assert r.status_code == 200
    async with client_for(app) as c:
        r = await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD, "totp_code": code})
        assert r.status_code == 401


async def test_recovery_code_works_once(app, admin, clock):
    code = admin["recovery_codes"][0]
    async with client_for(app) as c:
        r = await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD, "recovery_code": code.lower()})
        assert r.status_code == 200
        assert (await c.get("/v1/auth/me")).json()["data"]["recovery_codes_left"] == 9
    async with client_for(app) as c:
        r = await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD, "recovery_code": code})
        assert r.status_code == 401


async def test_logout_invalidates_session(client, admin):
    r = await client.post("/v1/auth/logout", headers=csrf_headers(client))
    assert r.status_code == 200
    # The client dropped the cookies; replaying the old ones must fail too.
    assert (await client.get("/v1/auth/me")).status_code == 401


async def test_old_session_token_rejected_after_logout(app, admin, clock):
    async with client_for(app) as c:
        await login(c, clock, admin["totp_secret"])
        token = c.cookies["teraops_session"]
        await c.post("/v1/auth/logout", headers=csrf_headers(c))
    async with client_for(app) as c:
        c.cookies.set("teraops_session", token, domain="localhost")
        assert (await c.get("/v1/auth/me")).status_code == 401


# --- Rate limits ---


async def test_login_rate_limit_per_username(app, admin, clock):
    async with client_for(app) as c:
        for _ in range(5):
            r = await login(c, clock, admin["totp_secret"], password="wrong password!!")
            assert r.status_code == 401
        r = await login(c, clock, admin["totp_secret"])
        assert r.status_code == 429
        assert r.json()["error"]["code"] == "RATE_LIMITED" and r.json()["error"]["retryable"] is True
        assert int(r.headers["retry-after"]) > 0


async def test_login_rate_limit_per_ip(app, clock):
    async with client_for(app, ip="198.51.100.20") as c:
        for i in range(10):
            r = await c.post("/v1/auth/login", json={"username": f"user{i}", "password": "x"})
            assert r.status_code == 401
        r = await c.post("/v1/auth/login", json={"username": "another", "password": "x"})
        assert r.status_code == 429 and "retry-after" in r.headers
    # Another address is not affected.
    async with client_for(app, ip="198.51.100.21") as c:
        r = await c.post("/v1/auth/login", json={"username": "another", "password": "x"})
        assert r.status_code == 401


async def test_failed_logins_are_audited(client, admin, app):
    async with client_for(app) as c:
        await c.post("/v1/auth/login", json={"username": "admin", "password": "wrong password!!", "totp_code": "1"})
    async with app.state.db.sessionmaker() as db:
        rows = (await db.scalars(select(AuditEntry).where(AuditEntry.action == "login"))).all()
    assert any(r.result == "failure" for r in rows)
    assert all("password" not in r.details or r.details["password"] == "[redacted]" for r in rows)


# --- CSRF and origin ---


async def test_csrf_required_for_unsafe_methods(client, admin):
    r = await client.post("/v1/auth/sessions/revoke-others")
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
    r = await client.post("/v1/auth/sessions/revoke-others", headers={"X-CSRF-Token": "forged"})
    assert r.status_code == 403
    r = await client.post("/v1/auth/sessions/revoke-others", headers=csrf_headers(client))
    assert r.status_code == 200


async def test_cross_origin_request_refused(client, admin):
    headers = {**csrf_headers(client), "Origin": "https://evil.example"}
    r = await client.post("/v1/auth/sessions/revoke-others", headers=headers)
    assert r.status_code == 403
    r = await client.post("/v1/auth/login", json={"username": "a", "password": "b"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


# --- Sessions ---


async def test_list_and_revoke_sessions(app, client, admin, clock):
    async with client_for(app) as other:
        await login(other, clock, admin["totp_secret"])
        r = await client.get("/v1/auth/sessions")
        sessions = r.json()["data"]
        assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1
        other_id = next(s["id"] for s in sessions if not s["current"])
        r = await client.delete(f"/v1/auth/sessions/{other_id}", headers=csrf_headers(client))
        assert r.status_code == 200
        assert (await other.get("/v1/auth/me")).status_code == 401


# --- Step-up ---


async def test_sensitive_action_requires_step_up(client, admin, clock):
    r = await client.post("/v1/auth/recovery-codes", headers=csrf_headers(client))
    assert r.status_code == 403 and r.json()["error"]["code"] == "STEP_UP_REQUIRED"

    token = await step_up(client, clock, admin["totp_secret"], "regenerate_recovery_codes")
    headers = {**csrf_headers(client), "X-Step-Up-Token": token}
    r = await client.post("/v1/auth/recovery-codes", headers=headers)
    assert r.status_code == 200 and len(r.json()["data"]["recovery_codes"]) == 10
    # single use
    r = await client.post("/v1/auth/recovery-codes", headers=headers)
    assert r.status_code == 403 and r.json()["error"]["code"] == "STEP_UP_REQUIRED"


async def test_step_up_bound_to_action(client, admin, clock):
    token = await step_up(client, clock, admin["totp_secret"], "reboot", "dev_123")
    r = await client.post(
        "/v1/auth/recovery-codes", headers={**csrf_headers(client), "X-Step-Up-Token": token}
    )
    assert r.status_code == 403


async def test_step_up_expires(client, admin, clock, app):
    token = await step_up(client, clock, admin["totp_secret"], "regenerate_recovery_codes")
    async with app.state.db.sessionmaker() as db:
        await db.execute(update(StepUpToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        await db.commit()
    r = await client.post("/v1/auth/recovery-codes", headers={**csrf_headers(client), "X-Step-Up-Token": token})
    assert r.status_code == 403


async def test_step_up_bound_to_session(app, client, admin, clock):
    token = await step_up(client, clock, admin["totp_secret"], "regenerate_recovery_codes")
    async with client_for(app) as other:
        await login(other, clock, admin["totp_secret"])
        r = await other.post("/v1/auth/recovery-codes", headers={**csrf_headers(other), "X-Step-Up-Token": token})
        assert r.status_code == 403


async def test_step_up_rejects_bad_credentials_and_rate_limits(client, admin, clock):
    body = {"password": "wrong password!!", "totp_code": "123456", "action": "reboot", "target": ""}
    for _ in range(5):
        r = await client.post("/v1/auth/step-up", json=body, headers=csrf_headers(client))
        assert r.status_code == 401
    good = {"password": PASSWORD, "totp_code": clock.code(admin["totp_secret"]), "action": "reboot"}
    r = await client.post("/v1/auth/step-up", json=good, headers=csrf_headers(client))
    assert r.status_code == 429


async def test_step_up_unknown_action(client, admin, clock):
    body = {"password": PASSWORD, "totp_code": clock.code(admin["totp_secret"]), "action": "format_disk"}
    r = await client.post("/v1/auth/step-up", json=body, headers=csrf_headers(client))
    assert r.status_code == 422


async def test_step_up_needs_password_not_only_code(client, admin, clock):
    body = {"password": "wrong password!!", "totp_code": clock.code(admin["totp_secret"]), "action": "reboot"}
    r = await client.post("/v1/auth/step-up", json=body, headers=csrf_headers(client))
    assert r.status_code == 401


def test_totp_window():
    from teraops.security.crypto import totp_match

    secret = pyotp.random_base32()
    t = 1_700_000_000.0
    counter = int(t // 30)
    code = pyotp.TOTP(secret).at(t)
    assert totp_match(secret, code, 0, at=t) == counter
    assert totp_match(secret, code, counter, at=t) is None  # replay
    assert totp_match(secret, pyotp.TOTP(secret).at(t - 30), 0, at=t) == counter - 1
    assert totp_match(secret, pyotp.TOTP(secret).at(t - 90), 0, at=t) is None
    assert totp_match(secret, "12a456", 0, at=t) is None


async def test_lan_client_cannot_spoof_forwarded_for(app):
    """A host on the LAN reaching the API port directly is not a trusted proxy: its X-Forwarded-For is ignored."""
    async with client_for(app, ip="192.168.1.50") as c:
        r = await c.post("/v1/setup/start", json={"username": "admin", "password": PASSWORD},
                         headers={"X-Forwarded-For": "127.0.0.1"})
        assert r.status_code == 403
        status = (await c.get("/v1/setup/status", headers={"X-Forwarded-For": "127.0.0.1"})).json()["data"]
        assert status["allowed_here"] is False


async def test_web_proxy_forwards_the_client_address(clock):
    from teraops.db import Database
    from teraops.deps import client_ip
    from teraops.main import create_app
    from starlette.requests import Request

    from .conftest import make_settings

    settings = make_settings(trusted_proxy_cidrs="127.0.0.1/32,172.29.79.10/32",
                             setup_allowed_cidrs="127.0.0.0/8,172.29.79.1/32")
    app = create_app(settings, Database(settings.database_url))

    def ip_for(peer, xff):
        scope = {"type": "http", "app": app, "client": (peer, 1), "headers": [(b"x-forwarded-for", xff.encode())]}
        return client_ip(Request(scope))

    assert ip_for("172.29.79.10", "198.51.100.7") == "198.51.100.7"      # via nginx
    assert ip_for("172.29.79.10", "6.6.6.6, 172.29.79.1") == "172.29.79.1"  # rightmost untrusted hop
    assert ip_for("172.29.79.1", "127.0.0.1") == "172.29.79.1"            # host via published port: no spoofing
    assert ip_for("192.168.1.50", "127.0.0.1") == "192.168.1.50"


# --- Account security summary, session labels, setup timezone ---


async def test_security_summary_counts_unused_recovery_codes(client, clock, admin):
    r = await client.get("/v1/auth/security")
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"recovery_codes_left": 10, "recovery_codes_total": 10, "active_sessions": 1}
    await client.post("/v1/auth/logout", headers=csrf_headers(client))
    r = await client.post("/v1/auth/login", headers=csrf_headers(client),
                          json={"username": "admin", "password": PASSWORD, "recovery_code": admin["recovery_codes"][0]})
    assert r.status_code == 200, r.text
    data = (await client.get("/v1/auth/security")).json()["data"]
    assert data["recovery_codes_left"] == 9 and data["recovery_codes_total"] == 10


async def test_security_summary_requires_login(client):
    assert (await client.get("/v1/auth/security")).status_code == 401


async def test_sessions_carry_a_readable_device_label(app, clock):
    edge = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/157.0.0.0 Safari/537.36 Edg/157.0.0.0")
    async with client_for(app) as c:
        c.headers["User-Agent"] = edge
        await run_setup(c, clock)
        sessions = (await c.get("/v1/auth/sessions")).json()["data"]
    assert sessions[0]["device_label"] == "Edge on Windows"
    assert sessions[0]["user_agent"] == edge


async def test_setup_stores_the_browser_timezone(app, clock):
    async with client_for(app) as c:
        data = await run_setup(c, clock, timezone="America/New_York")
        assert data["timezone"] == "America/New_York"
        assert (await c.get("/v1/settings")).json()["data"]["general"]["timezone"] == "America/New_York"
    assert app.state.energy.timezone == "America/New_York"


async def test_setup_falls_back_to_utc_for_an_unknown_timezone(app, clock):
    async with client_for(app) as c:
        data = await run_setup(c, clock, timezone="Not/AZone")
        assert data["timezone"] == "UTC"
        assert (await c.get("/v1/settings")).json()["data"]["general"]["timezone"] == "UTC"
