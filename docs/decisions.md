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

## D-09 Single initial migration
All tables (including those used by later blocks) are created by migration `0001`. Reason: nothing has been
deployed yet; one coherent schema is simpler to review. Later schema changes get their own migrations, and a
test checks that migrations and models never drift.

## D-10 Sessions: 72 h idle, 14 days absolute
Sessions expire after 72 hours without use or 14 days in any case. Reason: the phone app should not ask for
TOTP every day; dangerous actions are protected separately by step-up authentication.

## D-11 Login is one request; TOTP replay is blocked
`POST /v1/auth/login` takes username, password and a TOTP or recovery code. Without a code it answers
`TOTP_REQUIRED`, so the UI can ask for the code on a second screen. The last accepted TOTP time step is
stored per user, so a code cannot be used twice (login and step-up need different codes).

## D-12 How "setup only from localhost" is decided
Setup is allowed when no user exists, the `Host` header is `localhost`/`127.0.0.1`/`[::1]`, no tunnel header
(`CF-Connecting-IP`, `Tailscale-User-Login`) is present, and the client address (after trusted-proxy
resolution) is loopback or a Docker bridge address. Reason: Docker Desktop delivers connections to published
ports from the bridge gateway (172.29.79.1 with the default compose subnet), not 127.0.0.1. Because published ports bind to
127.0.0.1, only this machine can produce such a connection. On a server, keep the ports on 127.0.0.1 and
run setup through an SSH tunnel or locally before exposing the stack.

## D-13 Rate limits are in memory
Login (10 attempts per address per 5 minutes, 5 failures per username per 15 minutes) and step-up
(5 failures per user per 15 minutes) are tracked in the single API process. Reason: one API instance, no
Redis needed; a restart only resets the counters.

## D-14 CSRF: SameSite=Strict plus double-submit token plus Origin check
Session cookie is httpOnly, Secure, SameSite=Strict. A second, readable cookie holds an HMAC of the session
token that the web app must echo in `X-CSRF-Token` on every unsafe request, and any request with a foreign
`Origin` is refused. Reason: defence in depth; SameSite alone does not cover every browser and proxy setup.

## D-15 Remote write encoded by hand
The API encodes Prometheus `WriteRequest` protobuf messages itself (four small messages) and compresses them
with snappy (`cramjam`). Reason: no protobuf toolchain or generated code; verified against the real
Prometheus and with a decoder in the tests.

## D-16 Signed bytes are the transmitted bytes
Commands travel as base64url JSON plus an Ed25519 signature over those exact bytes. Reason: the Go agent
and the Python API never need identical JSON canonicalisation.

## D-17 Online state
An agent device is online while its WebSocket is connected and it sent something in the last 45 seconds.
The API writes `teraops_device_up` every 15 seconds for every device, so "offline for 2 minutes" is a plain
Prometheus rule, even though remote-written series never go stale on their own.

## D-18 Default baseline watts per device type
Server 60 W, desktop 50 W, notebook 15 W, rig 40 W, editable per device. Reason: covers motherboard, fans,
disks and PSU losses that GPU and RAPL readings miss; better than zero for a first estimate.

## D-19 Commands without a result
A sent command with no result after 30 minutes is marked `no_result` (security updates can take a while).
The 120-second expiry only limits when the agent may start a command.

## D-20 Go 1.26 and current dependencies
The agent uses gopsutil v4.26 and coder/websocket v1.8.16, which require Go 1.26, so the build image is
`golang:1.26.12-bookworm` (moved from 1.26.4 in Block 11 to clear Go standard library advisories). Reason: current, maintained libraries; the toolchain only exists in the container.

## D-21 Windows Update through PowerShell COM
The agent searches Windows Update with a fixed PowerShell script that uses the Windows Update Agent COM API
(`Microsoft.Update.Session`, search only). Reason: no CGO or COM bindings in Go; the script never creates an
installer or downloader (a unit test checks this).

## D-22 apt checks use cached package lists
Reports read `apt list --upgradable` without running `apt-get update`. Reason: the check stays read-only and
works without network; Ubuntu refreshes the lists daily. Applying security updates refreshes them first.

