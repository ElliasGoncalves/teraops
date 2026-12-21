# TeraOps

TeraOps is a self-hosted control panel for a small fleet of machines: GPU servers, backup boxes,
mining rigs, Windows desktops and notebooks. It is usable from a desktop browser and can be installed
on a phone as an app (PWA) with push notifications.

Everything runs on your own machines. There is no third-party SaaS and no external account: the web
app, the API, the agents and the databases are all yours.

Source: <https://github.com/ElliasGoncalves/teraops>

## What it does

- **Live and historical metrics** per device: CPU, RAM, disk, network, temperatures and per-GPU data
  (temperature, power draw, power limit, utilisation, VRAM, fan). History (up to 30 days) shows when a
  machine needs more RAM, a bigger SSD or a better GPU.
- **Physical disks** (Linux, read-only): one card per disk with model, type, size, mounts, temperature, SMART
  health and counters, power-on hours and live MB/s, IOPS and busy %; per-disk history; a live "Top disk
  users" table by Docker container or process; alerts for heat, growing bad sectors, cable CRC errors and
  SMART failure. Never wakes a sleeping disk.
- **Pending OS updates** per device (Linux apt, Windows Update): count, type (security, driver,
  feature, other) and a short description. Notify only; never auto-install.
- **Energy**: estimated watts, kWh and cost per device and in total (today, month, month projection).
- **Mining rigs**: read-only stats from the HiveOS API (temperature, hashrate, power, status).
- **Remote actions** from a fixed allowlist only: graceful shutdown, reboot, restart a named
  service/container, set a GPU power limit (or reduce all GPUs at once), apply Linux security updates.
  Never arbitrary command execution.
- **Alerts** in the app and as Web Push notifications on the phone.
- **Audit log** of every login, action, result and setting change.

## Architecture

```mermaid
flowchart LR
    subgraph Devices["Devices (outbound connections only)"]
        A1["teraops-agent<br/>Linux GPU server"]
        A2["teraops-agent<br/>Windows PC"]
    end
    subgraph Stack["Central stack (docker compose, project teraops)"]
        WEB["web<br/>PWA + nginx<br/>127.0.0.1:7950"]
        API["api<br/>FastAPI<br/>127.0.0.1:7951"]
        PG[("postgres")]
        PROM[("prometheus<br/>30 d history")]
        AM["alertmanager"]
        GF["grafana<br/>(optional profile)"]
    end
    HIVE["HiveOS API<br/>(read-only)"]
    PHONE["Phone / desktop browser"]

    A1 -- "WebSocket + device token<br/>metrics, reports, results" --> API
    A2 -- "WebSocket + device token" --> API
    API -- "signed commands (Ed25519)" --> A1
    PHONE -- "HTTPS, session cookie" --> WEB
    WEB -- "/v1 proxy" --> API
    API --> PG
    API -- "remote_write" --> PROM
    API -- "PromQL (fixed templates)" --> PROM
    PROM -- "alert rules" --> AM
    AM -- "webhook" --> API
    API -- "Web Push (VAPID)" --> PHONE
    API -- "poll every 60 s" --> HIVE
    GF -.-> PROM
```

| Folder | Content |
|---|---|
| `agent/` | Go agent, one static binary for linux/amd64 and windows/amd64 |
| `api/` | Python 3.12 FastAPI service, SQLAlchemy 2 async, Alembic, Postgres 16 |
| `web/` | React + Vite + TypeScript PWA |
| `simulator/` | Development-only simulated devices |
| `prometheus/`, `alertmanager/`, `grafana/` | Monitoring configuration |
| `scripts/` | Secret generation, smoke test, helpers |
| `docs/` | API, agent, security, deployment, runbook, roadmap, decisions |

## Security model

- **Outbound only.** Agents open a WebSocket to the API. Devices expose no inbound port.
- **Pairing.** An admin creates a short-lived, single-use pairing code. The agent exchanges it for a
  per-device token (stored hashed on the server) and pins the server's Ed25519 public key.
- **Signed commands.** Each command is signed by the API and carries a nonce and an expiry. The agent
  verifies the signature, rejects expired and replayed commands, and only runs actions that its own
  local `agent.yaml` allowlist permits. The server cannot widen what a device allows.
- **Dry-run by default.** The example agent configuration has `dry_run: true`: actions are logged as
  "would run" and nothing is executed until you turn it off on that device.
