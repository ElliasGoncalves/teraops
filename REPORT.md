# TeraOps build report

Status: all 13 build blocks done (0 to 12), plus fix-up round 1 (blocks 13 to 17), fix-up round 2 (blocks 18
and 19), round 3 (blocks 20 to 22: deployment fixes and per-physical-disk monitoring) and round 4 (blocks 23 to
25: fixes from the production deploy behind Cloudflare Access). Every block ended with green tests and its own commit. This report covers
what was built, how to run it, the test results, the main decisions, and what is left to do by hand.

## What was built

| Part | What it is |
|---|---|
| `api/` | FastAPI service (Python 3.12, SQLAlchemy 2 async, Alembic, Postgres 16). It handles setup, login with password + mandatory TOTP and recovery codes, sessions, CSRF, step-up auth, rate limits and the audit log. It also covers device pairing, the agent WebSocket hub, Ed25519-signed commands, remote write to Prometheus, history through fixed PromQL templates, the Alertmanager webhook, Web Push (VAPID), energy accounting, settings, read-only HiveOS polling with a mock, and a maintenance CLI |
| `agent/` | Go agent: a single static binary for linux/amd64 and windows/amd64. It collects CPU, RAM, disk, network, valid CPU temperature, RAPL power and per-GPU data (nvidia-smi, GPUs identified by UUID). It checks for pending updates through apt and Windows Update without installing anything, and verifies signed commands (nonce, expiry, replay). Actions are allowlisted in `agent.yaml`, run pre-stop steps, validate power limits, and apply security-only apt upgrades. It supports `--dry-run` / `dry_run`, and ships with a systemd unit and Windows service instructions. From 0.2.0 it also reports every physical disk on Linux (read-only): stable ID, model, type, mounts, temperature, SMART without waking sleeping disks, live I/O and the top disk users by container or process |
| `web/` | React + Vite PWA served by nginx. Screens: login + 2FA, setup with QR code, Overview (fleet tiles, device grid, fleet "Reduce all GPUs"), Device detail (charts for 1h/24h/7d/30d, GPU table with power-limit control, updates, actions with danger warnings, commands), Add device, Alerts, Energy, Audit, Settings. Mobile-first and dark theme; works offline as an app shell; push notifications |
| Infrastructure | Compose project `teraops` with health checks and `restart: unless-stopped`: Postgres, Prometheus (30 days, 18 alert rules), Alertmanager and the web proxy, plus Grafana behind the `grafana` profile. Ports: web `127.0.0.1:7950`, API `127.0.0.1:7951`, Grafana `127.0.0.1:7952` (profile only) |
| `simulator/` | Dev-only devices speaking the real agent protocol: gpu-server (mirrors the real host: i5-10400, 32 GB, 1 TB + 2 TB SSD, GPUs 0-4 = GTX 1660 SUPER 80 W, RTX 3070 110 W, GTX 1660 SUPER 80 W, RTX 3070 110 W, RTX 3070 110 W, with service labels), backup-server (250 GB SATA SSD + 8 TB HDD with a slowly rising CRC count), trading-pc, notebook-1 and notebook-2, plus mock HiveOS rigs rig-1 and rig-2. All are flagged simulated, answer every command in dry-run, are off unless `SIMULATOR_ENABLED=true`, and can be removed with one command |
| `scripts/` | `gen-secrets` (PowerShell and sh), `build-agent`, `go` (Go in Docker), `smoke-test.ps1`, `make-icons.py` |
| `docs/` | `api.md`, `agent.md`, `security.md`, `deploy.md`, `runbook.md`, `roadmap.md`, `decisions.md` (63 entries) |

## How to run it

```powershell
.\scripts\gen-secrets.ps1          # creates .env with generated secrets; prints only key names
docker compose up -d --build
```

Then open <http://localhost:7950/setup> on this machine. This was checked from a fresh `git clone` into a
scratch folder: those two commands brought every service up healthy, and `/setup` was reachable. The scratch
stack and its folder were removed afterwards.

The main stack is running on this desktop right now with an empty database (no admin yet).

## Tests

