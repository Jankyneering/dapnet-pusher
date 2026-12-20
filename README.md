# dapnet-pusher

A small, dependency-free bridge that polls the [DAPNET](https://hampager.de) core
REST API and forwards pages addressed to you as **push notifications** to your
phone or desktop. Run it in Docker and your DAPNET pages arrive as ordinary push
notifications — no POCSAG pager required.

```
DAPNET core ──GET /calls, /news──▶ dapnet-pusher ──POST──▶ ntfy / Gotify / Pushover / Telegram / webhook ──▶ your phone
```

## How it works

- Polls `GET {DAPNET_URL}/calls` (and `/news` if you watch rubrics) with HTTP
  basic auth using your normal DAPNET username/password. Any authenticated
  DAPNET user may read the recent call list; the bridge filters it client-side
  down to the callsigns/rubrics you configure.
- The core retains calls for ~24 h (configurable on the core, default
  `callExpirationTimeInMinutes: 1440`), so a poll interval of 30–120 s is safe
  and short downtimes do not lose pages.
- New messages are deduplicated with a fingerprint (timestamp + text +
  recipients) and a timestamp watermark, persisted to `STATE_FILE` on a Docker
  volume — restarts do not re-notify old pages.
- On first start the existing backlog is skipped (set `INITIAL_BACKLOG=true` to
  push it instead).
- If a push fails, the message is **not** marked as seen and is retried on the
  next poll.
- Emergency calls are pushed with maximum priority and a 🚨 marker.

## Quick start

```bash
git clone https://github.com/Jankyneering/dapnet-pusher.git
cd dapnet-pusher
cp .env.example .env
$EDITOR .env        # set DAPNET_USERNAME, DAPNET_PASSWORD, WATCH_CALLSIGNS, NTFY_TOPIC
docker compose up -d --build
docker compose logs -f
```

Then subscribe to your topic:

- **ntfy**: install the ntfy app (Android/iOS) or use the web app, subscribe to
  the topic you set in `NTFY_TOPIC` (on `https://ntfy.sh` or your own server).
  Pick a long random topic name — on ntfy.sh a topic is effectively a password.
- **Gotify / Pushover / Telegram / webhook**: set `PUSH_TARGET` and the
  corresponding variables in `.env` (see `.env.example`).

Send yourself a test page from the DAPNET web interface (hampager.de) to your
own callsign and watch it arrive.

## Configuration

All configuration is via environment variables (see `.env.example` for the
annotated full list).

| Variable | Default | Meaning |
| --- | --- | --- |
| `DAPNET_URL` | `http://www.hampager.de:8080` | DAPNET core REST API base URL |
| `DAPNET_USERNAME` / `DAPNET_PASSWORD` | — | Your DAPNET account (required) |
| `DAPNET_POLL_INTERVAL` | `60` | Poll interval in seconds |
| `DAPNET_TIMEOUT` | `15` | HTTP timeout in seconds |
| `WATCH_CALLSIGNS` | — | Comma-separated callsigns to forward pages for |
| `WATCH_RUBRICS` | — | Comma-separated rubric names to forward news for |
| `WATCH_ALL` | `false` | Forward every call on the network |
| `INITIAL_BACKLOG` | `false` | Also push calls that already exist on first start |
| `OVERLAP_SECONDS` | `300` | Re-check window behind the watermark (clock skew, retries) |
| `STATE_FILE` | `/data/state.json` | Dedupe state file (put it on a volume) |
| `PUSH_TARGET` | `ntfy` | `ntfy`, `gotify`, `pushover`, `telegram` or `webhook` |
| `PUSH_PRIORITY` | `3` | Default priority 1–5 (emergency calls always use 5) |
| `NTFY_URL` / `NTFY_TOPIC` / `NTFY_TOKEN` | `https://ntfy.sh` | ntfy target |
| `GOTIFY_URL` / `GOTIFY_TOKEN` | — | Gotify target |
| `PUSHOVER_TOKEN` / `PUSHOVER_USER` | — | Pushover target |
| `TELEGRAM_TOKEN` / `TELEGRAM_CHAT_ID` | — | Telegram target |
| `WEBHOOK_URL` (+ optional `WEBHOOK_HEADER_NAME`/`VALUE`) | — | Generic JSON webhook target |
| `LOG_LEVEL` | `INFO` | Log verbosity |

At least one of `WATCH_CALLSIGNS`, `WATCH_RUBRICS`, `WATCH_ALL=true` is required.
Callsign and rubric matching is case-insensitive.

### Webhook payload

`PUSH_TARGET=webhook` POSTs JSON to `WEBHOOK_URL`:

```json
{
  "title": "DAPNET → DL1ABC",
  "message": "meet at 18:00",
  "footer": "from dl0xyz · 2024-05-01 12:00 UTC",
  "priority": 3,
  "tags": [],
  "extra": {
    "kind": "call",
    "from": "dl0xyz",
    "timestamp": "2024-05-01T12:00:00+00:00",
    "emergency": false,
    "recipients": ["dl1abc"],
    "matched": ["dl1abc"],
    "transmitter_groups": ["dl-all"]
  }
}
```

Rubric news uses `"kind": "news"` with `rubric` and `number` in `extra`.

## Running without Docker

Python 3.11+ is enough; there are no third-party dependencies:

```bash
export $(grep -v '^#' .env | xargs)
STATE_FILE=./state.json python3 -m dapnet_pusher
```

## Development

```bash
python3 -m unittest discover -v   # 61 tests, incl. end-to-end against fake servers
docker build -t dapnet-pusher .
```

The test suite covers config parsing, timestamp formats (ISO-8601 and the core's
legacy `Jul 30, 2015 10:57:45 AM` format), call/news normalization, filtering,
dedupe and watermark logic, state persistence, all five push targets, and a full
end-to-end run against a fake DAPNET core and a fake push receiver on loopback.

## Security notes

- The public DAPNET core only offers plain HTTP on port 8080, so your DAPNET
  password travels base64-encoded (i.e. effectively cleartext) to the core —
  the same as the official web frontend and tools do. Only run this bridge on
  networks you trust, or put it behind a VPN/tunnel to the core.
- Keep `.env` out of git (it is in `.gitignore`) and do not commit real
  credentials. The bridge never logs your password.
- The bridge makes outbound HTTPS/HTTP calls only; it opens no listening ports.

## Notes and limitations

- One-way bridge: DAPNET → push. Sending pages *into* DAPNET is not implemented
  (the core's `POST /calls` would allow it — open an issue if you want that).
- One push target per container. Want several (e.g. ntfy + Telegram)? Run a
  second container with a different `.env` and `STATE_FILE`.
- `GET /calls` returns all recent calls network-wide (up to ~24 h of history);
  filtering happens locally. On very busy days the first poll response can be
  large — raise `DAPNET_POLL_INTERVAL` if that concerns you.
- This project is not affiliated with the DAPNET project. DAPNET is a
  Decentralized Amateur Paging Network operated by radio amateurs.
