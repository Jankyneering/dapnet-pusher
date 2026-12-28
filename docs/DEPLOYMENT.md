# Deployment guide

How to run `dapnet-pusher` at home, in either mode, with Docker. For the
subscriber configuration format see [SUBSCRIBERS.md](SUBSCRIBERS.md).

## Architecture

```
rest mode (DAPNET_MODE=rest)
  internet ──HTTPS/HTTP──▶ DAPNET core  www.hampager.de:8080
                              │  GET /calls, GET /news   (basic auth, your DAPNET login)
                              ▼
                       dapnet-pusher ──filter: WATCH_CALLSIGNS / WATCH_RUBRICS / WATCH_ALL
                              │
transmitter mode (DAPNET_MODE=transmitter)
  internet/Hamnet ──TCP──▶ DAPNET core node  <zone-node>:43434
                              │  legacy transmitter protocol: auth, time sync, call stream
                              │  (every call routed to your transmitter's groups/timeslots, all RICs)
                              ▼
                       dapnet-pusher ──ack each call──▶ route to subscribers (RIC/function allowlists)
                              │
                              ├──▶ ntfy ──────────────▶ phone app / web
                              ├──▶ Gotify / Pushover / Telegram
                              └──▶ webhook ───────────▶ ESP32 + dot-matrix on your LAN
```

The bridge only makes **outbound** connections by default. The one exception
is the optional management API (transmitter mode, enabled by `API_KEY`), which
listens on `API_HOST`:`API_PORT` — default `127.0.0.1:8080`, so nothing is
reachable from outside the host unless you deliberately expose it. No router
port-forwarding is needed for the bridge itself. Put it on an always-on
machine (Raspberry Pi, NAS, home server) — not on the ESP32 itself.

## Prerequisites

| Requirement | rest mode | transmitter mode |
| --- | --- | --- |
| Docker + compose plugin | yes | yes |
| DAPNET user account (callsign + password) | yes | not needed |
| DAPNET **transmitter** account (callsign + AuthKey) | not needed | yes |
| Zone core node host:port | `www.hampager.de:8080` (default) | from your zone admin, port usually 43434 |

- **Transmitter account**: request one from the DAPNET admins (same process as
  for UniPager/openSPOT owners — typically a ticket via the DAPNET web
  interface at hampager.de). The AuthKey must be **alphanumeric** and the
  transmitter callsign **alphanumeric + underscore** (protocol regex
  limitation). Ask your zone admin which core node host:port to use; common
  examples are `dapnet.afu.rwth-aachen.de:43434` (internet) and Hamnet nodes
  such as `dapnet.db0sda.ampr.org:43434`.
- **Which mode?** Use `rest` if you only need your own callsign's pages and
  don't have a transmitter account. Use `transmitter` if you need RIC-level
  filtering, multiple subscribers with different RICs, or a zone feed for a
  display. REST filtering is by callsign/rubric name only — the API does not
  expose RICs to normal users.

## Quick start (Docker)

```bash
git clone https://github.com/Jankyneering/dapnet-pusher.git
cd dapnet-pusher
cp .env.example .env
$EDITOR .env                       # see the two walkthroughs below
docker compose up -d --build
docker compose logs -f dapnet-pusher
```

Send yourself a test page (from the DAPNET web interface to your own
callsign, or have a friend page your RIC) and watch the logs and your push
target.

### Walkthrough A — rest mode (simplest)

```ini
DAPNET_MODE=rest
DAPNET_URL=http://www.hampager.de:8080
DAPNET_USERNAME=dl1abc
DAPNET_PASSWORD=your-dapnet-password
WATCH_CALLSIGNS=dl1abc
# optional: WATCH_RUBRICS=wx,dapnet
PUSH_TARGET=ntfy
NTFY_URL=https://ntfy.sh
NTFY_TOPIC=my-long-random-topic-name
DAPNET_POLL_INTERVAL=60
```

Install the ntfy app on your phone and subscribe to `my-long-random-topic-name`.
On ntfy.sh a topic is effectively a password — pick something long and random.