| Suite | Count | Result | How to run |
|---|---|---|---|
| API (pytest) | 186 | all pass, 0 skipped | `cd api; .venv\Scripts\python -m pytest` |
| Web (vitest) | 79 | all pass, 0 skipped | `cd web; npm test` (also runs inside the image build) |
| Go agent | 71 | all pass, 1 skipped (the real pre-flight, opt-in) | `scripts\go.ps1 test ./...` |
| Simulator | 19 | all pass, 0 skipped | `api\.venv\Scripts\python -m pytest simulator/tests` |
| Alert rules (promtool) | 8 disk rules | check and unit tests pass | `promtool check rules` and `promtool test rules prometheus/tests/disks_test.yml` |
| End to end | 28 checks | 28 pass | `scripts\smoke-test.ps1` (about 3 minutes) |

Counts are after round 5 (2026-12-22). Round 4 ended at API 181, web 64, Go 61, simulator 18 and 28 smoke checks
(Go 61 includes agent 0.2.1). Round 3 ended at API 171, web 57, Go 58, simulator 18 and 27 smoke
checks; round 2 at API 150, web 48, Go 39, simulator 15 and 21 smoke
checks; the first build at API 119, web 22, Go 38, simulator 11 and 19 smoke checks.

The smoke test runs on its own throw-away stack (project `teraops-smoke`, ports 17950/17951) and checks these
things end to end:

1. Stack health, that API docs are off in production, and that the manifest link asks for credentials and the
   manifest is served as `application/manifest+json`.
2. A test admin created through the API test helper.
3. Login with password + TOTP, and rejection of a wrong password.
4. Simulated devices pairing, their GPU metrics arriving in history through Prometheus, and the GPU service
   labels pre-filled by UUID.
5. A request with a 20 KB `Cookie` header through nginx (what a browser sends on a busy `localhost`), and mock
   rigs.
6. A hot GPU firing `GpuTemperatureCritical`, and a disconnected device firing `DeviceOffline`.
7. A power-limit change:
   - refused without step-up;
   - run as a dry-run with step-up, with the exact `would run: nvidia-smi -i <uuid> -pl 105` result;
   - its step-up token refused on reuse;
   - its audit entries present.
8. The real Windows agent on this desktop:
   - built from `dist/`;
   - paired with a config that has `dry_run: true` and every action disabled;
   - run as a normal user process with `--dry-run`, no admin rights and no service;
   - real metrics confirmed in the API and in history;
   - physical disks reported as "Linux only";
   - stopped at the end.
9. Physical disks: the simulated gpu-server shows two SATA SSDs on `/` and `/data` with SMART OK, per-disk
   temperature and read/write history, top disk users and the card's disk max temperature; the backup HDD's
   rising CRC count fires `DiskCrcErrorsIncreasing`.

Afterwards it removes the containers, volumes, generated secrets and agent state. No action was ever sent to the
real agent. This desktop was not shut down, rebooted or updated.

Other checks:

- **Dependency and vulnerability scans:** `npm audit` found 0, `pip-audit` found no known vulnerabilities, and
  `govulncheck` is clean after moving Go from 1.26.4 to 1.26.12.
- **Config validation:** `promtool` and `amtool` passed.
- **Secrets scan:** run over all tracked files and the full git history. It is clean.

### Not tested against the real thing

| Area | What was done instead | What is still needed |
|---|---|---|
| Linux agent | Unit tests for apt parsing, nvidia-smi, the command plan and the action executor | Run it on a real Linux host (there is no SSH to any machine during this build) |
| Physical disk collector | Unit tests on fixture sysfs, udev, proc and recorded `smartctl --json` output (SATA SSD, HDD, NVMe, USB bridge, standby, permission denied); one run against the real kernel of the Docker VM (IDs from WWN, I/O rates, "install smartmontools" hint) | Real SMART reads, drivetemp and top users on the GPU server and the backup box |
| HiveOS | Tested only against recorded-format responses and the mock | Needs the real API with your token |
| Web Push to a real browser | Payload encryption and VAPID headers tested against a captured HTTP call | Real delivery needs HTTPS and a phone |
| The UI in a real browser | Component and page tests, a check that the built app is served, and (round 2) a headless Edge run of the production build with mocked API data that measured the Settings, Add device and Overview card rows at 375, 900 and 1400 px | A pass by hand on a real phone |

