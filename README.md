# dapnet-pusher

A small, dependency-free bridge that receives [DAPNET](https://hampager.de)
pages and forwards them as **push notifications** to your phone, desktop or
ESP32 display. Run it in Docker. Two input modes:

- **`rest`** (default): polls the DAPNET core REST API and filters by
  callsign/rubric — works with your normal DAPNET login, no special account.
- **`transmitter`**: logs into a core node over the legacy **transmitter TCP
  protocol** (port 43434) exactly like a real POCSAG transmitter — but instead
  of transmitting RF, it acknowledges each call and pushes it to subscribers.
  The bridge sits in your geographic zone (its transmitter groups/timeslots)
  and sees every call routed there, at **RIC level**.

```
rest mode:      DAPNET core :8080 ──GET /calls,/news──▶ filter (callsigns/rubrics) ──▶ push
transmitter:    DAPNET core :43434 ──TCP call stream (all RICs of the zone)──▶ filter (per-subscriber RICs) ──▶ push
                                                        │
                                                        └──▶ ntfy / Gotify / Pushover / Telegram / webhook ──▶ phone, ESP32, ...
```

## Documentation

- **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** — full deployment guide: prerequisites, both modes walkthroughs, Docker and systemd, state/volumes, security, troubleshooting.
- **[docs/SUBSCRIBERS.md](docs/SUBSCRIBERS.md)** — subscriber configuration reference (schema, all push targets, worked examples), ESP32/dot-matrix receiver code, and how to add a new push target to the bridge.

## Transmitter mode — receive-only "transmitter" in your zone

With `DAPNET_MODE=transmitter` the bridge speaks the client side of the
protocol implemented by the DAPNET core (`transmission.ServerHandler`):

1. TCP connect to your zone's core node (port 43434) and send the auth line
   `[<device> v<version> <callsign> <authkey>]`.
2. Time-sync loops (`2:<time>` → answer `<line>:0000` + `+`), optional clock
   order (`3:...` → `+`), timeslots (`4:<slots>` → `+`) — link is ONLINE.
3. The master sends one call at a time as
   `#<seq> <type>:<speed>:<ric-hex>:<function>:<text>` and waits for the ack
   `#<seq+1 mod 256> +`. The bridge acks immediately and routes the message to
   matching subscribers. Numeric (type 5) messages such as pager time sync are
   acked but skipped by default.
4. On link loss it reconnects with exponential backoff; TCP keepalive detects
   dead peers. Lines are `\n`-delimited US-ASCII, max 2048 bytes (core framing).
   The core does not escape newlines embedded in call text, so the bridge
   reassembles continuation lines during a short idle window before acknowledging
   the call; multiline pages therefore keep their line breaks in notifications.

**Requirements:** a transmitter account (callsign + AuthKey) from the DAPNET
admins, and the host:port of your zone's core node (ask your zone admin).
The protocol regex requires an **alphanumeric AuthKey** and an
**alphanumeric + underscore callsign**. The feed contains every call routed to
your transmitter's groups/timeslots — all RICs of the zone, not just yours.

### Subscribers: who gets which RICs

In transmitter mode you configure **subscribers**, each with their own
allowlist and push target (`SUBSCRIBERS` JSON env var or `SUBSCRIBERS_FILE`):

```json
[
  {"name": "alice", "rics": [1004, 4520], "functions": [3],
   "push": {"target": "ntfy", "ntfy_topic": "alice-dapnet", "priority": 4}},
  {"name": "shack-screen",
   "push": {"target": "webhook", "webhook_url": "http://192.168.1.50:8080/page"}}
]
```

- `rics`: decimal RIC allowlist (21-bit, 1..2097151). **Omit it and the
  subscriber receives every RIC** (device-side filtering).
- `functions`: optional POCSAG function-bit filter (0..3).
- `push`: any of the five targets; keys mirror the env var names in lowercase.
- Without `SUBSCRIBERS`, a single default subscriber is built from
  `PUSH_TARGET`/`WATCH_RICS` (empty `WATCH_RICS` = all RICs).

**Recommendation — filter at the bridge, not on the device.** On RF every
pager in range physically hears everything and filters by RIC; that is a
property of the medium, not a design goal. Push notifications are unicast:
sending the whole zone feed to every subscriber redistributes *other people's*
pages (personal messages, emergency traffic) to non-addressees, wakes their
devices for nothing and spams their topics. Give each subscriber only the RICs
they own or are authorized for. Device-side filtering (a subscriber without
`rics`) is reasonable only for a single user who owns all the RICs involved
and accepts seeing the zone's remaining traffic.

Identical `(subscriber, RIC, function, text)` messages are suppressed for
`DEDUPE_WINDOW_SECONDS` (default 600 s) so retransmissions and cyclic rubric
repeats don't spam; pushes are retried `PUSH_RETRIES` times with backoff
before a message is dropped (it was already acked at protocol level).

## Subscriber self-service API + web UI (transmitter mode, optional)

Instead of editing `SUBSCRIBERS` and restarting, subscribers can enroll
themselves and manage their own RIC watch list — via the JSON API **or the
built-in mini web UI** served at `http://<host>:<port>/` (same port as the
API, enabled by setting `API_KEY`; disabled by default — no listening socket
otherwise). The UI offers status, subscriber list, enroll/edit forms, test
push and delete; sign in with the operator `API_KEY`, or with your personal
`auth_key` plus your subscriber name. The key is kept in `sessionStorage`
only and sent as the `X-API-Key` header.

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `GET /` , `GET /ui/*` | none (login page) | web UI (HTML/JS/CSS, strict CSP) |
| `GET /health` | none | liveness + mode |
| `GET /status` | operator `API_KEY` | mode, version, link state, subscriber counts, uptime |
| `GET /subscribers` | operator `API_KEY` | list all subscribers |
| `POST /subscribers` | operator `API_KEY` | enroll a new subscriber (name, rics, functions, push); returns its personal `auth_key` (shown once) |
| `GET /subscribers/{name}` | operator key or the subscriber's own `auth_key` | read one watch list |
| `PUT /subscribers/{name}` | operator key or own `auth_key` | update own rics/functions/push/priority |
| `DELETE /subscribers/{name}` | operator key or own `auth_key` | remove own subscription |
| `POST /subscribers/{name}/test` | operator key or own `auth_key` | send a test notification to that subscriber |

```bash
# enroll (operator shares API_KEY with trusted subscribers):
curl -X POST http://127.0.0.1:8080/subscribers \
  -H 'X-API-Key: <API_KEY>' -H 'Content-Type: application/json' \
  -d '{"name":"alice","rics":[1004,4520],"push":{"target":"ntfy","ntfy_topic":"alice-dapnet"}}'
# → 201 with "auth_key": "..." (store it; shown only once, stored as a hash)

# the subscriber then manages its own list with its personal key:
curl -X PUT http://127.0.0.1:8080/subscribers/alice \
  -H 'X-API-Key: <alice-auth_key>' -H 'Content-Type: application/json' \
  -d '{"rics":[1004,4520,2001]}'
```

API-created subscribers persist to `SUBSCRIBERS_STATE_FILE` (default
`<STATE_FILE dir>/subscribers.runtime.json`) and survive restarts; static
`SUBSCRIBERS` entries stay operator-managed and are read-only via the API.
Default bind is `127.0.0.1`.

### Exposing the API/UI safely (e.g. temporary internet access for development)

Guardrails built in: `API_KEY` must be ≥ 16 chars (≥ 24 for remote binding);
a non-loopback `API_HOST` requires the explicit `API_ALLOW_REMOTE=true`
opt-in (config error otherwise); failed logins are rate-limited per client IP
(10 failures / 5 min → `429`); all responses carry `nosniff`, `X-Frame-Options:
DENY`, `no-store` and (for the UI) a strict CSP; request bodies are size-capped
and connections time out. Built-in TLS is available via `API_TLS_CERT` +
`API_TLS_KEY` (min TLS 1.2).

Recommendations, in order: **1)** don't expose it publicly at all — use
Tailscale/WireGuard; **2)** if you must, serve HTTPS (built-in TLS or an
HTTPS reverse proxy) — never plain HTTP over the internet, since the API key
would transit in cleartext; **3)** use a unique random `API_KEY` (never reuse
your DAPNET password or transmitter AuthKey); **4)** restrict source IPs at
the firewall/reverse proxy where possible; **5)** treat it as temporary:
watch the logs for `429` rate-limit warnings and disable it when done
(unset `API_KEY`/`API_ALLOW_REMOTE`, restart). See
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the full checklist.

