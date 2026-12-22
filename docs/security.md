# Security

TeraOps can shut down machines, change GPU power limits and install updates. This page describes what it
protects, how, and what is left to the operator.

## What is protected

| Asset | Why it matters |
|---|---|
| The admin account | Full control of every device that allows actions |
| `COMMAND_SIGNING_KEY` | Anyone holding it can sign commands the agents accept |
| Device tokens | Let a process impersonate a device (fake metrics, read its commands) |
| `SECRET_KEY` | Protects session, step-up, pairing and device token hashes and the encrypted TOTP secrets |
| The machines themselves | A wrong command can power off a server that cannot be powered on remotely |

## Threats considered

- Password guessing and credential stuffing against the login.
- Cross-site request forgery from another site open in the same browser.
- Someone on the LAN reaching the API port, including before the first-run setup is done.
- A stolen or replayed command, or a compromised API trying to make an agent run arbitrary programs.
- A misbehaving or fake agent flooding the API.
- Secrets leaking into git, logs or the terminal.

Out of scope: an attacker with root on the TeraOps server or on a managed machine.

## Controls

### Accounts and sessions

- One admin account, created at `/setup`. The password (12+ characters) is hashed with argon2id.
- TOTP is mandatory. Its secret is stored encrypted (AES-GCM, key derived from `SECRET_KEY`). A code is
  accepted once (the last used time step is stored), so a code seen over a shoulder cannot be replayed.
- 10 single-use recovery codes, stored as keyed hashes. They can be regenerated (step-up required).
- Session cookie: random 256-bit token, stored as a keyed hash, `HttpOnly`, `Secure`, `SameSite=Strict`.
  Sessions expire after 72 hours idle or 14 days. Sessions are listed and can be revoked in Settings.
- Login rate limits: 10 attempts per 5 minutes per address, 5 per 15 minutes per username, with `Retry-After`.
  Unknown usernames cost the same argon2 time as known ones.

### Sensitive actions (step-up)

Shutdown, reboot, restart service, power limits, security updates, removing devices and regenerating recovery
codes need the password and a fresh TOTP code. The step-up token is valid for 5 minutes, once, for one action on
one target. Every request, refusal and result goes to the audit log (`/audit`), with the actor, address and
parameters; passwords, codes and tokens are redacted.

### Browser

- CSRF: double-submit token (`teraops_csrf` cookie, HMAC of the session, echoed in `X-CSRF-Token`) plus an
  `Origin` check on every state-changing request.
- Content Security Policy `default-src 'self'` with no inline scripts or styles, `frame-ancestors 'none'`,
  `X-Content-Type-Options`, `Referrer-Policy: no-referrer`, `Permissions-Policy`. API responses are `no-store`.
- The service worker never caches `/v1/` responses.
- API documentation (`/v1/docs`, OpenAPI) is disabled in production.

### First-run setup

`/setup` works only when the request comes from the machine running the stack: the `Host` is `localhost`,
the client address is loopback or the Docker gateway, and there is no `CF-Connecting-IP` or Tailscale header.
The account is stored as soon as the username and password are accepted, but it cannot sign in until its
first TOTP code is confirmed (30 minutes to do so). Until then `/setup`, under the same local-only rules, can
restart the enrolment with a new secret (audited); there is nothing to protect yet because the account was never
usable (D-62). After the first account confirms its code, setup is closed for good.

### Client addresses

The web proxy (nginx) has a fixed address on a private Docker network and replaces `X-Forwarded-For` with the
address it sees. The API honours `X-Forwarded-For` only from that address, so a client on the LAN cannot claim
to be `127.0.0.1`. A Cloudflare Tunnel container at its own fixed address is the only source allowed to set the
client address through `CF-Connecting-IP` (see [deploy.md](deploy.md)).

### Agents and commands

