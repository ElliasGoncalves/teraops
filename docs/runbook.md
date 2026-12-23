# Runbook

What each alert means, how to check it, and what to do. Thresholds marked *(setting)* can be changed in
Settings → Alert thresholds.

General first steps for any alert: open the device in TeraOps (the notification links to it), look at the
charts around the alert's start time, and check the device's recent commands and the audit log.

## Alerts

### DeviceOffline (critical)

The agent has not been connected for 2 minutes. Mining rigs use RigOffline instead.

- Is the machine on? Check its power LED, or a smart plug reading once one is set up.
- Is the network up? Ping it from the server.
- Is the agent running? Linux: `systemctl status teraops-agent` and `journalctl -u teraops-agent -n 50`.
  Windows: `Get-Service TeraOpsAgent` and the service log described in `agent/deploy/windows-service.md`.
- Agent log says `4401`: the device token was rejected (device removed in TeraOps, or `.env` `SECRET_KEY` changed).
  Pair it again from Add device.
- Agent log says `4409`: another process is connected with the same identity (a copied `state.json`). Stop one.
- If it was shut down from TeraOps: it cannot be powered on remotely yet. Press the power button.

### GpuTemperatureHigh (warning) and GpuTemperatureCritical (critical)

A GPU is above the warning threshold for 2 minutes *(setting, default 80 °C)*, or above the critical threshold
at all *(setting, default 85 °C)*. The critical alert suppresses the warning for the same device.

- Check the fan percentage on the GPU table. A fan at 0 % with load means a failed fan or a stuck fan curve.
- Reduce heat now: lower the power limit of that GPU (GPU table → Set limit), or use **Reduce all GPUs** on the
  device (or for the whole fleet from Overview). Both need password + 2FA and run in dry-run until the agent's
  `dry_run` is turned off.
- Then check airflow, dust, room temperature. Sustained temperatures above 85 °C shorten GPU life.

### CpuTemperatureHigh (warning)

CPU package above 90 °C *(setting)* for 5 minutes. Linux only: Windows does not expose a reliable CPU temperature
without a kernel driver, so Windows devices never fire it.

- Check CPU usage on the charts: a runaway process?
- Check the cooler and fans.

### DiskAlmostFull (warning)

A filesystem is above 85 % *(setting)* for 5 minutes. The `mount` label says which.

- Linux: `sudo du -xh --max-depth=1 <mount> | sort -h | tail`; Docker: `docker system df`, then
  `docker image prune` or `docker builder prune` after checking what they remove.
- Windows: Settings → System → Storage, or `cleanmgr`.
- On the backup server, check the retention of the backup tool before deleting anything.

### MemoryHigh (warning)

RAM above 90 % *(setting)* for 15 minutes.

- Find the process: `top -o %MEM` (Linux), Task Manager (Windows).
- On the GPU server, large models loaded in system RAM are the usual cause. Restart that service from the device
  page if it is in the agent's service list.

### ServiceDown (warning)

A service or container listed in the agent's `services` has been down for 2 minutes.

- Restart it from the device page (Actions → Restart service; password + 2FA).
- If it keeps stopping, check its logs: `docker logs <container> --tail 100` or `journalctl -u <unit> -n 100`.

### SecurityUpdatesPending (info)

Security updates have been waiting for more than 7 days. TeraOps never installs updates on its own.

- Linux: review the list on the device page, then **Apply security updates** (security pocket only; never held
  packages, kernels or the NVIDIA driver). From agent 0.2.2 it refuses until the kernel metapackages and the
  NVIDIA driver packages are on hold (`apt-mark hold`); rows marked "protected (not held)" need a hold. Needs password + 2FA and `apply_security_updates: true` in that agent's
  config. A reboot may be required afterwards (shown on the device page).
- Windows: install through Windows Update on the machine. Remote Windows updates are on the roadmap.

### RigOffline (critical)

HiveOS reports the rig offline, or TeraOps has not heard from HiveOS about it for 3 minutes.

- Check the rig in the HiveOS dashboard. If HiveOS itself shows it online, check Settings → HiveOS for a polling
  error (token expired, API unreachable).

### RigHashrateDrop (warning)

Hashrate more than 20 % below the rig's 1-hour average for 10 minutes.

- Check per-GPU hashrate on the device page: one GPU at 0 usually means a crashed card or riser.
- Check the miner log in HiveOS. Restart the miner or the rig from HiveOS (TeraOps is read-only for rigs).

### DiskTemperatureHigh (warning) and DiskTemperatureCritical (critical)

A physical disk is above its type's threshold for 5 minutes *(settings; defaults HDD 50/55 °C, SATA SSD 65/70 °C,
NVMe 70/75 °C)*. The alert names the disk by model and mounts. Critical suppresses the warning for the same disk.

- Check the disk's busy % and the top disk users on the device page: a long copy, a scrub or a database rebuild?
- Check airflow over the drive cage and the fans. NVMe drives without a heatsink throttle under sustained writes.
- HDDs above 55 °C for long periods fail sooner; move the load or improve cooling.

### DiskReallocatedSectorsIncreased, DiskPendingSectors, DiskOfflineUncorrectableIncreased (critical)

SMART attribute 5 (reallocated) or 198 (offline uncorrectable) went up in the last 24 hours, or attribute 197
(pending) is above 0. The disk is finding sectors it cannot read reliably.

- **Back up now.** Check that the last backup of the data on that disk (mounts are in the alert) is complete.
- Run a long self-test when convenient: `sudo smartctl -t long /dev/sdX`, then `sudo smartctl -a /dev/sdX`
  (TeraOps never starts tests: it only reads).