> **Known limitation (verified 2026-12-21):** against the current public core
> (`www.hampager.de`, API v2), `GET /calls`, `/news` and `/rubrics` return
> `403 {"code":4030,"name":"Forbidden","message":"No permission for this
> request"}` for normal user accounts — even with a valid password (invalid
> credentials return `4010` instead, which is how you can tell your login is
> accepted). Rest mode (built against the legacy v1 API) therefore only works
> against cores that permit user-level reads. Note the v2 call model does
> include RICs (`recipients.pocsag[].ric`, see
> [API docs](https://dapnet-core.github.io/api-docs/)), so if you obtain read
> access, rest mode can be upgraded to v2 with RIC filtering. Without read
> access, use **transmitter mode** (Walkthrough B) with an admin-issued
> receiver/transmitter account.

### Walkthrough B — transmitter mode (RIC-level, multi-subscriber)

```ini
DAPNET_MODE=transmitter
TRANSMITTER_HOST=dapnet.example.org     # your zone's core node
TRANSMITTER_PORT=43434
TRANSMITTER_CALLSIGN=dl1abc-tx           # your transmitter account callsign
TRANSMITTER_AUTHKEY=YourAuthKey123       # alphanumeric only
STATE_FILE=/data/state.json
PUSH_RETRY_BACKOFF=2
RECONNECT_MIN_SECONDS=5
RECONNECT_MAX_SECONDS=300

SUBSCRIBERS=[{"name":"alice","rics":[1004,4520],"push":{"target":"ntfy","ntfy_topic":"alice-dapnet"}},{"name":"bob","rics":[1004],"push":{"target":"ntfy","ntfy_topic":"bob-dapnet"}},{"name":"shack-display","push":{"target":"webhook","webhook_url":"http://192.168.1.50:8080/page"}}]
```

Expected log sequence on success:

```
INFO dapnet_pusher.bridge: transmitter mode: dapnet.example.org:43434 as dl1abc-tx, subscribers=['alice', 'bob', 'shack-display']
INFO dapnet_pusher.transmitter: handshake complete, link ONLINE (timeslots 0189)
INFO dapnet_pusher.bridge: pushed to alice: RIC 1004 function 3: DAPNET → RIC 1004 (func 3)
```

Notes:

- The feed contains **every call routed to your transmitter's groups and
  timeslots** — all RICs of the zone, not only your subscribers'. That is why
  per-subscriber allowlists matter (see [SUBSCRIBERS.md](SUBSCRIBERS.md)).
- Type-5 numeric messages (pager time synchronisation) are acknowledged but
  not pushed unless `TRANSMITTER_INCLUDE_NUMERIC=true`.
- If the link drops, the bridge reconnects with exponential backoff between
  `RECONNECT_MIN_SECONDS` and `RECONNECT_MAX_SECONDS`; TCP keepalive detects
  dead peers within about a minute.
- For many subscribers, put the JSON in a file instead of the env var:
  `SUBSCRIBERS_FILE=/data/subscribers.json` and mount it in
  `docker-compose.yml`:
  ```yaml
  services:
    dapnet-pusher:
      build: .
      restart: unless-stopped
      env_file: .env
      volumes:
        - dapnet-pusher-data:/data
        - ./subscribers.json:/data/subscribers.json:ro
  volumes:
    dapnet-pusher-data:
  ```

## The self-hosted ntfy service

Both compose files deploy a complete stack: **dapnet-pusher + ntfy**
(`binwiederhier/ntfy:v2.39.0`, web UI + API on host port **8081**). The bridge
publishes to ntfy over the internal Docker network (`http://ntfy:80`); your
phone app and the web UI reach it at `http://<host>:8081`.

**Auth is provisioned automatically** by a small inline entrypoint: at
container start it bcrypt-hashes the plaintext passwords from the environment
and exports ntfy's declarative auth config. No host files or manual commands
are needed (TrueNAS paste-YAML friendly). The resulting access model:

| User | Role | Access | Used by |
| --- | --- | --- | --- |
| `admin` | admin | read/write on all topics | you — phone app + web UI login |
| `dapnet` | user | **write-only** on topics matching `dapnet*` | dapnet-pusher (basic auth: `NTFY_USERNAME`/`NTFY_PASSWORD`) |
| anonymous | — | denied (`auth-default-access: deny-all`) | — |

**Before deploying, change in the compose file:** `NTFY_ADMIN_PASSWORD`,
`NTFY_PUBLISHER_PASSWORD` (must equal dapnet-pusher's `NTFY_PASSWORD`),
`NTFY_BASE_URL` (your external ntfy URL, e.g. `http://192.168.1.10:8081` or a
reverse-proxy hostname), and the port mapping if 8081 is taken. To rotate
credentials later, edit and `docker compose up -d` — declarative users are
updated on every start. Message cache and the auth DB persist in the ntfy
volume (`ntfy-cache`, or `<dataset>/ntfy` in the GHCR/TrueNAS variant).

**Phone app setup:** add server `http://<host>:8081`, log in with user
`admin` + `NTFY_ADMIN_PASSWORD`, subscribe to topic `dapnet`. The web UI at
the same URL uses the same login. For access beyond your trusted LAN, put
HTTPS in front (e.g. your nginx reverse proxy) — plain HTTP sends credentials
in cleartext; the bridge→ntfy hop stays inside the Docker network.

**Prefer ntfy.sh or another external server?** Delete the `ntfy` service (and
`depends_on`) from the compose file and set `NTFY_URL: "https://ntfy.sh"`,
your topic, and optionally `NTFY_TOKEN` (bearer) on dapnet-pusher. Bearer
token and basic auth are both supported by the bridge; basic auth takes
precedence when `NTFY_USERNAME` is set.

**Managing ntfy users** (all verified live against ntfy v2.39.0):
- **Rename the admin / make it non-guessable:** set `NTFY_ADMIN_USER: "yourname"`
  (new optional env var, default `admin`) plus a fresh `NTFY_ADMIN_PASSWORD`, then
  recreate the container. ntfy's provisioning sync deletes the *previously
  provisioned* `admin` automatically — verified: old login returns 401, new one
  works. Do **not** just run `ntfy user del admin` without changing the config:
  the entrypoint re-provisions it on the next start.
- **Rename the publisher:** `NTFY_PUBLISHER_USER` (default `dapnet`) — must match
  dapnet-pusher's `NTFY_USERNAME`. The ACL topic pattern is `dapnet*`; keep
  `NTFY_TOPIC` within that pattern or edit the `NTFY_AUTH_ACCESS` line.
- **Add regular users (CLI):** these are *not* provisioned, so they survive
  restarts and are never touched by the config sync:
  ```bash
  printf 'password\npassword\n' | docker exec -i -e NTFY_AUTH_FILE=/var/cache/ntfy/user.db \
    ntfy ntfy user add someuser          # add (role: user)
  docker exec -e NTFY_AUTH_FILE=/var/cache/ntfy/user.db ntfy \
    ntfy user add --role=admin otheradmin # add an admin (interactive: use -it)
  docker exec -e NTFY_AUTH_FILE=/var/cache/ntfy/user.db ntfy \
    ntfy access someuser dapnet ro       # grant read-only on topic dapnet
  docker exec -e NTFY_AUTH_FILE=/var/cache/ntfy/user.db ntfy ntfy user list
  docker exec -e NTFY_AUTH_FILE=/var/cache/ntfy/user.db ntfy ntfy user del someuser
  ```
  Add `-e NTFY_AUTH_DEFAULT_ACCESS=deny-all` to `user list` for an accurate
  display of the anonymous default. Passwords can be piped (stdin fallback) or
  typed interactively with `docker exec -it`.
- **Fully declarative alternative:** set `NTFY_AUTH_USERS` yourself in the
  compose env (format `name:bcrypt-hash:role`, comma-separated) — the entrypoint
  detects it and backs off. Generate hashes with
  `printf 'pw\npw\n' | docker run --rm -i binwiederhier/ntfy:v2.39.0 ntfy user hash`.
  If you go this route you must also set `NTFY_AUTH_FILE`,
  `NTFY_AUTH_DEFAULT_ACCESS` and `NTFY_AUTH_ACCESS` yourself.

**Notes on the official ntfy docs examples** (docs.ntfy.sh/config):
- The stack includes the docs' **healthcheck** (`/v1/health`) and **`init: true`**.
  Verified live: `/v1/health` is auth-exempt, so the check passes even with
  `deny-all`, and the container reports `healthy`.
- **Login portal:** `NTFY_ENABLE_LOGIN: "true"` *and* `NTFY_REQUIRE_LOGIN: "true"`
  are set. They do different things: `enable-login` (ntfy default: *off*) allows
  the web app to offer login at all — without it there is no login portal, which
  is why vanilla ntfy has none. `require-login` forces the login wall for every
  web app action, so visitors see the sign-in screen immediately instead of a
  browsable UI. Both are enabled here because the stack is a private instance
  (`deny-all`). API basic auth (phone app, bridge) works regardless of these
  flags — they only affect the browser web app. If your running container shows
  no login wall, check the flags actually reached it:
  `docker inspect ntfy --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E 'ENABLE_LOGIN|REQUIRE_LOGIN'`
- `upstream-base-url` (e.g. `https://ntfy.sh`) is an optional relay that forwards
  your messages through ntfy.sh for Firebase/APNS instant phone push — handy if
  you *don't* want to expose your server, but note message content then leaves
  your infrastructure. Not configured here.
- `NTFY_WEB_PUSH_*` keys are for browser WebPush only (optional; the phone app
  doesn't need them). `/var/lib/ntfy` vs `/var/cache/ntfy` in the docs is just a
  path convention — this stack uses `/var/cache/ntfy` consistently for cache,
  auth DB and volume. `user: UID:GID` (running ntfy as non-root) is optional and
  would require matching volume ownership.

## Management API (optional, transmitter mode)

Set `API_KEY` to let subscribers enroll themselves and manage their own RIC
watch lists at runtime — see [SUBSCRIBERS.md](SUBSCRIBERS.md#self-service-registration-management-api)
for the full endpoint reference and curl examples. Deployment notes:

- Default bind `127.0.0.1:8080` (host-only). For LAN subscribers (e.g. an
  ESP32 enrolling itself), set `API_HOST=0.0.0.0` and publish the port:
  ```yaml
  services:
    dapnet-pusher:
      # ...
      ports:
        - "8080:8080"        # management API; keep on trusted LANs only
  ```
- API-created subscribers persist to `SUBSCRIBERS_STATE_FILE` (default
  `<STATE_FILE dir>/subscribers.runtime.json`, inside the data volume) and
  survive restarts; delete that file to forget all API registrations.
- The runtime file contains push targets (possibly with tokens) — protect it
  like `.env`. Auth keys are stored as SHA-256 hashes and shown only once at
  enrollment.
- `API_KEY` in rest mode is a configuration error; if the API port is taken,
  the bridge logs it and keeps running without the API.

## Exposing the management API + web UI safely (temporary internet access)

The API and the mini web UI (`http://host:port/`) share one port and one auth
model. Built-in guardrails: minimum `API_KEY` length (16 chars, 24 for remote
binding), an explicit `API_ALLOW_REMOTE=true` interlock for any non-loopback
`API_HOST` (config error otherwise), per-IP rate limiting of failed logins
(10 failures / 5 min → `429`), security headers on every response
(`nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
`Cache-Control: no-store`), a strict CSP on the UI, request-size caps and
connection timeouts. Subscriber-chosen `auth_key`s must be ≥ 16 chars;
auto-generated ones are 32 chars.

Safe exposure options, best first:

1. **VPN overlay (recommended):** Tailscale/WireGuard on the host and your
   dev machines — the API never touches the public internet, no TLS needed.
2. **Built-in TLS:** set `API_TLS_CERT` + `API_TLS_KEY` (PEM files, min TLS
   1.2) and publish the port. Get a certificate from Let's Encrypt or use a
   self-signed one for development (`curl -k` / browser warning). When mounting
   the files into the container, make sure they are readable by the container
   user (uid 10001) — e.g. `chmod 644 key.pem` or `chown 10001:10001` — openssl
   creates private keys as `0600`, which the non-root container user cannot
   read (the API then logs `Permission denied` and the bridge continues
   without it).
3. **HTTPS reverse proxy** (Caddy/nginx) in front, which also gives you
   source-IP allowlists and extra rate limiting.

Never expose plain HTTP to the internet: the API key transits in cleartext.
Use a unique random `API_KEY` — never reuse your DAPNET password or
transmitter AuthKey. Restrict source IPs at the firewall/proxy where
possible. For temporary development exposure: enable it, verify, watch
`docker compose logs` for `rate limiting API auth failures` warnings, and
**disable it when done** (unset `API_KEY` and `API_ALLOW_REMOTE`, restart) —
the bridge returns to outbound-only operation.

## State, volumes and resets

- Dedupe state lives in `STATE_FILE` (default `/data/state.json` inside the
  container, on the `dapnet-pusher-data` volume). It stores a timestamp
  watermark (rest mode) and recently seen message fingerprints.
- **Restarts do not re-notify** old messages as long as the volume persists.
- To reset dedupe (e.g. after changing subscribers), stop the container and
  delete the state file
  (`docker compose run --rm --entrypoint rm dapnet-pusher -f /data/state.json`
  or remove the volume), then start again. In rest mode the existing backlog is
  skipped on first start unless `INITIAL_BACKLOG=true`; in transmitter mode
  only the dedupe window (`DEDUPE_WINDOW_SECONDS`, default 600 s) applies, so
  a reset mainly affects recently seen messages.
- Back up `/data` if you care about not re-notifying after a disk loss;
  otherwise it is safe to lose.

## Deploying on TrueNAS with the prebuilt GHCR image

The repo publishes multi-arch images (amd64 + arm64) to GHCR on every push to
`main`: `ghcr.io/jankyneering/dapnet-pusher:latest` (plus `main`, `<sha>`, and
version tags like `1.3.0` when you push a git tag `v1.3.0`). The file
`docker-compose.ghcr.yml` in the repo root is ready to paste.

1. **Package access:** open the package page
   (github.com/Jankyneering/dapnet-pusher/pkgs/container/dapnet-pusher). If it
   is private, either make it public in *Package settings → Danger Zone →
   Change visibility*, or authenticate TrueNAS/the host with a GitHub PAT that
   has the `read:packages` scope:
   `echo <PAT> | docker login ghcr.io -u <username> --password-stdin`.
2. **Create a dataset** for persistent state, e.g. `tank/appdata/dapnet-pusher`
   (Datasets screen). The bridge stores its dedupe state and any API-enrolled
   subscribers under `/data`. The container runs as non-root **uid 10001**, so
   make the dataset writable by that uid — on the TrueNAS shell:
   `chown -R 10001:10001 /mnt/tank/appdata/dapnet-pusher` (the ntfy container
   runs as root and is unaffected).
3. **Deploy:** in TrueNAS SCALE go to *Apps → Deploy via YAML* (custom app),
   paste the contents of `docker-compose.ghcr.yml`, and before deploying:
   - change the volume host path `/mnt/tank/appdata/dapnet-pusher` to your
     dataset,
   - fill in the `environment:` values for your mode (transmitter
     host/callsign/AuthKey + `WATCH_RICS`, or rest-mode username/password +
     `WATCH_CALLSIGNS`) and your push target (`NTFY_TOPIC` etc.),
   - change the ntfy passwords (`NTFY_ADMIN_PASSWORD`,
     `NTFY_PUBLISHER_PASSWORD` = dapnet-pusher's `NTFY_PASSWORD`) and
     `NTFY_BASE_URL`; the stack also publishes ntfy on port **8081** with its
     cache in `<dataset>/ntfy` — pick a free port,
   - if you want the web UI / management API, uncomment the `ports:` mapping
     and set `API_KEY` (plus `API_HOST`/`API_ALLOW_REMOTE` per the hardening
     rules — keep it on the LAN or behind TLS/VPN).
4. **Logs:** *Apps → your app → Workspace/Logs*, or on the host:
   `docker compose -f docker-compose.ghcr.yml logs -f` (or `docker logs -f
   dapnet-pusher`).
5. **Updates:** images are rebuilt on every push to `main`. To update, pull and
   recreate: `docker compose -f docker-compose.ghcr.yml pull && docker compose
   -f docker-compose.ghcr.yml up -d` (or use the app's update/redeploy action
   in the TrueNAS UI). Pin a version tag (e.g. `:1.3.0`) in the compose file if
   you prefer controlled upgrades over `:latest`.

The bridge needs **outbound** internet access only (TCP 43434 to the core node
in transmitter mode, TCP 8080/443 for rest mode and push targets). No inbound
ports unless you enable the management API.

## Running without Docker

Python 3.11+ suffices; there are no third-party dependencies:

```bash
cd dapnet-pusher
set -a; . ./.env; set +a           # or: export $(grep -v '^#' .env | xargs)
STATE_FILE=./state.json python3 -m dapnet_pusher
```

Example systemd unit:

```ini
[Unit]
Description=dapnet-pusher
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/dapnet-pusher
EnvironmentFile=/opt/dapnet-pusher/.env
ExecStart=/usr/bin/python3 -m dapnet_pusher
Restart=always
RestartSec=10
User=dapnet

[Install]
WantedBy=multi-user.target
```

## Updating

```bash
cd dapnet-pusher
git pull
docker compose up -d --build
docker compose logs --tail=50 dapnet-pusher
```

Your `.env` and the data volume are untouched by updates.

## Home network placement and security

- **Outbound only**: rest mode needs TCP 8080 (HTTP) to the core plus HTTPS
  443 to your push target; transmitter mode needs TCP 43434 to the zone node
  plus HTTPS 443 to push targets. No inbound rules, no port forwarding.
- **Credentials travel in cleartext** in both modes (HTTP basic auth in rest
  mode, plain TCP AuthKey in transmitter mode) — exactly like the official web
  frontend and real transmitters. Only run the bridge on networks you trust,
  or tunnel the connection over a VPN / Hamnet.
- Keep `.env` readable only by you (`chmod 600 .env`); it is in `.gitignore`.
  The bridge never logs passwords or AuthKeys.
- The ESP32 should **not** hold the DAPNET connection itself: it would need
  your credentials on the device and could never deep-sleep. Let the bridge
  hold the link and push to the ESP32 over your LAN (webhook) — see
  [SUBSCRIBERS.md](SUBSCRIBERS.md) for receiver code.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `login failed: Invalid credentials` | wrong AuthKey, or key contains non-alphanumeric characters, or transmitter not registered / disabled | re-check `TRANSMITTER_CALLSIGN`/`TRANSMITTER_AUTHKEY` with your zone admin; protocol requires alphanumeric key |
| `login failed: Transmitter not registered` | callsign typo | use the exact registered transmitter callsign |
| `handshake complete` never appears; `timed out waiting for master` | wrong host/port, firewall blocking outbound 43434, node down | verify host:port with zone admin; test with `nc -vz <host> 43434` |
| `cannot connect ... Connection refused` | nothing listening on that port | wrong port or wrong host |
| Link ONLINE but no pushes | no calls routed to your transmitter's groups/timeslots, or subscribers' allowlists match nothing | ask zone admin to check your transmitter's groups/timeslots; temporarily add a subscriber without `rics` to see all zone traffic; check `LOG_LEVEL=DEBUG` |
| Repeated `reconnecting in N s` | link drops repeatedly | check network stability; look at the preceding error line; backoff caps at `RECONNECT_MAX_SECONDS` |
| rest mode: `GET /calls failed: HTTP 401/403` | wrong DAPNET username/password | verify credentials on hampager.de |
| Duplicate notifications | state volume not persisted, or identical message re-sent after `DEDUPE_WINDOW_SECONDS` | mount `/data` on a volume; raise `DEDUPE_WINDOW_SECONDS` |
| `Permission denied: '/data/state.json.tmp'` (plus a reconnect after each message) | bind-mounted state directory not writable by the container's non-root user (uid 10001) — typical with TrueNAS datasets owned by root | on the host: `chown -R 10001:10001 /mnt/tank/appdata/dapnet-pusher`, then recreate the container. Named volumes need no change. Until fixed, dedupe state is not persisted (recent pages may be re-sent after a restart); v1.4.1+ no longer reconnects the link on disk errors |
| `push attempt ... failed` | push target unreachable / bad token / wrong URL | check target URL and tokens; test with `curl` |
| API returns `401`/`403` | missing or wrong `X-API-Key` / bearer token | use the operator `API_KEY` to enroll; use the personal `auth_key` returned at enrollment for self-service |
| `management API failed to start ... address already in use` | `API_PORT` already taken | change `API_PORT`; the bridge keeps running without the API |
| rest mode feels slow / large responses | `GET /calls` returns up to ~24 h of network-wide history | raise `DAPNET_POLL_INTERVAL` (e.g. 120) |

Set `LOG_LEVEL=DEBUG` for protocol-level detail (received lines, skipped
numeric messages, dedupe decisions).
