# Decisions

Short record of non-obvious decisions taken during the build. Format: decision, then reason.

## D-01 Toolchains: local Python and Node, Go in a container
Python 3.12 and Node 24 are already installed on the build machine, so API tests run in a project-local
virtual environment (`api/.venv`) and web tests with the local Node. Go is not installed, so the agent is
built and tested in the official `golang` image. Reason: no global installs, fast feedback loop.

## D-02 API conventions follow the ClassOne API Standard
A copy of the ClassOne API Standard exists on the build machine. TeraOps follows its conventions
(`/v1` prefix, `{"error": {code, message, request_id, retryable}}` error envelope, `X-Request-ID`,
ISO 8601 UTC timestamps with `Z`, typed id prefixes, `limit`/`cursor`/`next_cursor` lists, `429` with
`Retry-After`) without copying any of its files, because that standard is proprietary and this repository is
MIT. TeraOps does not claim a conformance level: its browser authentication is cookie sessions, not bearer
keys with scopes. Details in `docs/api.md`.

## D-03 Secrets are generated as random bytes only
`scripts/gen-secrets` only needs a CSPRNG: the Ed25519 command key is a 32-byte seed and the VAPID key is a
32-byte P-256 scalar (first byte below 0xFF, so it is always below the group order). The API derives both
public keys at start-up. Reason: the generator works in plain PowerShell 5.1 and Bash without OpenSSL,
Python or Docker. Existing values are never overwritten, because rotating the command key forces every
agent to pair again.

## D-04 Success envelope
Single objects are returned as `{"data": {...}}`, lists as `{"data": [...], "next_cursor": "..."|null}`,
errors as `{"error": {...}}`. Reason: the user asked for a consistent envelope for data and errors, and lists
already use `data` in the ClassOne convention.

## D-05 Alert thresholds as Prometheus series
Rules compare against `teraops_alert_threshold{name=...}` series that the API writes from the Settings
screen, with a `vector(default)` fallback. Reason: thresholds become editable in the UI without rewriting
rule files or reloading Prometheus, and rules still work if the API is down.

## D-06 Metrics carry `device_id`, not the device name
Every series is labelled with the stable `device_id`; names are resolved by the API. Reason: renaming a
device must not split its history.

## D-07 Alertmanager webhook token through a tmpfs file
Alertmanager has no environment substitution in its config, so its entrypoint writes
`ALERTMANAGER_WEBHOOK_TOKEN` to a tmpfs file read by `credentials_file`. Reason: the token stays out of
tracked files and off disk.

## D-08 Critical GPU temperature fires without a `for` delay
`GpuTemperatureCritical` (> 85 °C) fires on the first evaluation; the 80 °C warning needs 2 minutes.
Reason: at 85 °C the user should know immediately; warnings tolerate short spikes.
