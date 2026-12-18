# TeraOps agent

`teraops-agent` is a single static binary (Go, no CGO) for linux/amd64 and windows/amd64. It reports
metrics, inventory and pending updates to the TeraOps API and runs a small, fixed set of actions that the
device itself allows.

- **Outbound only**: the agent opens a WebSocket to the API. It listens on no port.
- **Local allowlist**: `agent.yaml` decides which actions this device accepts. The server cannot add any.
- **Signed commands**: every command is verified against the Ed25519 key pinned at pairing, must be for this
  device, must not be expired and must carry an unused nonce (nonces are persisted across restarts).
- **Dry-run**: with `dry_run: true` (default) or `--dry-run`, actions are logged and reported as
  "would run" and nothing is executed. `--dry-run` wins over the config.

## Build

```powershell
.\scripts\build-agent.ps1        # Windows host, builds inside the golang image
./scripts/build-agent.sh         # Linux/macOS host
```

Output in `dist/`: `teraops-agent-linux-amd64`, `teraops-agent-windows-amd64.exe`, the example config,
the systemd unit and `SHA256SUMS`. Tests: `.\scripts\go.ps1 test ./...`.

## Pair and run

1. In TeraOps open **Add device**, enter a name and type, and copy the pairing code (valid 15 minutes,
   single use).
2. On the device:

   ```bash
   # Linux
   sudo install -m 0755 teraops-agent-linux-amd64 /usr/local/bin/teraops-agent
   sudo teraops-agent pair --server http://<SERVER_HOST>:7951 --code ABCD-EFGH --config /etc/teraops/agent.yaml
   sudo cp agent.example.yaml /etc/teraops/agent.yaml   # optional: start from the documented example
   sudo teraops-agent check-config --config /etc/teraops/agent.yaml
   sudo install -m 0644 teraops-agent.service /etc/systemd/system/teraops-agent.service
   sudo systemctl daemon-reload && sudo systemctl enable --now teraops-agent
   ```

   ```powershell
   # Windows (see agent/deploy/windows-service.md for running it at startup)
   .\teraops-agent-windows-amd64.exe pair --server http://<SERVER_HOST>:7951 --code ABCD-EFGH --config C:\ProgramData\TeraOps\agent.yaml
   .\teraops-agent-windows-amd64.exe run --config C:\ProgramData\TeraOps\agent.yaml
   ```

`pair` creates `agent.yaml` (dry-run on, every action off) when it does not exist, and writes
`state.json` next to it with the device id, the device token and the pinned server key (mode 0600). Keep
that file private: it is the device's credential. To re-pair, delete `state.json`, remove the device in
TeraOps and pair again.

Other commands: `teraops-agent collect` prints one metrics sample and the inventory as JSON (no network),
`teraops-agent check-config` validates the config, `teraops-agent version`.

## Configuration

See [`agent/deploy/agent.example.yaml`](../agent/deploy/agent.example.yaml). Main keys:

| Key | Default | Meaning |
|---|---|---|
| `server` | | API URL (`http://` on the LAN or Tailscale, `https://` elsewhere) |
| `dry_run` | `true` | Log actions as "would run" only |
| `metrics_interval` | `15s` | Metrics period (min 5 s) |
| `report_interval` | `6h` | Inventory and update report period (min 10 m); the server can ask for one any time |
| `actions` | all `false` | Allowlist: `shutdown`, `reboot`, `restart_service`, `set_power_limit`, `reduce_all_gpus`, `apply_security_updates` |
| `services` | `[]` | Restartable services: `name`, `kind` (`systemd`, `docker`, `windows`), `target` |
| `pre_stop` | `[]` | Commands run before shutdown/reboot, each with a `timeout` (default 2 m, max 30 m) |
| `updates.never_upgrade` | kernel and NVIDIA patterns | Packages TeraOps never upgrades, on top of apt holds |
| `nvidia_smi` | `nvidia-smi` | Path of nvidia-smi |

Service names and targets may only contain letters, digits and `. _ @ -`.

## What is collected

| Data | Linux | Windows |
|---|---|---|
| CPU usage, cores, memory, disks, network rates, uptime | gopsutil | gopsutil |
| CPU temperature | `coretemp`/`k10temp`/`zenpower` package sensor; board sensors (`acpitz`) and readings outside 1-125 °C are ignored | not reported (only admin-only, often fake ACPI zones exist) |
| CPU package power | RAPL powercap counters (root) | not reported |
| GPUs | `nvidia-smi --query-gpu` CSV, keyed by UUID | same |
| Services up/down | `systemctl is-active`, `docker inspect` | `sc.exe query` |
| Pending updates | `apt list --upgradable` (cached lists; security = `-security` suite), `apt-mark showhold`, `apt-cache show --no-all-versions` for each package's one-line description (local cache, no network) | Windows Update Agent search (COM, read-only, no admin needed) |

Network rates sum physical interfaces only (loopback, Docker, VPN and virtual adapters are excluded).
Without NVIDIA drivers the GPU list is simply empty.

## Actions

| Action | What runs (Linux) | What runs (Windows) |
|---|---|---|
| `shutdown` | `pre_stop` steps, result sent, then `systemctl poweroff` | `pre_stop`, then `shutdown.exe /s /t 30` |
| `reboot` | `pre_stop`, then `systemctl reboot` | `pre_stop`, then `shutdown.exe /r /t 30` |
| `restart_service` | `systemctl restart <target>` or `docker restart <target>` | `Restart-Service -Name '<target>' -Force` |
| `set_power_limit` | fresh `nvidia-smi` query, check min/max of that card, `nvidia-smi -i <uuid> -pl <watts>` | same (needs admin) |
| `reduce_all_gpus` | every GPU to `percent` of its default limit, clamped to min/max | same |
| `apply_security_updates` | `apt-get update`, then `apt-get install --only-upgrade` of security packages that are not held and not protected | not supported |

Power limits set from TeraOps (`set_power_limit`, `reduce_all_gpus`) last until the next reboot. The agent
runs `nvidia-smi -pl` only and never edits system files to persist a limit (decision D-40). Boot-time defaults
belong to the host's own configuration; on the GPU server a systemd unit applies them, for example:

```ini
# /etc/systemd/system/gpu-power-limits.service (on the host, not managed by TeraOps)
[Unit]
Description=Default GPU power limits
After=nvidia-persistenced.service

[Service]
Type=oneshot
ExecStart=/usr/bin/nvidia-smi -i <GPU_UUID> -pl <WATTS>

[Install]
WantedBy=multi-user.target
```

One action runs at a time. A pre-stop step that fails or times out is reported but does not block
the shutdown, because waiting forever would be worse. Shutdown and reboot report their result before the
machine goes down.

## Permissions

On Linux run the agent as root (systemd unit provided): RAPL counters, power limits, apt and shutdown need
it. On Windows a normal user can report metrics and pending updates; actions need an elevated service.