## Problems found and fixed along the way

- **LAN clients could pose as `127.0.0.1`.** The API trusted `X-Forwarded-For` from all private ranges, so a
  LAN host could do this and reach `/setup` before it was completed. Fixed with a fixed Docker subnet: only the
  web proxy's address is trusted (D-38).
- **Fast command results were lost.** A fast agent could answer before the command row was committed, and its
  result was dropped. Found by the smoke test and fixed (D-36), with a regression test.
- **The agent checksum script was wrong on Windows.** `build-agent.ps1` included `SHA256SUMS` in its own hashes.
- **Settings could crash on a bad timezone.** An unknown timezone returned 500 instead of 422.

## Fix-up round 1 (2026-12-18)

Changes from the first review in a real browser with the simulator. One commit per block.

| Block | Change |
|---|---|
| 13 | **Tariff save.** Root cause confirmed in the API log: the tariff PATCH succeeded (200); the timezone PATCH sent by the same button failed (422), and its generic "Invalid request" showed under the tariff. The web app already sent `null` for empty Supply/Delivery; the API now also accepts `""` for them. |
| 13 | **Field-level validation errors.** Every detail has `field`, `issue` and `message`; one rejected field also replaces the generic message. Settings shows the message under the input (D-42). |
| 13 | **Month projection** = energy so far + average measured power × hours left in the month, per device and fleet; under one measured hour it says "not enough data" (D-41). |
| 13 | **Recovery codes left** now reads "10 of 10" from `GET /v1/auth/security` (the old value stayed empty after `/setup`). Sessions show "Edge on Windows" with the raw user agent in a tooltip (D-43). `/setup` pre-fills the browser's time zone (D-44). |
| 14 | **Power limits last until reboot** (D-40), stated in both power dialogs and in docs/agent.md. **Action dialogs follow the command** for up to 15 s and show `would run: ...`, `success`, `failed: ...` or "no result yet — see Audit log" (D-46). **GPU Service column** with labels keyed by GPU UUID, edited in Edit device, used in chart legends as "GPU 3 · Tributune worker 1" (D-45). |
| 15 | **Pending updates**: Description is the package's one-line description from the local apt cache (or the Windows Update title) plus installed → candidate version; the repository pocket moved to a Source column (D-47). |
| 16 | **Layout and charts**: the top menu never wraps (compact menu from 768 to 1099 px), grid cards align (a sibling-margin rule pushed every card after the first down), chart axes span the selected window with sensible ticks, empty energy days draw no bar (D-48, D-49). |
| 17 | **Simulator** mirrors the real GPU server (i5-10400, 32 GB, 1 TB + 2 TB SSD, GPU order and limits, made-up UUIDs, pre-filled service labels). **nginx** accepts 32 KB headers and forwards only the TeraOps cookies to the API, fixing "400 Request Header Or Cookie Too Large" on `localhost` (D-50). |

When the main stack was rebuilt, the simulated devices were removed and paired again, so the new GPU UUIDs and
order start with a clean history (the admin account, settings and audit log were kept).

## Fix-up round 2 (2026-12-18)

| Block | Change |
|---|---|
| 18 | **Settings layout.** Cards in a row now share one height and their action buttons sit on one line at the bottom: cards with buttons have a growing body and an action footer, and no grid opts out of `align-items: stretch` any more. Settings has its own grid: 1 column on phones, 2 from 768 px, 3 from 1200 px. The other pages were checked: the Add device form and the Overview device cards (alert and tag chips) had the same problem and were fixed the same way; Energy, Alerts, Audit log and Device detail have no uneven card rows. Verified in headless Edge at 375, 900 and 1400 px: equal heights, aligned buttons, no horizontal scroll (D-51). |
| 19 | **Pre-push review** (read-only; full report in `.runtime/prepush-review.md`, not tracked). gitleaks over all history and the working tree, plus scans for addresses, IDs, emails, user paths, AI mentions, commit identity and hygiene. Results: secrets PASS (one false positive, a fixed test vector, now marked), commit identity PASS, emails PASS, AI mentions PASS, hygiene PASS after cleanup. Addresses: PASS in the working tree after cleanup, but older commits still contain synthetic test and example addresses (Docker bridge examples, a 192.168.x example "LAN host", a 6.x example hop, the old RFC 1918 default ranges); history was not rewritten, so this waits for a decision. Cleanup commit `chore: pre-push cleanup`: documentation address ranges in tests and docs, `agent/state.json` and `*.token` ignored, repository links in README, deploy guide and agent unit (D-52). |

