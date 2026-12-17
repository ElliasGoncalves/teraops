# TeraOps API

Base path `/v1`. JSON UTF-8. The web app reaches the API through its own origin (`/v1` is proxied by the
web container); agents connect directly to the API port.

## Conventions

The API follows the conventions of the ClassOne API Standard where they apply (see `docs/decisions.md`,
D-02):

- **Success envelope**: `{"data": {...}}` for one object; `{"data": [...], "next_cursor": "..." | null}`
  for lists. Lists accept `limit` and `cursor`.
- **Error envelope**: `{"error": {"code", "message", "request_id", "retryable", "details"?}}`. Messages are
  fixed and safe: no stack traces, no secrets. `429` always carries `Retry-After`.
- **Request ids**: every response has `X-Request-ID` (`req_...`); a client value is echoed when valid.
- **Timestamps**: ISO 8601 UTC with `Z`.
- **Ids**: typed prefixes: `usr_`, `ses_`, `stp_`, `rcv_`, `aud_`, `dev_`, `pair_`, `cmd_`, `alr_`, `psh_`.
- **OpenAPI** at `/v1/openapi.json` and `/v1/docs`, only when `TERAOPS_ENV` is not `production`.

| Code | HTTP | Meaning |
|---|---|---|
| `UNAUTHENTICATED` | 401 | Missing or invalid credentials / session |
| `TOTP_REQUIRED` | 401 | Password accepted; a two-factor code is needed |
| `STEP_UP_REQUIRED` | 403 | Sensitive action needs a fresh step-up token |
| `CSRF_FAILED` | 403 | Missing or wrong `X-CSRF-Token` |
| `FORBIDDEN` | 403 | Not allowed (cross-origin, non-local setup, action not allowed by the device) |
| `RESOURCE_NOT_FOUND` | 404 | Unknown route or object |
| `CONFLICT` | 409 | State conflict (setup already done, device offline, ...) |
| `VALIDATION_ERROR` | 422 | Invalid input; `details` lists fields |
| `RATE_LIMITED` | 429 | Too many attempts; see `Retry-After` |
| `BAD_GATEWAY` | 502 | Prometheus or HiveOS error |
| `SERVICE_UNAVAILABLE` | 503 | Dependency unavailable |

## Authentication

Browser sessions use cookies: `teraops_session` (httpOnly, Secure, SameSite=Strict) and `teraops_csrf`
(readable, echoed in `X-CSRF-Token` on POST/PUT/PATCH/DELETE).

Sensitive actions need a step-up token: `POST /v1/auth/step-up` with password, a fresh TOTP code, the
action and its target (usually a device id). The token is valid for 5 minutes, once, for that action and
target, in that session. Send it as `X-Step-Up-Token`.

## Endpoints

### Health and setup

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/health`, `/v1/health` | none | Liveness and database status |
| GET | `/v1/setup/status` | none | `setup_required`, `allowed_here` |
| POST | `/v1/setup/start` | local only | Validate username/password, return TOTP secret and enrolment token |
| POST | `/v1/setup/complete` | local only | Verify TOTP, create admin, return recovery codes once, sign in |

### Auth

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/auth/login` | Username, password, `totp_code` or `recovery_code` |
| POST | `/v1/auth/logout` | End the session |
| GET | `/v1/auth/me` | Current user, remaining recovery codes |
| POST | `/v1/auth/step-up` | Issue a single-use step-up token |
| GET | `/v1/auth/sessions` | Active sessions |
| DELETE | `/v1/auth/sessions/{id}` | Revoke a session |
| POST | `/v1/auth/sessions/revoke-others` | Revoke every other session |
| POST | `/v1/auth/recovery-codes` | Regenerate recovery codes (step-up `regenerate_recovery_codes`) |

### Audit

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/audit` | Newest first; filters `device_id`, `action`; `limit`, `cursor` |