- **Strong login.** Password (argon2id) plus mandatory TOTP, recovery codes shown once, httpOnly +
  Secure + SameSite=Strict session cookies, CSRF token, rate-limited login.
- **Step-up authentication.** Every sensitive action (shutdown, reboot, service restart, power limit,
  updates, removing a device) needs the password and a fresh TOTP code again, valid for one action.
- **Audit log** of every login, request, refusal and result, with secrets redacted.
- **First-run setup** is reachable only from the machine running the stack.
- **Local by default.** Published ports bind to `127.0.0.1`. Prometheus, Alertmanager, Postgres and
  Grafana stay on the internal Docker network. For remote access put the stack behind Tailscale or a
  Cloudflare Tunnel with HTTPS (see `docs/deploy.md`).
- **Secrets** live only in `.env`, which is ignored by git.

More in [docs/security.md](docs/security.md).

## Quick start

Requirements: Docker with Compose v2 and git.

```sh
git clone https://github.com/ElliasGoncalves/teraops.git
cd teraops
```

```powershell
# Windows (PowerShell)
.\scripts\gen-secrets.ps1
docker compose up -d --build
```

```bash
# Linux / macOS
sh scripts/gen-secrets.sh
docker compose up -d --build
```

Then open <http://localhost:7950/setup> on the same machine to create the admin account and enrol
TOTP (any authenticator app). Store the recovery codes somewhere safe; they are shown once.

If the page answers **400 Request Header Or Cookie Too Large**, the browser is sending too many cookies that
other local projects set for `localhost` (cookies ignore the port). The web container accepts up to 32 KB per
header and forwards only the TeraOps cookies to the API; if it still happens, open `http://127.0.0.1:7950`
instead (setup works there too) or clear the cookies for `localhost`.

Add a device from **Add device**: TeraOps shows a pairing code and the install command for the
device's OS. See [docs/agent.md](docs/agent.md).

Optional extras:

```bash
docker compose --profile grafana up -d     # Grafana on http://127.0.0.1:7952
```

To try the UI without real machines, set `SIMULATOR_ENABLED=true` in `.env` and run
`docker compose --profile simulator up -d --build`. It adds a GPU server (i5-10400, 32 GB, GTX 1660 SUPER and RTX 3070 cards with service labels),
a backup server, a trading PC, two notebooks and two mock HiveOS rigs, all flagged **Simulated**, and answers
every command in dry-run. Remove them with Settings → Simulator, or
`docker compose exec api python -m teraops.cli remove-simulated`. See [simulator/README.md](simulator/README.md).

## Development and tests

Nothing needs to be installed globally besides Docker; Go builds run in the `golang` image.

| Part | Command | |
|---|---|---|
| API | `cd api && python -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt && .venv/bin/python -m pytest` | Python 3.12 |
| Web | `cd web && npm ci && npm test && npm run build` | Node 24 |
| Agent | `scripts/go.ps1 test ./...` or `sh scripts/go.sh test ./...` | in Docker |
| Agent binaries | `scripts/build-agent.ps1` or `sh scripts/build-agent.sh` → `dist/` with `SHA256SUMS` | in Docker |
| Simulator | `api/.venv/bin/python -m pytest simulator/tests` | uses the API venv |
| End to end | `scripts/smoke-test.ps1` (Windows) | throw-away stack on ports 17950/17951 |

The smoke test starts a separate stack with the simulator, logs in with password + TOTP, checks history,
alerts, a dry-run power-limit change with step-up and its audit trail, then runs the real Windows agent on the
machine in dry-run (as a normal user process, no actions enabled), and removes everything at the end.

## Documentation

- [docs/api.md](docs/api.md): API conventions and endpoints
- [docs/agent.md](docs/agent.md): agent configuration, install and actions
- [docs/security.md](docs/security.md): threat model and controls
- [docs/deploy.md](docs/deploy.md): moving the stack to a server, HTTPS, remote access
- [docs/runbook.md](docs/runbook.md): what each alert means and what to do
- [docs/roadmap.md](docs/roadmap.md): planned work
- [docs/decisions.md](docs/decisions.md): design decisions
- [REPORT.md](REPORT.md): build report, test results and remaining manual steps

## License

MIT. See [LICENSE](LICENSE).