## Round 3 (2026-12-21)

The stack now runs on two Linux hosts (GPU server and backup box) with agents 0.1.0 in dry-run. This round fixed
two deployment bugs found there and added per-physical-disk monitoring. Agents stay dry-run; the new feature only
reads, opens no port and adds no action.

| Block | Change |
|---|---|
| 20 | **Deployment fixes.** `gen-secrets.sh`, `build-agent.sh` and `go.sh` are POSIX sh: `sh scripts/gen-secrets.sh` failed under dash with "Illegal option -o pipefail"; checked with dash in a container and `shellcheck -s sh`, and `bash scripts/...` still works. `build-agent.sh` under sudo failed with git "dubious ownership"; builds now pass `-buildvcs=false` (deploy.md updated, D-54). |
| 21 | **Agent disk collector (Linux).** Disks keyed by an opaque hash of the WWN, else model + serial, never `sdX` (D-55); loop, ram, zram and dm devices skipped; partitions, LVM and LUKS mapped to their disk's mounts; model, size, type and transport; temperature from drivetemp or NVMe hwmon, else SMART, else "not available"; SMART every 10 minutes with `-n standby` (D-56); live I/O from `/proc/diskstats`; top 10 disk users from `/proc/<pid>/io` grouped by Docker container (name from `config.v2.json`, never the socket); hints "install smartmontools", "needs root or CAP_SYS_RAWIO", "not available via USB bridge". Windows reports "Linux only" (D-57). |
| 22 | **API, alerts and UI.** `device_disks` table (migration 0003) with identity and last SMART per device and disk (D-60); `GET /v1/devices/{id}/disks`; per-disk metrics labelled `device_id` and `disk_id` only, per-container I/O series (D-59). Eight alert rules with promtool tests and runbook entries: temperature per type (HDD 50/55, SATA SSD 65/70, NVMe 70/75 °C, editable in Settings), reallocated / offline uncorrectable increase, pending > 0, CRC rising within 1 h, SMART failed or NVMe critical warning, SMART stale while online; increases use the window minimum, not `increase()` (D-58). Device detail: Disks section with one card per disk, per-disk history (temperature, read/write, IOPS, busy %) and a live Top disk users table; overview cards show "Disk max temp" and a red badge when a disk is not healthy. Simulator disks with made-up serials and WWNs. Agent version 0.2.0. |

### Server requirements for disk monitoring

On each Linux host running agent 0.2.0:

1. **Package:** `sudo apt install smartmontools` (7.0 or later, for `smartctl --json`). `smartd` is not needed.
2. **Kernel module:** `sudo modprobe drivetemp`, and keep it across reboots with
   `echo drivetemp | sudo tee /etc/modules-load.d/drivetemp.conf` (SATA temperatures; NVMe needs nothing).
3. **Agent user and capabilities:** keep the provided systemd unit (runs as root; from agent 0.2.2 without
   `User=root`, see round 5 and D-65). Root gives `CAP_SYS_RAWIO`
   for SMART, read access to every `/proc/<pid>/io` (`CAP_SYS_PTRACE`) and to `/var/lib/docker/containers`
   (`CAP_DAC_READ_SEARCH`). No unit change is needed; the unit does not set `PrivateDevices`, so `/dev/sd*` and
   `/dev/nvme*` stay visible.
4. **Upgrade:** build with `sudo sh scripts/build-agent.sh`, copy `dist/teraops-agent-linux-amd64` to
   `/usr/local/bin/teraops-agent`, then `sudo systemctl restart teraops-agent`. `agent.yaml` needs no change
   (`disks:` defaults to enabled); `dry_run` stays as it is.

## Round 4 (2026-12-22)

