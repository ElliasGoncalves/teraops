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
- **Validation details**: a `VALIDATION_ERROR` lists every rejected field as
  `details: [{"field": "supply_per_kwh", "issue": "greater_than_equal", "message": "Input should be greater than or equal to 0"}]`.
  `field` is the dotted path inside the request body (`power_source_config.mock_watts`, `tags.0`), `issue` a
  stable machine code and `message` human-readable text for showing next to the field. With exactly one detail,
  the top-level `message` becomes `"<field>: <message>"` instead of the generic "Invalid request".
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
| GET | `/v1/setup/status` | none | `setup_required` (no account has confirmed TOTP), `allowed_here`, `enrolment_pending`, `pending_username`, `enrolment_expired` |
| POST | `/v1/setup/start` | local only | Store the admin as pending (cannot log in yet) and return the TOTP secret, enrolment token, `expires_in` (1800 s) and `expires_at`. 409 with issue `enrolment_pending` if a pending account exists |
| POST | `/v1/setup/restart-enrolment` | local only | Only while the account is pending: replace its username, password and TOTP secret and start a new 30-minute window (audited as `setup_enrolment_restarted`). 409 once TOTP is confirmed or when nothing is pending |
| POST | `/v1/setup/complete` | local only | Verify the first TOTP code for the newest enrolment, confirm the admin, return recovery codes once, sign in. Optional `timezone` (the browser's IANA zone) becomes the energy timezone; invalid or missing means UTC |

### Auth

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/auth/login` | Username, password, `totp_code` or `recovery_code` |
| POST | `/v1/auth/logout` | End the session |
| GET | `/v1/auth/me` | Current user, remaining recovery codes |
| POST | `/v1/auth/step-up` | Issue a single-use step-up token |
| GET | `/v1/auth/security` | `recovery_codes_left`, `recovery_codes_total`, `active_sessions` |
| GET | `/v1/auth/sessions` | Active sessions, each with the raw `user_agent` and a short `device_label` ("Edge on Windows") |
| DELETE | `/v1/auth/sessions/{id}` | Revoke a session |
| POST | `/v1/auth/sessions/revoke-others` | Revoke every other session |
| POST | `/v1/auth/recovery-codes` | Regenerate recovery codes (step-up `regenerate_recovery_codes`) |

### Audit

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/audit` | Newest first; filters `device_id`, `action`; `limit`, `cursor` |

### Devices

| Method | Path | Step-up | Purpose |
|---|---|---|---|
| POST | `/v1/devices/pairing-codes` | | Create a pairing code (15 minutes, single use) with install commands |
| GET | `/v1/devices/pairing-codes/{id}` | | Whether the code was used, and by which device |
| GET | `/v1/devices` | | Device cards: online, summary, updates, active alerts |
| GET | `/v1/devices/{id}` | | Detail: latest metrics, capabilities, inventory, updates |
| PATCH | `/v1/devices/{id}` | | Rename, type, tags, baseline watts, power source (`estimate` or `smart_plug` with `power_source_config.mock_watts`), `gpu_labels` |
| DELETE | `/v1/devices/{id}` | `remove_device` | Remove the device and disconnect its agent |
| POST | `/v1/devices/{id}/actions` | the action | Request an allowlisted action |
| POST | `/v1/actions/reduce-all-gpus` | `reduce_all_gpus`, target `fleet` | Reduce every GPU on every device that allows it |
| POST | `/v1/devices/{id}/refresh-report` | | Ask the agent for a fresh inventory/update report |
| GET | `/v1/devices/{id}/commands` | | Recent commands for the device |
| GET | `/v1/commands/{id}` | | One command and its result |
| GET | `/v1/devices/{id}/history?metric=&range=&disk=` | | History from Prometheus (`disk` limits per-disk metrics to one disk ID) |
| GET | `/v1/devices/{id}/disks` | | Physical disk cards, live top disk users, monitor status |
| GET | `/v1/devices/{id}/gpu-activity` | | Which GPUs worked in the last minute (for warnings before updates, reboot, shutdown) |

Actions and parameters:

| Action | Params | Checks |
|---|---|---|
| `shutdown`, `reboot` | none | device allows it |
| `restart_service` | `name` | name in the device's configured services |
| `set_power_limit` | `gpu_uuid`, `watts` | GPU known; watts within the card's min/max |
| `reduce_all_gpus` | `percent` (50-100 of the default limit) | device has GPUs |
| `apply_security_updates` | none | device allows it (Linux only) |

Pending update items (device detail `updates.items`): `name`, `category` (`security`, `driver`, `feature`,
`other`), `description` (the package's one-line description on Linux, the update title on Windows), `version`
(candidate), `current_version` (installed, Linux), `source` (repository pocket such as `noble-security`, or the
Windows Update category), `held` (a real `apt-mark hold`), `protected` (matches `never_upgrade`, so TeraOps never
installs it, whether or not it is held; agent 0.2.2 and later), `first_seen`. Agents before 0.2.2 also set `held`
for protected packages.

Power limits set by `set_power_limit` and `reduce_all_gpus` last until the next reboot (decision D-40).

Physical disks (device detail `disks`, and `GET /v1/devices/{id}/disks`): each disk has `id` (opaque, D-55),
`present` (in the latest sample), `name` (`sda`, display only), `model`, `serial`, `size_bytes`, `type` (`hdd`,
`ssd`, `nvme`), `transport`, `kind_label` ("HDD", "SATA SSD", "NVMe"...), `mounts`, `temperature_c`, `temp_warning_c` and `temp_critical_c` (the
Settings thresholds for this disk's type), `temperature_level` (`ok`, `warning`, `critical`; strictly above a limit),
`temperature_source` (`hwmon`, `smart`, `none`), `temperature_at` (set when the value is a last reading), `io`
(`read_bytes_per_s`, `write_bytes_per_s`, `read_iops`, `write_iops`, `busy_percent`, `latency_ms`), `smart`
(`state`: `ok`, `standby`, `unavailable` or `pending`; `hint`; `checked_at`; `collected_at`; `passed`;
`power_on_hours`; the ATA counters `reallocated_sectors`, `pending_sectors`, `offline_uncorrectable`,
`udma_crc_errors`; the NVMe fields `critical_warning`, `media_errors`, `percentage_used`, `unsafe_shutdowns`),
`health` (`ok`, `warning`, `failed`, `unknown`) and `health_reasons`. The `/disks` endpoint adds `top` (up to 10
of `{kind: container|process, name, pid, processes, read_bytes_per_s, write_bytes_per_s}`), `monitor`
(`supported`, `note` such as `linux_only`, `smart_hint`, `top_users_hint`), `received_at` and `online`. Device
cards' `summary` adds `disk_count`, `disk_max_temperature_c`, `disk_temperature_level` (the worst level over all
disks, each against its own type's thresholds) and `disks_unhealthy`. Disks the agent stops
reporting stay listed with `present: false` and their last SMART values.

GPU status (D-66): `summary` also has `gpu_temp_warning_c` and `gpu_temp_critical_c` (from Settings) and `gpus`,
one `{index, uuid, label, utilization_percent, temperature_c, power_w, state}` per GPU in the latest sample.
`state` is `critical` or `warning` when the temperature is strictly above that limit, otherwise `working` above
5 % utilization, `idle` at or below it, and `unknown` without utilization. `gpu-activity` returns
`{window_seconds: 60, busy_above_percent: 5, source, gpus}`; each GPU adds `max_utilization_percent` (the highest
sample in the last minute, from Prometheus) and `busy`. When Prometheus cannot answer, or has no sample for a GPU
yet, the latest reported utilization decides and `source` is `live` (or `mixed`) instead of `history`.

Command statuses: `pending` (stored), `sent` (delivered to the agent), then one final state: `dry_run` (the
agent logged "would run: ..."), `succeeded`, `failed`, `rejected` (the agent refused it) or `no_result` (no answer
before the command expired). The web app polls `GET /v1/commands/{id}` for up to 15 s after an action and shows
the final state; for shutdown and reboot, `sent` is enough.

GPU service labels: `gpu_labels` is an object keyed by GPU UUID (never by index, which can change after a
hardware change), values up to 48 characters, for example `{"GPU-1b2c...": "Tributune worker 1"}`. A PATCH merges
the given keys; `""` or `null` removes one. New labels need a GPU the device has reported. Device detail returns
`gpu_labels`.

Simulator only (mounted with `SIMULATOR_ENABLED=true`, Bearer `SIMULATOR_TOKEN`):
`POST /v1/internal/simulator/pairing-codes` issues simulated pairing codes, and
`POST /v1/internal/simulator/gpu-labels` (`{device_id, labels}`) pre-fills labels on a simulated device that has
none yet, so it never replaces the admin's edits.

History metrics: `cpu`, `cpu_temperature`, `memory`, `disk`, `network_rx`, `network_tx`, `gpu_temperature`,
`gpu_power`, `gpu_utilization`, `gpu_vram`, `power`, `hashrate`, and per physical disk `disk_temperature`,
`disk_throughput` and `disk_iops` (series labelled `direction` = `read` or `write`), `disk_busy`, plus
`container_disk_io` (per Docker container). `disk` must look like `dsk_` + 16 hex digits. Ranges: `1h`, `24h`, `7d`, `30d`. Each
metric maps to a fixed PromQL template; the browser never sends PromQL.

### Alerts and push

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/v1/alerts/webhook` | `Authorization: Bearer <ALERTMANAGER_WEBHOOK_TOKEN>` | Alertmanager receiver |
| GET | `/v1/alerts?status=firing\|resolved\|all&device_id=` | session | Alert list, newest first, paginated |
| GET | `/v1/alerts/summary` | session | `firing`, `unacknowledged`, `by_severity` |
| POST | `/v1/alerts/{id}/ack` | session | Acknowledge (audited) |
| GET | `/v1/push/public-key` | session | VAPID public key and whether push is enabled |
| POST | `/v1/push/subscriptions` | session | Register a browser subscription (`endpoint` must be HTTPS) |
| POST | `/v1/push/subscriptions/remove` | session | Remove a subscription by endpoint |
| POST | `/v1/push/test` | session | Send a test notification to every subscription |

An alert is identified by its Alertmanager fingerprint. A firing notification for a fingerprint that is already
stored as firing only refreshes it, so one incident produces one push. Resolution closes the alert; a later
firing of the same fingerprint is a new alert. New alerts are pushed; resolutions are pushed for critical alerts
only. Subscriptions the push service reports as gone (404/410) are deleted. Only known labels are stored.

### Energy and settings

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/energy/summary` | Power now, kWh and cost today and this month, month projection, per device, last 30 days |
| GET | `/v1/settings` | Tariff, thresholds, timezone, plus HiveOS, push and simulator status |
| PATCH | `/v1/settings/{tariff\|thresholds\|general}` | Update one section (validated, audited with before/after) |

Energy per device = GPU power + CPU package power (RAPL) + baseline watts, or a smart plug reading. Readings are
integrated with the trapezoid rule; gaps longer than 60 s count as 60 s, so an offline device does not
accumulate energy. Days are local days in the configured timezone. The month projection, per device, is energy so
far this month + average power over the measured time this month × real hours left in the month (DST-aware), so
days without data do not dilute it; with less than one measured hour it is `null` ("not enough data"). The fleet
projection is the sum of the device projections plus the energy so far of devices without enough data, and `null`
while no device has an hour of data. Tariff fields `supply_per_kwh` and `delivery_per_kwh` accept `null` or `""`
for "not set". The rate is supply + delivery when both are set, otherwise the effective rate (default 0.252 USD).

### HiveOS

There are no HiveOS endpoints: the API polls HiveOS in the background and each rig appears as a device with
`source = "hiveos"`, `device_type = "rig"` and `last_metrics.rig = {online, hashrate_hs, algo, miner}`. Its
status is in `GET /v1/settings` under `hiveos` (`mode`: `live`, `mock` or `disabled`, `last_poll_at`,
`last_error`, `rigs`). A rig is online while HiveOS reports it online and the last poll is under 3 minutes old.

## Agent protocol

1. **Pairing**: `POST /v1/agent/pair` with `{code, hostname, os, agent_version}` returns `device_id`,
   `device_token` (shown once, stored hashed), `server_public_key` (Ed25519, base64url; the agent pins it),
   `ws_path`, and the metrics/report intervals.
2. **Channel**: the agent opens `GET /v1/agent/ws` with `Authorization: Bearer <device_token>`. A bad token
   closes with code 4401; a second connection for the same device replaces the first (4409); removing the
   device closes it (4403). Messages over 512 KiB close the socket (1009).
3. **Agent to server** (JSON text frames):
   - `{"type": "hello", "agent_version", "os", "hostname", "capabilities": {"actions": [...], "services":
     [{"name", "kind"}], "dry_run": true}}` on every connect. The server only offers actions listed here.
   - `{"type": "metrics", "data": {cpu, memory, disks, network, gpus, services, uptime_seconds,
     physical_disks, disk_top, container_io, disk_monitor}}` every 15 s (the last four from agent 0.2.0).
   - `{"type": "report", "data": {"inventory": {...}, "updates": {"source", "items": [{name, category,
     description, version, held, protected}], "error", "reboot_required"}}}` every 6 h and on request.
   - `{"type": "result", "command_id", "status": "succeeded"|"failed"|"rejected", "dry_run", "message",
     "details"}` after each command.
   - `{"type": "ping"}` keep-alive.
4. **Server to agent**:
   - `{"type": "welcome", "device_id", "server_time"}`
   - `{"type": "command", "payload": <base64url JSON>, "signature": <base64url Ed25519>}` where the JSON is
     `{"v": 1, "id", "device_id", "action", "params", "nonce", "issued_at", "expires_at"}`. The signature
     covers the exact payload bytes. The agent rejects bad signatures, another device's id, expired
     commands, reused nonces and actions missing from its local allowlist.
   - `{"type": "request_report"}`
   - `{"type": "error", "message"}` for a malformed message.
