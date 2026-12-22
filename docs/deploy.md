# Deploying TeraOps on a server

TeraOps was built and tested on a Windows desktop with Docker Desktop. For daily use it belongs on a Linux
machine that is always on. This page moves it there and makes it reachable from a phone over HTTPS, which Web
Push requires.

Placeholders: `<SERVER_HOST>` is the server's LAN address or name, `<SERVER_TAILNET_NAME>` its Tailscale name,
`ops.example.com` your hostname on Cloudflare.

## 1. Install on the server

Requirements: Docker Engine with the Compose plugin, git, about 2 GB RAM, and disk for 30 days of metrics
(a few GB for a dozen devices).

```sh
git clone https://github.com/ElliasGoncalves/teraops.git /opt/teraops
cd /opt/teraops
sh scripts/gen-secrets.sh          # writes .env, prints only the names of generated keys
```

The shell scripts are plain POSIX sh: `sh scripts/...` (dash on Debian and Ubuntu) and `bash scripts/...` both
work. Build the agent binaries on the server the same way, with or without sudo:

```sh
sudo sh scripts/build-agent.sh     # dist/teraops-agent-linux-amd64, -windows-amd64.exe and SHA256SUMS
```

The build passes `-buildvcs=false`: the version comes from the script (`sh scripts/build-agent.sh 0.2.0`), not
from git. That also avoids git's "detected dubious ownership" error in the golang container when the checkout
belongs to your user and the build runs as root under sudo.

Edit `.env`:

| Key | Value |
|---|---|
| `PUBLIC_BASE_URL` | The HTTPS address you will open on the phone, for example `https://<SERVER_TAILNET_NAME>` or `https://teraops.example.com` |
| `AGENT_API_URL` | Address agents use, for example `http://<SERVER_HOST>:7951` (shown in Add device install commands) |
| `COOKIE_SECURE` | `true` |
| `SIMULATOR_ENABLED`, `TEST_HELPERS_ENABLED` | `false` |
| `HIVEOS_API_TOKEN`, `HIVEOS_FARM_ID` | Optional; a read-only HiveOS API token |

Start it:

```sh
docker compose up -d --build
docker compose ps                  # every service healthy
```

Start fresh on the server instead of copying the desktop's data: the desktop stack only ever held test and
simulated data. (To copy anyway: `docker compose exec postgres pg_dump -U teraops teraops > teraops.sql` on the
desktop, then restore with `psql` on the server before pairing agents. Keep the same `.env` secrets, or every
agent must pair again.)

## 2. Let agents reach the API

Published ports bind to `127.0.0.1`. Agents on other machines need the API port (7951) on the LAN or on
Tailscale. Add a local override file next to `docker-compose.yml` (not committed; it holds your address):

```yaml
# docker-compose.override.yml
services:
  api:
    ports:
      - "<SERVER_HOST>:7951:8000"
```

`docker compose up -d` picks it up automatically. Only the agent endpoints need this port; the web app stays on
loopback and is reached through Tailscale or Cloudflare (below). Firewall 7951 to the LAN.

Agent traffic on this port is plain HTTP. Commands are signed, but device tokens are not encrypted in transit:
keep this port on the LAN or on Tailscale (WireGuard-encrypted), never on the internet.

## 3. First-run setup

Setup only works from the server itself. From your desktop:

```sh
ssh -L 7950:127.0.0.1:7950 <user>@<SERVER_HOST>
```

then open `http://localhost:7950/setup`, create the admin, scan the QR code with an authenticator app and store
the recovery codes offline. The QR code is valid for 30 minutes; if the tunnel drops or the time runs out, open
`/setup` again and choose **Restart enrolment** (the account cannot sign in until a code is confirmed). Do this right after the first start, before adding the override from step 2: once an
admin exists, setup is closed for good.

If the page answers **400 Request Header Or Cookie Too Large**, the browser is sending too many cookies that
other local projects set for `localhost` (cookies ignore the port). The web container accepts up to 32 KB per
header and forwards only the TeraOps cookies to the API; if it still happens, open `http://127.0.0.1:7950`
instead (setup works there too) or clear the cookies for `localhost`.

## 4. HTTPS and remote access

Pick one.

### Option A: Tailscale (recommended for a single user)

Nothing is exposed to the internet; the phone and the notebooks join your tailnet.

```sh
# On the server (Tailscale installed and logged in)
sudo tailscale serve --bg --https=443 http://127.0.0.1:7950
```