TeraOps runs in production behind Cloudflare Access and is installed as a PWA on Android with push working. This
round fixes what that deploy found.

| Block | Change |
|---|---|
| 23 | **PWA behind an authenticating proxy.** The manifest link now has `crossorigin="use-credentials"`: without it the browser fetched the manifest without cookies, Access answered with its login redirect and Android said "This app cannot be installed". nginx now serves the manifest as `application/manifest+json` (it was `application/octet-stream`), and the manifest has an explicit `id`. Every file the page and manifest reference is same-origin, and the service worker is registered from `/sw.js` with scope `/`. The service worker no longer caches redirected or failed responses: before, an expired Access session could have been stored as the offline shell or as an icon (new cache name `teraops-shell-v2` drops old caches). A test builds the app and checks the built `index.html`, the manifest and the service worker. New deploy.md section "Behind an authenticating proxy": application session length, WebSockets, no rule on `/v1`, optional static bypass (D-61). |
| 24 | **TOTP enrolment that can be resumed.** `/setup/start` now stores the admin as pending (TOTP not confirmed) with a 30-minute window instead of 15 minutes held only in the browser. A pending account cannot log in. While no account has confirmed TOTP, `/setup` offers **Restart enrolment** (new `POST /v1/setup/restart-enrolment`): a new secret and window, username and password chosen again, the old token refused, audited as `setup_enrolment_restarted`, and only under the D-12 local-only rules. `reset-admin` reports and removes pending accounts too. Migration 0004 marks existing accounts as confirmed (D-62). |
| 25 | **Disk temperature colours from Settings.** The API compares each disk's temperature with the saved thresholds for its type (`temp_warning_c`, `temp_critical_c`, `temperature_level`) and gives the device card `disk_temperature_level`, the worst level over all disks. The disk cards and the overview card use these instead of built-in defaults (D-63). Both round 3 known issues are removed from this report. |

### Server-side steps for round 4

- Rebuild and restart: `git pull && docker compose up -d --build` (the web image for blocks 23 and 25, and the API
  image for migration 0004 and blocks 24-25; migrations run on start).
- On the phone, open the site once in the browser so the new service worker (cache `teraops-shell-v2`) takes
  over, then reopen the installed app.
- Optional: delete the "TeraOps PWA files" bypass application in Cloudflare Access after checking that installing
  the app works without it.
- Agents need nothing.

## Round 5 (2026-12-22)

On the GPU server a real **Apply security updates** failed (`E: seteuid 42 failed - seteuid (1: Operation not
permitted)`, `Sub-process https returned an error code (112)`); dry-runs had been fine.