- One increase can be a one-off; a count that keeps growing means the disk is failing. Plan the replacement.
- Pending sectors can go back to 0 once rewritten; reallocated ones never do.

### DiskCrcErrorsIncreasing (warning)

SMART attribute 199 (UDMA CRC errors) rose in the last hour. These are transfer errors between the disk and the
controller, not damage on the disk itself.

- Reseat or replace the SATA cable, try another port, check the power connector and splitters.
- The count never goes down; what matters is that it stops rising after the fix (the alert resolves after an
  hour without increases).

### DiskSmartFailed (critical)

The disk's own SMART overall assessment is FAILED, or an NVMe drive reports a non-zero `critical_warning`
(spare below threshold, temperature, reliability degraded, read-only mode or volatile backup failed).

- Back up immediately and replace the disk. Do not run long tests on a failing disk before the backup is done.

### DiskSmartStale (info)

The device is online but its SMART data has not been refreshed for over an hour (a standby check counts as a
refresh, so sleeping disks do not trigger it).

- Look at the disk card: it shows the reason ("install smartmontools", "needs root or CAP_SYS_RAWIO", "not
  available via USB bridge").
- Check the agent log: `journalctl -u teraops-agent -n 50`.

## Situations

### Alerts are not arriving on the phone

1. Settings → Notifications → Send test. If it says 0 sent, the phone's subscription is gone: tap Enable again.
2. Push needs HTTPS (see [deploy.md](deploy.md)). On iOS the app must be opened from the home screen icon.
3. Check that alerts exist in the Alerts tab. If not, check Prometheus and Alertmanager:
   `docker compose ps` (all healthy) and `docker compose logs alertmanager --tail 50`.

### Apply security updates failed or was refused

The action dialog and the Audit log show the failed step and its last output lines.

- **"apt cannot run from this agent: it lacks CAP_SETUID"**, or a failed run with
  `E: seteuid 42 failed - seteuid (1: Operation not permitted)`: the systemd unit sets `User=root` together with
  `NoNewPrivileges=true` (units shipped before agent 0.2.2). Replace the unit and restart the agent as in
  [agent.md → Permissions](agent.md#permissions), then run the dry-run again.
- **"dpkg cannot set setuid bits"**, or `error setting permissions of './usr/bin/newgrp'`: the unit sets
  `RestrictSUIDSGID=true`. Same fix. If dpkg stopped half-way, run `sudo dpkg --configure -a` once the unit is
  fixed, then `sudo apt-get -f install` if it asks for it.
- **"kernel/NVIDIA packages are not held — hold them first"**: run the `sudo apt-mark hold ...` line from the
  message (it lists the packages), check with `apt-mark showhold`, and try again. Upgrade the kernel and the NVIDIA
  driver by hand at a planned time: `sudo apt-mark unhold ...`, upgrade, reboot, check `nvidia-smi`, hold again.
- **"cannot list installed packages"**: `dpkg-query` failed; run `dpkg-query -W | head` on the host to see why.
- Any other failure: the last lines of apt's output are in the message. `sudo apt-get update` on the host shows
  the same error; fix it there (a broken repository, a full disk, a lock held by unattended-upgrades) and retry.

### A command stays "sent"

The agent received it but has not answered. After 30 minutes it is marked `no_result`. Look at the agent log on
the device. A shutdown or reboot that succeeded may never report back.

### Lost phone (2FA)

Log in with a recovery code instead of the TOTP code, then Settings → Security → regenerate recovery codes, and
set up the authenticator again by resetting the account if needed. If both the phone and every recovery code are
lost, on the server:

```sh
docker compose exec api python -m teraops.cli reset-admin --yes
```

This deletes the account (devices, history and audit log are kept). Then run `/setup` again from the server
(see deploy.md step 3).

### Setup was interrupted before the 2FA code was confirmed

The connection dropped, or the 30-minute enrolment window passed, after the account was created but before the
first authenticator code was accepted. The account exists but cannot sign in. Open `/setup` again from the
server (same local-only rules as the first time, deploy.md step 3): it says the enrolment is pending and offers
**Restart enrolment**, which issues a new QR code (delete the old TeraOps entry in the authenticator app). The
database does not need to be wiped; `reset-admin` also works but is not needed. Once a code is confirmed, the
restart is closed for good.

### Remove all simulated devices

```sh
docker compose --profile simulator stop simulator
docker compose exec api python -m teraops.cli remove-simulated
```

Then set `SIMULATOR_ENABLED=false` in `.env` and `docker compose up -d api`, or mock rigs come back.

### Rotate secrets

- `ALERTMANAGER_WEBHOOK_TOKEN`, `SIMULATOR_TOKEN`, `GRAFANA_ADMIN_PASSWORD`: clear the value in `.env`, run
  gen-secrets, `docker compose up -d`.
- `SECRET_KEY`: signs out everyone, invalidates every device token (re-pair all agents) and makes the stored TOTP
  secret unreadable (run `reset-admin` and setup again). Only after a suspected leak.
- `COMMAND_SIGNING_KEY`: agents pin the old public key; every agent must pair again.
- `VAPID_PRIVATE_KEY`: every phone must enable notifications again.
- `POSTGRES_PASSWORD`: the database volume keeps the old password; change it inside Postgres first
  (`ALTER USER teraops PASSWORD '...'`) and then in `.env`.

### Stack health

```sh
docker compose ps                         # all services healthy
curl -s http://127.0.0.1:7951/health      # {"data":{"status":"ok",...}}
docker compose logs --since 30m api
```