- Pairing codes: 8 characters, single use, valid 15 minutes, stored hashed, rate limited per address.
- Pairing gives each device its own 256-bit token (stored hashed) and the server's Ed25519 public key, which the
  agent pins.
- Every command is signed with Ed25519 and carries the device id, a random nonce, the issue time and an expiry
  (2 minutes). The agent checks the signature, the device id, the time window (30 s clock skew) and that the nonce
  was never seen (nonces are persisted), so a captured command cannot be replayed or sent to another device.
- The agent runs only actions enabled in its local `agent.yaml`, with parameters checked again on the device:
  service names must be in its list, power limits within the card's min/max, security updates only for packages
  from a security pocket and never held packages, kernels or NVIDIA drivers. Commands are fixed programs with
  argument lists, never a shell. A compromised API can therefore only request what each machine already allows.
- `dry_run: true` (the default in the example config) or `--dry-run` turns every action into a "would run"
  log entry.
- Agent messages are size-limited (512 KiB) and schema-validated; invalid messages are answered, not fatal.

### Alerts and push

- Alertmanager authenticates to the API webhook with a bearer token read from a tmpfs file, not the command line.
- Web Push uses VAPID; subscriptions must use HTTPS endpoints. Only known labels of an alert are stored.

### Secrets

- Secrets live only in `.env` (gitignored). `scripts/gen-secrets` creates them, fills only empty values and never
  prints them. `.env.example` has empty placeholders.
- No real addresses, hostnames, account ids or tokens are in tracked files (placeholders such as
  `<SERVER_HOST>` are used).
- The smoke test generates its own throw-away secrets under `.runtime/` and deletes them at the end.

### Network exposure

- Published ports bind to `127.0.0.1` only: web 7950, API 7951, Grafana 7952 (optional profile). Postgres,
  Prometheus and Alertmanager are not published.
- Containers run as non-root where the image allows it (API, simulator); images are pinned by version.

## Review (Block 11)

What was checked and what was found:

| Check | Result |
|---|---|
| Secrets scan of all tracked files and the full git history (keys, tokens, `.env` values, emails, IPs, this machine's hostname, user name and GPU UUID) | Clean. Only RFC 5737 documentation addresses in tests and the allowed noreply email |
| `npm audit` (web) | 0 vulnerabilities |
| `pip-audit` (API and simulator requirements) | No known vulnerabilities |
| `govulncheck` (agent) | 19 Go standard library issues with Go 1.26.4. **Fixed** by moving to Go 1.26.12; now clean |
| Trusted proxy ranges | **Fixed.** The API trusted `X-Forwarded-For` from all private ranges, so a LAN host could pose as `127.0.0.1` and reach `/setup` before it was completed, or dodge per-address rate limits. Now only the web proxy's fixed address is trusted |
| Command dispatch | **Fixed.** A fast agent could answer before the command row was committed and the result was lost (found by the smoke test) |
| Agent checksum script | **Fixed.** `SHA256SUMS` was hashing itself on Windows |

## Residual risks and operator duties

- **Agent traffic on the LAN is plain HTTP/WebSocket.** Device tokens travel in clear on the local network.
  Commands are still signed, so a sniffer cannot make an agent act, but it could impersonate a device's metrics.
  For agents outside the LAN, use Tailscale or put the API behind HTTPS (see [deploy.md](deploy.md)).
- Rate limits are in memory and reset when the API restarts.
- One admin account; no roles.
- Shutdown cannot be undone remotely until Wake-on-LAN or a smart plug is set up ([roadmap.md](roadmap.md)).
- Back up `.env`: losing `COMMAND_SIGNING_KEY` means re-pairing every agent; losing `SECRET_KEY` invalidates
  sessions, device tokens and the TOTP secret.
- Keep `TEST_HELPERS_ENABLED` and `SIMULATOR_ENABLED` false in production. The API logs a warning when either
  is on.

## Reporting a problem

Open a private security advisory on the repository, or contact the maintainer. Please do not open a public issue
for a vulnerability.