**Root cause.** The systemd unit shipped in this repo set `User=root` together with `NoNewPrivileges=true`. With an
explicit `User=` systemd switches user itself and keeps only `CAP_SETPCAP` and `CAP_SYS_ADMIN` as inheritable
(`CapInh: 0000000000200100`); `NoNewPrivileges` then stops exec from regaining the full set, so the agent ran with
`CapEff: 000001ffffffff7f`, everything except `CAP_SETUID`. apt switches to its `_apt` user to download, and could
not. The same unit also set `RestrictSUIDSGID=true`, which would have failed next: dpkg cannot set setuid bits when
it upgrades `login`, `sudo` or `passwd`. Both were reproduced under real systemd in an Ubuntu 24.04 container
(the repo's unit gave exactly the production `CapInh`/`CapEff`), removing one directive at a time; removing
`User=` or `NoNewPrivileges` alone restores `000001ffffffffff`, nothing else does. The agent's Go code and
dependencies make no capability or setuid calls.

| Block | Change |
|---|---|
| 26 | **Real security updates work (agent 0.2.2).** The unit drops `User=root` and `RestrictSUIDSGID=true` and keeps `NoNewPrivileges`, `ProtectHome=read-only`, `PrivateTmp`, `ProtectKernelTunables`, `ProtectControlGroups` and `LockPersonality`; a Go test fails if those directives or other capability limits come back. Before a dry-run or real run the agent checks its capabilities, that it can set a setuid bit, and that every installed kernel metapackage and NVIDIA driver package is on hold, refusing with "kernel/NVIDIA packages are not held — hold them first: sudo apt-mark hold ..." otherwise; the dry-run shows "checks passed: ...". A failed step reports its last 20 output lines within 1000 characters, shown as lines in the action dialog and the Audit log. Update items now carry `protected` next to `held`: the Pending updates table says `held` only for real holds and `protected (not held)` for the rest. apt's `APT::Sandbox::User=root` was not used: it would not fix dpkg (D-65). |
| 27 | **GPU activity at a glance.** A status dot per GPU on the overview card and in the GPU table: grey ring idle (≤ 5 %), green working, amber at the warning temperature, red critical (temperature limits from Settings, computed by the API), with a tooltip (utilization, temperature, power, service label) and the state in text for screen readers. The Apply security updates, Reboot and Shut down dialogs name GPUs whose utilization peaked above 5 % in the last minute ("GPU 3 · <label> is busy") before the password step; a warning, not a block. New `GET /v1/devices/{id}/gpu-activity`. The simulator mixes busy, idle and bursty GPUs (D-66). |

### Server-side steps for round 5

Run on the GPU server from the repo checkout, after pulling these commits:

1. Build agent 0.2.2 and the unit: `sudo sh scripts/build-agent.sh` (writes `dist/`).
2. Replace the unit (a drop-in cannot remove `User=root` cleanly):
   `sudo install -m 0644 dist/teraops-agent.service /etc/systemd/system/teraops-agent.service`.
   Check `systemctl cat teraops-agent`: no drop-in may set `User=` or `RestrictSUIDSGID=`; remove any that does.
3. `sudo systemctl daemon-reload`
4. Install the agent: `sudo install -m 0755 dist/teraops-agent-linux-amd64 /usr/local/bin/teraops-agent`, then
   `sudo systemctl restart teraops-agent`. `agent.yaml` needs no change.
5. Verify: `grep -E 'Cap(Inh|Eff)|NoNewPrivs' /proc/$(systemctl show -p MainPID --value teraops-agent)/status`
   shows `CapInh: 0000000000000000`, `CapEff: 000001ffffffffff`, `NoNewPrivs: 1`; the device page shows agent 0.2.2.
6. The failed run stopped at `apt-get update`, before dpkg; `sudo dpkg --audit` should print nothing.
7. Run **Apply security updates** as a dry-run. If it says the kernel/NVIDIA packages are not held, run the
   `sudo apt-mark hold ...` line it gives, check `apt-mark showhold`, and dry-run again until it says
   "checks passed". Then the real run.
8. API and web: `docker compose up -d --build api web` (no migration).

## Key decisions

All 66 are in [docs/decisions.md](docs/decisions.md). The ones that matter most day to day:

- **Toolchains in Docker:** nothing was installed globally; Go always runs in `golang:1.26.12-bookworm` (D-01, D-20).
- **API style:** ClassOne API conventions with a `{"data": ...}` envelope and prefixed ids (D-02, D-04).
- **Dry-run first:** actions are dry-run until enabled per device, and the example config enables only GPU and
  service actions (D-24).
- **Shutdown order:** the agent reports the result before it acts; a failed pre-stop step does not block the
  shutdown (D-25).
- **Alert thresholds:** editable in the UI and written as Prometheus series, so the alert rules need no
  reload (D-05).
- **Notifications:** one push per incident; only critical resolutions are pushed (D-29).
- **Energy:** GPU power + RAPL + baseline per device type (server 60 W, desktop 50 W, notebook 15 W, rig 40 W),
  integrated every 15 s with gaps capped (D-18, D-31). The tariff defaults to 0.252 USD/kWh, with an optional
  supply/delivery split.
- **HiveOS:** read-only, polled every 60 s. Mock rigs appear only with the simulator (D-33, D-34).
- **Account recovery:** `reset-admin` on the server is the last resort if the phone and every recovery code are
  lost (D-39).

## Known issues

- Agent traffic on the LAN is plain HTTP/WebSocket. Commands are signed, but device tokens are not encrypted in
  transit. Use Tailscale for anything outside the LAN ([security.md](docs/security.md)).
- Rate limits are in memory, so they reset when the API restarts.
- **Windows:**
  - Windows devices report no CPU temperature (D-23).
  - Windows updates are reported but cannot be installed remotely yet.
- Shutdown cannot be undone remotely until Wake-on-LAN or a smart plug exists ([roadmap.md](docs/roadmap.md)).
- **Seen once, not reproduced:**
  - The full API test run hung once (every file passed on its own, and every full run since passed).
- **Local web tests on Windows:** Vitest fails every file with "Cannot read properties of undefined (reading
  'config')" when started from a lowercase drive path (`c:\Projetos\...`, as some editor terminals do). Run it
  from `C:\Projetos\TeraOps\web` (capital C); the Docker image build is not affected.