Open `https://<SERVER_TAILNET_NAME>` on the phone and set `PUBLIC_BASE_URL` to the same address. Tailscale issues
the certificate. Notebooks outside the LAN use `http://<SERVER_TAILNET_NAME>:7951` as their agent server (bind the
API port to the server's Tailscale address in the override file as in step 2).

### Option B: Cloudflare Tunnel with Cloudflare Access

Good when you cannot install Tailscale on the phone. Create a tunnel in the Cloudflare dashboard with a public
hostname `ops.example.com` pointing to `http://web:8080`, and protect it with a Cloudflare Access policy
(one-time PIN to your email, or your identity provider). Then run the connector on the TeraOps network at the
fixed address the web proxy trusts for `CF-Connecting-IP`:

```yaml
# docker-compose.override.yml
services:
  cloudflared:
    image: cloudflare/cloudflared:<pinned release tag>
    command: tunnel --no-autoupdate run
    environment:
      TUNNEL_TOKEN: ${CLOUDFLARE_TUNNEL_TOKEN}
    restart: unless-stopped
    networks:
      internal:
        ipv4_address: ${TERAOPS_NET_PREFIX:-172.29.79}.11
```

Put `CLOUDFLARE_TUNNEL_TOKEN=` in `.env` (never in a tracked file). Do not publish port 7951 through the tunnel:
agents stay on the LAN or Tailscale. Setup stays closed through the tunnel by design.

### Behind an authenticating proxy (Cloudflare Access or similar)

With Cloudflare Access (or another identity proxy) in front of the whole hostname, every request, including the
app's own files, needs the proxy's cookie. TeraOps is built for that: the web app, its manifest, icons and
service worker are all served from the same origin (`https://ops.example.com/`), and the page asks for the
manifest with `crossorigin="use-credentials"` so the browser sends the cookie. Without that attribute the
browser fetched the manifest anonymously, the proxy answered with its login redirect, and Android said "This
app cannot be installed". The service worker never caches a redirected or failed response, so an expired
proxy session cannot replace the offline app shell with the login page.

Settings in the proxy:

- **Session length.** Set the *application* session duration, not only the policy session: the application
  session is the cookie for this hostname, and when it expires the installed app is sent to the login page.
  Pick at least as long as TeraOps' own session, for example 1 month (Access: Applications → the app →
  Session duration). TeraOps still has its own login and 2FA behind the proxy; its session ends after 72 hours
  without use or 14 days at most (`SESSION_IDLE_HOURS`, `SESSION_ABSOLUTE_DAYS`).
- **WebSockets on** (Cloudflare: Network → WebSockets). The browser does not use them today, but agents may
  connect through the same hostname (`wss://ops.example.com/v1/agent/ws`); keep agents on the LAN or Tailscale
  where you can, since an agent cannot pass an interactive login (use an Access service token or a bypass
  rule limited to `/v1/agent/` if one must go through the proxy).
- **No rule that blocks or challenges `/v1`.** The app calls the API at `/v1/...` on the same hostname with
  `fetch`; a WAF rule, bot challenge or separate Access policy on that path breaks every screen.
- **Optional bypass for static files.** A bypass (or "Everyone") policy for `/manifest.webmanifest` and
  `/icons/*` is not needed any more, and only exposes those static files (no data, no API). It can help if a
  launcher fetches icons without cookies. If you created one during an earlier install attempt (for example an
  Access app named "TeraOps PWA files"), you can delete it after checking that installing works without it.

After changing the proxy, open the site once in the phone's browser (so the proxy cookie is fresh), then install
or reopen the app.

## 5. Push notifications

Web Push needs HTTPS (or `localhost` on the same machine). After step 4, open TeraOps on the phone, add it to the
home screen (Share → Add to Home Screen on iOS 16.4+, or Install app on Android), open it from the home screen,
then Settings → Notifications → Enable, and Send test. `VAPID_PRIVATE_KEY` was generated by gen-secrets; keep it,
or every phone must subscribe again.

## 6. Install agents

See [agent.md](agent.md). In short: Add device in the web app gives a pairing code and the commands for the
machine's OS. Keep `dry_run: true` until the "would run" entries in the audit log look right, then enable only the
actions you want for that machine.

## Operations

| Task | Command |
|---|---|
| Upgrade | `git pull && docker compose up -d --build` (database migrations run on start) |
| Logs | `docker compose logs -f api` |
| Back up the database | `docker compose exec -T postgres pg_dump -U teraops teraops \| gzip > teraops-$(date +%F).sql.gz` |
| Back up secrets | Copy `.env` somewhere safe and offline |
| Grafana (optional) | `docker compose --profile grafana up -d`, then `http://localhost:7952` through SSH or Tailscale |

Metrics are kept 30 days in Prometheus (`--storage.tsdb.retention.time`); daily energy totals are kept in
Postgres indefinitely.