## REST mode — callsign/rubric filtering without a transmitter account

`DAPNET_MODE=rest` polls `GET {DAPNET_URL}/calls` (and `/news`) with HTTP basic
auth using your normal DAPNET username/password, then filters client-side by
`WATCH_CALLSIGNS` / `WATCH_RUBRICS` / `WATCH_ALL`. The core retains calls ~24 h,
so a 30–120 s poll interval is safe. Dedupe uses a persisted watermark +
fingerprints; the first-start backlog is skipped unless `INITIAL_BACKLOG=true`;
failed pushes are retried on the next poll. Emergency calls get max priority
and a 🚨 marker.

> **Known limitation (verified 2026-12-21):** the public core at
> `www.hampager.de` currently answers `GET /calls`, `/news` and `/rubrics`
> with `403 {"code":4030,"name":"Forbidden","message":"No permission for this
> request"}` for **normal user accounts** (valid logins included — invalid
> credentials get `4010` instead). Rest mode was built against the legacy v1
> API and only works against cores that permit user-level reads. The current
> public API is **v2** ([docs](https://dapnet-core.github.io/api-docs/)), whose
> call model includes `recipients.pocsag[].ric`. If reads are not permitted for
> your account, use **transmitter mode** with an admin-issued receiver account
> instead — see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Quick start

**Option A — prebuilt image from GHCR (no build, recommended for servers/NAS):**

```bash
# docker-compose.ghcr.yml pulls ghcr.io/jankyneering/dapnet-pusher:latest
docker compose -f docker-compose.ghcr.yml up -d
docker compose -f docker-compose.ghcr.yml logs -f
```

Edit the `environment:` block in `docker-compose.ghcr.yml` first (mode,
credentials, push target). Images are built and published automatically on
every push to `main` by `.github/workflows/docker-publish.yml` (multi-arch
amd64/arm64). If the package is private, `docker login ghcr.io` with a GitHub
PAT (`read:packages`) first, or make the package public in its GitHub package
settings. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the TrueNAS guide.

**The stack includes a self-hosted ntfy** (port `8081`): point your phone app
at `http://<host>:8081`, log in as user `admin` with `NTFY_ADMIN_PASSWORD`
from the compose file, and subscribe to topic `dapnet`. See
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#the-self-hosted-ntfy-service).

**Option B — build from source:**

```bash
git clone https://github.com/Jankyneering/dapnet-pusher.git
cd dapnet-pusher
cp .env.example .env
$EDITOR .env        # pick a mode, fill in credentials and push target
docker compose up -d --build
docker compose logs -f
```

This variant also starts the self-hosted ntfy (port `8081`, same phone-app
setup as above); the ntfy-related values are inline in the compose file and
override `.env`.

- **rest mode**: set `DAPNET_USERNAME`, `DAPNET_PASSWORD`, `WATCH_CALLSIGNS`.
- **transmitter mode**: set `DAPNET_MODE=transmitter`, `TRANSMITTER_HOST`,
  `TRANSMITTER_PORT`, `TRANSMITTER_CALLSIGN`, `TRANSMITTER_AUTHKEY`, and either
  `WATCH_RICS` + one push target or a `SUBSCRIBERS` JSON array.

Then subscribe to your topic/target (ntfy app, Gotify app, Pushover, Telegram
chat, or point a webhook at your ESP32's HTTP endpoint).

## Configuration

All configuration is via environment variables (see `.env.example` for the
annotated full list).

| Variable | Default | Meaning |
| --- | --- | --- |
| `DAPNET_MODE` | `rest` | `rest` or `transmitter` |
| `DAPNET_URL` | `http://www.hampager.de:8080` | core REST API base URL (rest mode) |
| `DAPNET_USERNAME` / `DAPNET_PASSWORD` | — | DAPNET account (rest mode) |
| `DAPNET_POLL_INTERVAL` / `DAPNET_TIMEOUT` | `60` / `15` | poll interval / HTTP timeout (seconds) |
| `WATCH_CALLSIGNS` / `WATCH_RUBRICS` / `WATCH_ALL` | — | rest-mode filter |
| `TRANSMITTER_HOST` / `TRANSMITTER_PORT` | — / `43434` | core node for transmitter mode |
| `TRANSMITTER_CALLSIGN` / `TRANSMITTER_AUTHKEY` | — | transmitter account |
| `TRANSMITTER_DEVICE` / `TRANSMITTER_VERSION` | `dapnet-pusher` / pkg version | reported to the core |
| `TRANSMITTER_INCLUDE_NUMERIC` | `false` | also push type-5 numeric messages |
| `RECONNECT_MIN_SECONDS` / `RECONNECT_MAX_SECONDS` | `5` / `300` | reconnect backoff |
| `WATCH_RICS` | — | RIC allowlist for the default subscriber (decimal or 0x-hex) |
| `SUBSCRIBERS` / `SUBSCRIBERS_FILE` | — | JSON array of subscribers (see above) |
| `API_KEY` / `API_HOST` / `API_PORT` | — / `127.0.0.1` / `8080` | management API + web UI for subscriber self-service (transmitter mode only) |
| `API_ALLOW_REMOTE` / `API_TLS_CERT` / `API_TLS_KEY` | `false` / — / — | remote-binding opt-in interlock; built-in TLS for the API/UI |
| `SUBSCRIBERS_STATE_FILE` | `<STATE_FILE dir>/subscribers.runtime.json` | persistence for API-created subscribers |
| `DEDUPE_WINDOW_SECONDS` | `600` | stream-mode dedupe window |
| `PUSH_RETRIES` / `PUSH_RETRY_BACKOFF` | `3` / `2` | push retry policy (stream mode) |
| `OVERLAP_SECONDS` | `300` | rest-mode re-check window behind the watermark |
| `INITIAL_BACKLOG` | `false` | rest mode: also push existing calls on first start |
| `STATE_FILE` | `/data/state.json` | dedupe state file (put it on a volume) |
| `PUSH_TARGET` | `ntfy` | default subscriber target: `ntfy`, `gotify`, `pushover`, `telegram`, `webhook` |
| `PUSH_PRIORITY` | `3` | default priority 1–5 |
| `NTFY_URL` / `NTFY_TOPIC` / `NTFY_TOKEN` | `https://ntfy.sh` | ntfy target |
| `GOTIFY_URL` / `GOTIFY_TOKEN` | — | Gotify target |
| `PUSHOVER_TOKEN` / `PUSHOVER_USER` | — | Pushover target |
| `TELEGRAM_TOKEN` / `TELEGRAM_CHAT_ID` | — | Telegram target |
| `WEBHOOK_URL` (+ `WEBHOOK_HEADER_NAME`/`VALUE`) | — | generic JSON webhook target |
| `LOG_LEVEL` | `INFO` | log verbosity |

### Webhook payload

`PUSH_TARGET=webhook` POSTs JSON to `WEBHOOK_URL`. REST mode calls:

```json
{
  "title": "DAPNET → DL1ABC",
  "message": "meet at 18:00",
  "footer": "from dl0xyz · 2024-05-01 12:00 UTC",
  "priority": 3,
  "tags": [],
  "extra": {"kind": "call", "from": "dl0xyz", "timestamp": "...", "emergency": false,
            "recipients": ["dl1abc"], "matched": ["dl1abc"], "transmitter_groups": ["dl-all"]}
}
```

Transmitter mode messages use `"kind": "pocsag"` with `ric`, `function`,
`speed`, `numeric`, `seq`, `received_at` and `subscriber` in `extra`, and a
title like `DAPNET → RIC 1004 (func 3)`. Rubric news uses `"kind": "news"`.

## Running without Docker

Python 3.11+ is enough; there are no third-party dependencies:

```bash
export $(grep -v '^#' .env | xargs)
STATE_FILE=./state.json python3 -m dapnet_pusher
```

## Development

```bash
python3 -m unittest discover -v   # 94 tests
docker build -t dapnet-pusher .
```

The suite covers config parsing/validation for both modes, timestamp formats,
call/news normalization, the transmitter handshake and ack sequence (including
the `FF`→`00` wrap) against a scripted fake master, subscriber RIC/function
routing, dedupe windows, push retries, state persistence, all five push
targets, and end-to-end runs against fake REST core, fake TCP master and fake
push receivers on loopback.

## Security notes

- **rest mode**: the public core only offers plain HTTP on port 8080, so your
  DAPNET password travels base64-encoded (effectively cleartext) — same as the
  official web frontend. Use trusted networks or a VPN.
- **transmitter mode**: the AuthKey goes over plain TCP to the core node, same
  as real transmitters (UniPager etc.) do. Use trusted networks/Hamnet/VPN.
- Keep `.env` and `SUBSCRIBERS_FILE` out of git (`.env` is in `.gitignore`);
  the bridge never logs passwords or AuthKeys.
- The bridge makes outbound connections only and opens no listening ports,
  **unless the management API is enabled** (`API_KEY` set, transmitter mode) —
  then it listens on `API_HOST`:`API_PORT` (default `127.0.0.1:8080`).
- Only subscribe RICs you own or are authorized to receive — see the
  recommendation above.

## Notes and limitations

- One-way bridge: DAPNET → push. Nothing is ever transmitted over the air;
  sending pages *into* DAPNET is not implemented.
- REST mode filters by callsign/rubric, not RIC (the API hides RICs from
  normal users). Use transmitter mode for RIC-level filtering.
- One `SUBSCRIBERS` set per container; run a second container for a different
  zone/node.
- `GET /calls` in rest mode returns all recent calls network-wide (up to ~24 h
  of history); filtering is local, so the first response can be large on busy
  days — raise `DAPNET_POLL_INTERVAL` if that concerns you.
- Not affiliated with the DAPNET project; DAPNET is a Decentralized Amateur
  Paging Network operated by radio amateurs.