## Manual steps left for you

1. **Create the admin.** Open <http://localhost:7950/setup> on this desktop and create the account. Scan the QR
   code with an authenticator app, and store the 10 recovery codes offline. (Or do this on the server after
   moving; see below.)
2. **Enable push.**
   1. Push needs HTTPS, so do it after exposing TeraOps through Tailscale or Cloudflare (`docs/deploy.md` step 4).
   2. On the phone, open TeraOps and add it to the home screen.
   3. Open it from the icon, then go to Settings → Notifications → Enable, then Send test.
3. **Run agents on the other machines.** For each machine:
   1. Go to Add device, then copy the binary from `dist/` (build it with `scripts\build-agent.ps1`) and run the
      shown `pair` command.
   2. Install it as a service: `agent/deploy/teraops-agent.service` on Linux, or
      `agent/deploy/windows-service.md` on Windows.
   3. Keep `dry_run: true` until the "would run" lines in Audit look right.
   4. Then enable only the actions you want in that machine's `agent.yaml`.
4. **HiveOS (optional).** Create a read-only API token in HiveOS and set `HIVEOS_API_TOKEN` and `HIVEOS_FARM_ID`
   in `.env`, then run `docker compose up -d api`.
5. **Tariff and timezone.** Set them in Settings (defaults: 0.252 USD/kWh; the timezone is pre-filled from the
   browser during setup).
6. **Back up `.env`.** Copy it somewhere safe and offline. It is the only copy of the signing and encryption keys.
7. **GPU service labels on the real server.** After its agent pairs, open the device → Edit and name each GPU
   (labels follow the GPU UUID, so they survive a change of slot order).
8. **Boot-time power limits.** Keep them in the GPU server's own systemd unit (example in `docs/agent.md`): limits
   set from TeraOps last only until the next reboot (D-40).

## Server handoff (draft)

Moving TeraOps from this desktop to the always-on Linux server, for whoever does it. Placeholders:
`<SERVER_HOST>` and `<SERVER_TAILNET_NAME>`.

**Before:** you need Docker Engine with Compose, git, and Tailscale on the server and the phone (or a
Cloudflare account; see deploy.md option B). Decide which machine hosts TeraOps; it must stay on.

**Steps:**

1. On the desktop, stop the local stack with `docker compose down`. It holds only test data, so there is nothing
   to migrate. Keep the desktop's `.env` out of this: the server gets fresh secrets.
2. On the server, clone the repository to `/opt/teraops` and run `sh scripts/gen-secrets.sh`.
3. In `.env` set these values:
   - `PUBLIC_BASE_URL=https://<SERVER_TAILNET_NAME>`
   - `AGENT_API_URL=http://<SERVER_HOST>:7951`
   - `COOKIE_SECURE=true`
   - `SIMULATOR_ENABLED=false`
   - `TEST_HELPERS_ENABLED=false`
4. Run `docker compose up -d --build`, then `docker compose ps` (all services healthy).
5. Run setup over an SSH tunnel:
   1. From the desktop, run `ssh -L 7950:127.0.0.1:7950 <user>@<SERVER_HOST>`.
   2. Open `http://localhost:7950/setup` and create the admin.
6. Add `docker-compose.override.yml` to publish the API to the LAN or tailnet (`"<SERVER_HOST>:7951:8000"`),
   then run `docker compose up -d`. Firewall port 7951 to the LAN or tailnet only.
