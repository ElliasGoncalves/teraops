# Roadmap

Planned work, roughly in order of value. Each item notes what already exists to build on.

## 1. Wake-on-LAN

Power devices back on after a TeraOps shutdown.

- Add MAC addresses to the agent's inventory report (gopsutil already lists interfaces), and pick a
  "wake from" agent on the same LAN segment, usually the always-on server.
- New command `wake_device` sent to that agent, which sends the magic packet. Same signing, allowlist
  (`wake: true` in its `agent.yaml`) and step-up as other actions.
- BIOS/UEFI and NIC settings must allow WoL; the device page should show whether a wake was ever confirmed
  (the device coming back online).
- Then soften the shutdown warning for devices with a confirmed wake path.

## 2. Smart plugs: power-on and real metering

The `PowerSource` interface and the `smart_plug` source exist; today it returns a configured test value.

- Drivers for plugs with a local HTTP API (Shelly Gen2 `Switch.GetStatus`/`Switch.Set`, Tasmota `Status 8`/
  `Power`), polled every 15 s from the API or from an agent on the LAN. No cloud accounts.
- Use the plug reading for energy instead of the estimate, and show estimate vs measured to tune baselines.
- Power-on (and hard power-off as a last resort) through the plug, with step-up and a strong warning.
- Per-plug credentials stored encrypted like the TOTP secret.

## 3. Windows remote actions

The Windows agent already runs shutdown/reboot (`shutdown.exe`) and restarts services when enabled, and reports
Windows Update in read-only mode.

- Install Windows security updates through the WUA API (`IUpdateInstaller`), limited to the Security and
  Definition categories, with a reboot-required report.
- A small service-control protocol for Windows services and scheduled tasks (start, stop, status) beyond restart.
- A signed MSI or a winget manifest to install the agent as a service.

## 4. Native Android option

The PWA covers phones today (install from the browser, Web Push). A native app would add:

- Reliable push through Firebase Cloud Messaging when the PWA is killed by battery optimisation.
- Home-screen widgets (fleet power, active alerts) and a quick tile for "Reduce all GPUs".
- Biometric unlock in place of typing the password for step-up (still with TOTP for the account).

Start with a Trusted Web Activity wrapping the PWA, then go native only for widgets.

## 5. Cloudflare traffic and geo panel

For sites served through Cloudflare from these machines:

- Read-only Cloudflare GraphQL Analytics API token (zone analytics: requests, bandwidth, threats, top countries).
- A Traffic page with per-zone requests and a country map, plus alerts on traffic spikes or error-rate jumps,
  reusing the Prometheus → Alertmanager → push path.
- Optionally show Cloudflare Tunnel connector health for the TeraOps tunnel itself.

## 6. Teralink / MCP integration (separate project)

Expose TeraOps to an assistant through the Model Context Protocol, as a separate service with its own
credentials, not inside the API:

- Read-only tools first: fleet status, device metrics, alerts, energy.
- Actions only through the existing step-up flow, so a human confirms every sensitive action on the phone.
- Audit entries marked with the integration as the actor.

## Smaller items

- Per-device update policies and maintenance windows for Linux security updates.
- Alert silences from the app (Alertmanager silences API).
- Second admin account and a read-only role.
- WebAuthn (passkeys) as a second factor.
- HTTPS for agent traffic on the LAN with a pinned self-signed certificate.
- Energy tariffs by time of day.