## D-23 No CPU temperature on Windows
Windows only exposes CPU temperature through admin-only ACPI thermal zones that often report a fixed value.
Reason: no value is better than a wrong one; GPU temperatures still come from nvidia-smi.

## D-24 Example agent config enables only GPU and service actions
The example `agent.yaml` has `dry_run: true`, enables power limits and service restarts, and keeps shutdown,
reboot and updates off. `pair` creates a config with every action off. Reason: turning dry-run off should
never silently enable the most destructive actions.

## D-25 Shutdown reports before acting; failed pre-stop steps do not block it
The result is sent, the agent waits 2 seconds, then runs the OS command. A pre-stop step that fails or times
out is recorded in the result and the next step runs. Reason: the user must see the outcome, and a hung
`docker compose stop` must not prevent a requested shutdown.

## D-26 React + Vite PWA with a hand-written SVG chart
The web app uses React, React Router and Vite, plus one small QR library. Charts are a custom SVG line
chart instead of a charting library. Reason: a small bundle on phones, no runtime dependencies to patch, and
the chart only needs lines, a crosshair tooltip, a legend and a table view.

## D-27 nginx serves the PWA and proxies the API on the same origin
The web container serves static files and proxies `/v1/` (including the agent WebSocket) to the API. The
browser talks to one origin, so cookies stay `SameSite=Strict` and the CSP can be `'self'` only, with no
inline scripts or styles. nginx overwrites `X-Forwarded-For` with the connecting address, so a client cannot
inject its own.

## D-28 Web tests run inside the image build
`npm run test` runs before `npm run build` in the web Dockerfile, so a broken UI cannot produce an image.

## D-29 One push per incident; only critical resolutions are pushed
Alerts are keyed by Alertmanager fingerprint. Repeat notifications refresh the stored alert without a new push.
Resolution pushes go out for critical alerts only. Reason: phone notifications must stay rare enough to be read.

## D-30 VAPID public key derived from the private scalar
Only `VAPID_PRIVATE_KEY` is configured; the public key served to browsers is computed from it. Reason: one
secret to generate and rotate, and the two can never disagree. A malformed key disables push with a log line
instead of stopping the API.

## D-31 Energy intervals belong to the day they start in
Each 15-second interval is added to the local day of its first reading. Reason: a simple, deterministic split at
midnight; the error is at most one interval per day.

## D-32 Smart plug is a mock until a driver is chosen
`power_source = smart_plug` uses `power_source_config.mock_watts` (or falls back to the estimate). Reason: the
interface and UI exist now; a real Shelly/Tasmota driver is on the roadmap and needs no API change.

## D-33 HiveOS is read-only and polled every 60 seconds
TeraOps only calls `GET /farms/{farm}/workers` on the HiveOS API v2. Rigs get no remote actions from TeraOps
(HiveOS remains the place to manage them). Reason: the user asked for read-only rig stats, and one request per
minute stays far below API limits. HiveOS reports hashrates in kH/s; TeraOps stores H/s.

## D-34 Mock rigs only with the simulator
Without `HIVEOS_API_TOKEN` and `HIVEOS_FARM_ID`, HiveOS is disabled, unless `SIMULATOR_ENABLED=true`, in which
case two mock rigs (`rig-1`, `rig-2`) are created and flagged simulated. Reason: a production install never shows
fake rigs, while the dev stack exercises the whole rig path. Rig power is the GPU power reported by HiveOS plus
the rig baseline (40 W).

## D-35 Simulator is a protocol-level fake agent in Python
The simulator pairs through a simulator-only endpoint (`SIMULATOR_TOKEN`, mounted only with
`SIMULATOR_ENABLED=true`) that issues pairing codes flagged simulated, then uses the normal pairing and
WebSocket protocol, verifies Ed25519 signatures and nonces, and answers every command as dry-run. Reason: it
exercises the same server code paths as the real agent, and simulated devices can never be confused with real
ones.