7. Run `sudo tailscale serve --bg --https=443 http://127.0.0.1:7950`. Open `https://<SERVER_TAILNET_NAME>` on
   the phone, install the app, and enable notifications.
8. Install the agents on each machine, all in dry-run first:
   1. the server itself;
   2. the backup server;
   3. the trading PC;
   4. the desktop;
   5. the notebooks.
9. Check the result:
   1. every device is online in Overview, with charts filling in;
   2. Audit shows "would run" entries for a test power-limit change on the GPU server;
   3. Settings → Notifications → Send test reaches the phone.
10. Turn off `dry_run` per machine, one at a time, for the actions you have reviewed.

**Rollback:** run `docker compose down` on the server; the agents keep retrying until a server is back. Data stays
in the Docker volumes unless you add `-v`.

**After:**
- Set up a daily `pg_dump` (see deploy.md, Operations).
- Keep `.env` backed up offline.
- Pick the first roadmap item: Wake-on-LAN, so a remote shutdown is reversible.

## Commits

Newest first; the commit that updates this report for round 5 sits on top of these.

```
feb8ae6 Block 27: GPU activity at a glance
b05a481 Block 26: fix real security updates (agent 0.2.2)
779e5dd Agent 0.2.1: run security updates with NEEDRESTART_MODE=l, show each command's environment in results, cap result messages and keep full commands in the audit
1023420 Update report and progress for round 4
4825214 Colour disk temperatures by the thresholds saved in Settings for each disk type, computed by the API
18e4c07 Make TOTP enrolment resumable: store the admin as pending, 30-minute window, local-only restart with a new secret, no login until confirmed, reset-admin covers it
b1e0f61 Install the PWA behind an authenticating proxy: fetch the manifest with credentials, serve it as a manifest, never cache redirects in the service worker, document proxy settings
02ba903 Update report and progress for round 3
2d70646 Physical disks in API, alerts and UI: disk inventory and SMART per device, per-disk metrics and alert rules, Disks section with history and top disk users, simulator disks, agent 0.2.0
bcfc0c5 Agent: physical disk monitor with stable IDs, mount mapping, temperature, SMART without waking disks, live I/O and top disk users
0887393 Make shell scripts POSIX sh so they run under dash, build the agent with -buildvcs=false so it works under sudo
41607ac Record decision to keep example addresses in early commits
8ca88f6 Update report and progress for fix-up round 2
582cd9b chore: pre-push cleanup
f11eb3c Align Settings, Add device and device cards: equal row heights, action buttons at the bottom of each card
676a9ce Mirror the real GPU server in the simulator with service labels, accept large localhost cookies in nginx, update report for fix-up round 1
c922245 Keep the top menu on one line with a compact menu, align card grids, span chart axes over the selected window, leave empty energy days blank
4ae4eed Describe pending updates with the package summary and version change, move the repository pocket to a Source column
f5c562c Show command results in action dialogs, mark power limits as lasting until reboot, add GPU service labels keyed by UUID
745b2ed Fix tariff save, name fields in validation errors, measured-power month projection, recovery code count, session labels, setup timezone
b9a3991 Add final build report
54f8c49 Refresh README: simulator, development and test commands
f7feae6 Harden proxy trust, update Go toolchain, add security, deploy, runbook and roadmap docs
abb808f Add device simulator, simulated-device removal and end-to-end smoke test
5eada19 Add read-only HiveOS integration with mock rigs
855e9fe Add energy summary, settings API and per-device power source
9250a31 Add alerts: Alertmanager webhook, alert list and ack, Web Push delivery
11d7bda Add web PWA: React app, all screens, service worker, nginx container
f891ea2 Add Go agent: metrics, nvidia-smi, update checks, signed command verification, allowlisted actions with dry-run
64d3d9f Add devices, pairing, agent WebSocket hub, signed commands, metrics remote write and history queries
3fe4c76 Add API core: settings, models, migrations, setup, login with TOTP, sessions, step-up auth, rate limits, audit log
5aa640d Add infrastructure: compose stack with Postgres, Prometheus, Alertmanager and optional Grafana
ac2439a Add project skeleton, README, MIT license, env template and secret generators
4a0139f Preflight: repository setup, progress tracker and decision log
```