## D-36 Commands are committed before they are sent
`dispatch` commits the command row (status `pending`) and the "requested" audit entry before sending it, then
marks it `sent` only if no result has arrived yet. Reason: the smoke test found that a fast agent could answer
before the row was committed, and the result was dropped.

## D-37 Smoke test runs on its own throw-away stack
`scripts/smoke-test.ps1` uses compose project `teraops-smoke` on ports 17950/17951 with freshly generated
secrets in `.runtime/` (gitignored), `TEST_HELPERS_ENABLED=true` and `COOKIE_SECURE=false` (plain HTTP on
localhost), and removes containers, volumes, secrets and agent state at the end. Reason: it never touches the
main stack's data, and nothing secret outlives the run. The real agent is paired with the default config
(dry-run, every action disabled), started with `--dry-run`, and is sent no actions.

## D-38 Fixed Docker subnet; only the web proxy is a trusted proxy
The compose network uses `<TERAOPS_NET_PREFIX>.0/24` (default `172.29.79`), nginx sits at `.10`, a Cloudflare
Tunnel connector (if used) at `.11`. The API honours `X-Forwarded-For` only from `.10` and loopback; setup accepts
loopback, the gateway `.1` (this host) and Docker Desktop's `192.168.65.0/24`. Reason: trusting whole private
ranges let any LAN host claim to be `127.0.0.1` (found in the Block 11 review).

## D-39 `reset-admin` CLI as the last-resort account recovery
With shell access to the server, `python -m teraops.cli reset-admin --yes` deletes the account and its sessions,
recovery codes and push subscriptions, keeping devices, history and the audit log; `/setup` reopens (local
only). Reason: a lost phone plus lost recovery codes must not mean re-installing; shell access on the server is
already full control.

## D-40 Power limits set from TeraOps last until reboot
A limit set from TeraOps (one GPU or "Reduce all GPUs") is applied with `nvidia-smi -pl` and is gone after the
next reboot. Boot-time defaults stay in the host's own configuration (on the GPU server a systemd unit applies
them); the agent never edits system files to persist limits. Both dialogs say "Lasts until reboot". Reason: a
remote panel that rewrites boot configuration could leave a host in a state nobody remembers choosing, and a
reboot is a reliable way back to the known defaults.

## D-41 Month projection from measured average power
Projection = energy so far this month + (energy so far / measured hours) x real hours left in the month, per
device; below one measured hour it is "not enough data". The fleet value sums the device projections. Reason: the
old rule spread the energy over every elapsed day, including days before TeraOps ran, and showed about $0.19 for
a month while 2.2 kW was running.

## D-42 Validation errors name the field and carry a message
Every `VALIDATION_ERROR` detail has `field` (dotted body path), `issue` (stable code) and `message` (human text);
a single-field error also replaces the generic top-level message. The web app shows the message under the input.
Reason: "Invalid request" under the tariff form hid that the rejected field was the timezone saved by the same
button.

## D-43 User agent labels from a small ordered rule list
Sessions get a `device_label` ("Edge on Windows", "Safari on iPhone") from a dozen ordered regular expressions in
`teraops/useragent.py`; the raw string stays available. Reason: no parser dependency is needed for a list that
only has to tell one's own browsers apart, and wrong labels are harmless because the raw string is kept.

## D-44 Setup stores the browser's time zone
`/setup` pre-fills the timezone from `Intl.DateTimeFormat().resolvedOptions().timeZone` (editable) and the API
stores it as the energy timezone when it is a valid IANA name, else UTC. Reason: daily and monthly totals are
right from the first day without a trip to Settings.

## D-45 GPU service labels are keyed by GPU UUID and stored on the device
Labels live in a `gpu_labels` JSON column on the device (`{gpu_uuid: label}`), edited in the device's Edit
screen; the simulator can pre-fill them on its own devices only while none are set. Reason: GPU indexes change
when cards are added, moved or fail, the UUID does not; one small JSON column avoids a table for at most a few
labels per device.

## D-46 Action dialogs follow the command to its result
After an action is sent, the dialog stays open and polls the command every second for up to 15 s, then shows
"would run: <command>", "success", "failed: <message>" or "no result yet — see Audit log"; for shutdown and
reboot "sent, machine going down" is final. Reason: "sent" alone did not say whether anything happened, and the
dry-run text is the best check before turning dry-run off.

## D-47 Update descriptions come from the local package cache
On Linux the agent reads each pending package's one-line description with `apt-cache show --no-all-versions`
(the candidate's cached metadata, no network) and reports installed and candidate versions and the repository
pocket as separate fields; on Windows the description is the Windows Update title and the source its first
category. Reason: "noble-security" in the Description column told nothing about the package, while the cache
already holds a readable summary and reading it changes nothing on the host.

## D-48 Chart time axis always spans the selected window
History charts draw `now - range` to `now`, whatever part of it has data, with ticks on local clock boundaries:
1 h every 10-15 min, 24 h every 3-6 h, 7 d daily and 30 d every 5-10 days (dates), the finer step when the chart
is at least 420 px wide. Reason: scaling the axis to the data made a short history look like a full day and
printed the same minute on every tick.

## D-49 Three navigation layouts, never a wrapped one
Phones keep the bottom bar, widths from 768 px to 1099 px get a compact "Menu" dropdown, and 1100 px and wider
the one-line top menu; menu items never wrap (`white-space: nowrap`). Inside grids the gap is the only spacing
between cards. Reason: the top menu wrapped "Add device" and "Audit log" onto two lines, and a sibling margin
rule pushed every card after the first in a grid row lower.

## D-50 nginx accepts 32 KB headers and forwards only TeraOps cookies
The web container sets `large_client_header_buffers 4 32k` and rewrites the `Cookie` header sent to the API to
just `teraops_session` and `teraops_csrf`. Reason: browsers send every cookie set for `localhost` by other local
projects, which overflowed nginx's 8 KB default (400 "Request Header Or Cookie Too Large") and would also reach
the API's own header limit; the API never needs foreign cookies. The fallback is `http://127.0.0.1:7950`.

## D-51 Cards with actions use a body and a footer; grids always stretch
A card with buttons is a flex column with a growing `.card-body` and a `.card-actions` footer, and every grid
keeps `align-items: stretch` (the `start` override on `.grid.two` is gone). Settings uses its own grid: 1 column
on phones, 2 from 768 px, 3 from 1200 px. Reason: cards in a row then share one height and their primary buttons
sit on one line; wrapping the body instead of making every child a flex item keeps normal margins and button widths.

## D-52 Example addresses use documentation ranges; scanner false positives are listed, not hidden
Tests and docs use only 127.0.0.1, the compose subnet 172.29.79.0/24, Docker Desktop's 192.168.65.0/24 and the
documentation ranges (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24); GPU UUIDs in tests are obvious patterns.
The one gitleaks hit, a fixed test vector in `api/tests/conftest.py`, carries an inline `gitleaks:allow` and its
history fingerprint is in `.gitleaksignore` with the reason. Reason: a public repository should not carry addresses
that could be mistaken for a real network, and a scan of the repository should come back clean without
switching rules off.

## D-53 Example addresses in early commits are kept
Commits 3fe4c76 and f7feae6 still contain made-up example addresses in tests and docs (Docker bridge examples,
a 192.168.x example host, a 6.x example hop, the RFC 1918 block list); the current files use documentation ranges
(D-52). Reason: they are made-up examples, not the owner's network, and keeping the history avoids rewriting
every commit hash before the first push.

## D-54 Shell scripts are POSIX sh; agent builds do not stamp VCS data
`gen-secrets.sh`, `build-agent.sh` and `go.sh` use `#!/bin/sh` and only POSIX features (`set -eu`, `$0`, no
`pipefail` or `local`), checked with dash and `shellcheck -s sh`. Builds pass `-buildvcs=false`. Reason: the
documented `sh scripts/...` runs dash on Debian and Ubuntu, which rejects `set -o pipefail`; and under sudo the
golang container runs as root over a checkout owned by another user, so git refuses it ("dubious ownership").
The version is set by the script anyway, so VCS stamping adds nothing.

## D-55 Physical disks are identified by an opaque hash of WWN, else model + serial
The agent reports each disk as `dsk_` + 16 hex digits of SHA-256 over the WWN (udev or sysfs), else over
model + serial, else over the udev bus path (marked `id_source: path`). Kernel names (`sda`, `nvme0n1`) are
display only. Reason: kernel names change between boots, like GPU indexes (GPUs use the UUID for the same
reason), and a hash keeps serial numbers out of Prometheus labels while staying stable for history and alerts.

## D-56 Disk readers never wake a sleeping disk
SMART is read every 10 minutes with `smartctl -n standby`; a disk in standby is skipped and keeps its last
values, shown as "standby, last value from <time>". An HDD's drivetemp sensor is read only when the disk did
I/O in the last interval; otherwise the last reading is shown with its time. Reason: a backup HDD that spins
down should stay down, and reading the sensor of some idle drives resets their spin-down timer. A standby
check counts as a successful check for the "SMART data stale" alert.

## D-57 Physical disk monitoring is Linux only for now
On Windows the agent reports `disk_monitor.supported: false` and the UI says "Linux only". Reason: per-disk
I/O on Windows needs performance counters or WMI whose disk names ("0 C:") are not stable IDs, and SMART
needs extra tooling; the existing per-volume usage keeps working. Revisit if a Windows host needs it.

## D-58 Disk counter alerts compare with the window minimum, not increase()
"Reallocated / offline uncorrectable increased" fire when the value is above its `min_over_time` over 24 h,
"CRC errors increasing" above its minimum over 1 h; pending sectors fire on any value above 0. Temperature
thresholds are per disk type (HDD 50/55, SATA SSD 65/70, NVMe 70/75 °C) and editable in Settings like the GPU
ones (D-05). Reason: SMART counters are absolute gauges read every 10 minutes, not Prometheus counters;
`increase()` extrapolates between sparse points and reads a replaced disk's lower value as a counter reset,
while a window minimum fires on the first real increase and resolves by itself once the window has passed.

## D-59 Per-container disk I/O goes to Prometheus, per-process I/O does not
The agent sends the 10 busiest containers or processes for the live table, and per-container read/write rates
(at most 64 containers) as series labelled `container`. Per-process values are shown live only. Reason: PIDs
and command lines change all the time and would create unbounded series; container names are few and stable,
and are what the owner wants to see in history.

## D-60 Disks are stored per device and disk ID, and kept when they disappear
`device_disks` keeps identity (model, serial, size, type, mounts) and the last SMART values per device and
disk ID. A disk missing from the latest sample stays listed with `present: false` and its last values, and is
deleted only with its device. Reason: a disk that vanished is exactly the one whose last SMART data matters,
and serials stay in the database instead of metric labels (D-55).

## D-61 The PWA assumes every request needs an authenticating proxy's cookie
The manifest link has `crossorigin="use-credentials"`, the manifest is served as `application/manifest+json`
with an explicit `id`, everything it references is same-origin, and the service worker caches only direct,
successful same-origin responses (never a redirect), under a new cache name. Reason: in production Cloudflare
Access guards the whole hostname; browsers fetch the manifest without cookies by default, so Access answered with
its login redirect and Android refused to install the app, and a service worker that cached any response could
store that redirect as the offline shell or an icon. Bypass rules for static files become optional.

## D-62 Setup stores the admin as pending until the first TOTP code is confirmed
`/v1/setup/start` creates the account with `totp_confirmed_at` empty and a 30-minute enrolment window (was 15
minutes, held only in the browser). Such an account cannot log in. While no account has confirmed TOTP, `/setup`
offers to restart the enrolment: a new secret and window, and the username and password chosen again; the old
enrolment token is refused. The restart is gated exactly like the first setup (D-12: local host, local address,
no tunnel headers) and is audited (`setup_enrolment_restarted`). `reset-admin` also removes a pending account.
Reason: in production the SSH tunnel dropped during enrolment and the only way out was wiping the database; an
account that never confirmed a code has never been usable, so letting the local operator restart it gives away
nothing that first-run setup does not.

## D-63 Disk temperature colours come from the API, using the saved thresholds per disk type
The API adds `temp_warning_c`, `temp_critical_c` and `temperature_level` to each disk and `disk_temperature_level`
to the device summary, comparing each disk with the Settings thresholds for its type (strictly above, like the
alert rules). The overview card colours "Disk max temp" by the worst level over all disks, not by the hottest
disk's own limits. Reason: the UI used built-in defaults, so an edited threshold changed the alerts but not the
colours; and with mixed disks the hottest one is not always the one in trouble (an HDD at 53 °C is over its limit
while an NVMe drive at 60 °C is fine). Computing it server-side keeps one comparison for UI and alerts.

## D-64 Security updates set NEEDRESTART_MODE=l, and results show each command's environment
`apply_security_updates` runs apt with `DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l LC_ALL=C`, and every
"would run" line, result and audit entry shows that environment before the command. Result messages are capped at
the server's 1000 characters, and the full command lines also go into the audit entry. Reason: on Ubuntu 22.04
and later dpkg runs needrestart after upgrades, and in non-interactive mode it may restart services itself,
including docker and containerd, which takes every container down; list mode only reports them, and restarts stay
a decision for a quiet time. Showing the environment lets the dry-run prove it before a real run, and a long
package list must not make the server drop the result. Agent version 0.2.1.

## D-65 The agent unit runs as root without User=root or RestrictSUIDSGID, and security updates check first
The systemd unit no longer sets `User=root` or `RestrictSUIDSGID=true`; it keeps `NoNewPrivileges=true` and the
other protections. Before a dry-run or real run of `apply_security_updates` the agent checks that it has
`CAP_SETUID`, `CAP_SETGID`, `CAP_CHOWN`, `CAP_DAC_OVERRIDE` and `CAP_FOWNER`, that it may set a setuid bit, and
that every installed kernel metapackage and NVIDIA driver package is on hold; it refuses with the cause otherwise.
A failed step reports its last 20 output lines within the 1000-character limit. Update items carry `protected`
next to `held`, and `held` means a real hold. Reason: in production a real run failed with
`seteuid 42 failed`. With an explicit `User=` systemd switches user itself and keeps only `CAP_SETPCAP` and
`CAP_SYS_ADMIN` as inheritable; `NoNewPrivileges` then stops exec from regaining the full set, so `CAP_SETUID` was
missing and apt could not drop to `_apt`. `RestrictSUIDSGID` would have broken dpkg next, on any package with a
setuid program. Both were proven by removing one directive at a time under systemd. apt's
`APT::Sandbox::User=root` would hide the first problem and not the second, so the agent reports instead. The hold
check exists because `never_upgrade` only stops TeraOps from naming a package: apt can still upgrade a kernel or
the NVIDIA driver as a dependency, which on a GPU server means a reboot into a driver that may not build. Agent
version 0.2.2.

## D-66 GPU status is computed by the API, and "busy" means any sample above 5 % in the last minute
Each GPU gets a state in the device summary: `critical` or `warning` above the Settings temperature limits
(strictly above, like the alert rules and D-63), else `working` above 5 % utilization and `idle` at or below. The
overview card and the GPU table draw one dot per GPU (grey ring idle, green working, amber warning, red critical)
with the state in text for screen readers and a tooltip with utilization, temperature, power and the service
label. The Apply security updates, Reboot and Shut down dialogs ask `GET /v1/devices/{id}/gpu-activity` when they
open and name every GPU whose highest utilization in the last minute was above 5 %; they warn and never block.
Reason: temperature matters more than load, so a hot idle card still shows hot; computing states in the API keeps
the dots, the GPU table colours and the alerts on the same limits. The peak over a minute rather than the
average or the latest sample, because jobs such as speech-to-text work in bursts with idle gaps between batches,
and a warning that fires once too often costs a sentence while one that misses a running job costs the job.
