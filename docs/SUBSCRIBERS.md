# Subscribers — configuration and coding guide

In **transmitter mode** the bridge receives every call routed to its
transmitter's groups/timeslots (all RICs of the zone) and fans each message
out to the **subscribers** whose allowlist matches. This document covers how
to configure subscribers, how to write a receiver (e.g. an ESP32 dot-matrix),
and how to add a new push target to the bridge itself.

For deployment basics see [DEPLOYMENT.md](DEPLOYMENT.md).

## Routing model

For each received POCSAG message `(RIC, function, text)`:

1. Every subscriber whose `rics` allowlist contains the RIC **and** whose
   `functions` allowlist (if set) contains the function bit gets a push via
   **their own** push target.
2. Dedupe is **per subscriber**: the fingerprint is
   `(subscriber name, RIC, function, text)`, suppressed for
   `DEDUPE_WINDOW_SECONDS` (default 600 s). Two subscribers with the same RIC
   each get their own copy; the same message re-sent within the window is
   suppressed for each of them independently.
3. Pushes are attempted `PUSH_RETRIES` times (default 3) with linear backoff
   (`PUSH_RETRY_BACKOFF` × attempt). The message was already acknowledged at
   protocol level, so after the last failed attempt it is dropped and logged.
4. State is persisted to `STATE_FILE`, so restarts don't re-notify.

A subscriber **without** `rics` receives **all** RICs (device-side filtering).
A subscriber with `"rics": []` receives **nothing** (empty set matches no
RIC) — use `null` or omit the key for "all".

> **Privacy rule of thumb:** only give a subscriber the RICs its owner owns or
> is authorized to receive. On RF everyone hears everything because of the
> medium; over push you choose, so choose narrowly.

## Configuring subscribers

Three ways, in increasing flexibility:

### 1. Default subscriber (env only)

No `SUBSCRIBERS` set → one implicit subscriber named `default`, built from
`PUSH_TARGET` + the usual target env vars, filtered by `WATCH_RICS`
(comma-separated, decimal or `0x`-hex; empty = all RICs):

```ini
DAPNET_MODE=transmitter
TRANSMITTER_HOST=dapnet.example.org
TRANSMITTER_CALLSIGN=dl1abc-tx
TRANSMITTER_AUTHKEY=YourAuthKey123
WATCH_RICS=1004,4520
PUSH_TARGET=ntfy
NTFY_TOPIC=my-dapnet-pages
```

### 2. `SUBSCRIBERS` env var (JSON array)

```ini
SUBSCRIBERS=[{"name":"alice","rics":[1004],"push":{"target":"ntfy","ntfy_topic":"alice-pages"}}]
```

Mind shell quoting — single quotes around the whole value in `.env` are not
needed (compose passes env_file values literally), but avoid double quotes
inside unless escaped.

### 3. `SUBSCRIBERS_FILE` (recommended for more than a few subscribers)

```ini
SUBSCRIBERS_FILE=/data/subscribers.json
```

```yaml
# docker-compose.yml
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

The file is re-read only at container start — restart after edits.

## Schema reference

```json
[
  {
    "name": "alice",              // optional, defaults to "subscriber-<n>"; used in logs and dedupe
    "rics": [1004, 4520],         // optional; decimal integers 1..2097151 (21-bit). Omit/null = ALL RICs. [] = none.
    "functions": [3],             // optional; POCSAG function bits 0..3. Omit/null = all functions.
    "push": {                     // required; one push target per subscriber
      "target": "ntfy",           // ntfy | gotify | pushover | telegram | webhook (default ntfy)
      "priority": 4,              // optional 1..5, default PUSH_PRIORITY (3)
      ...target-specific keys (below)
    }
  }
]
```

`push` keys mirror the env var names in **lowercase**. Target-specific keys:

| Target | Required keys | Optional keys | Example |
| --- | --- | --- | --- |
| `ntfy` | `ntfy_topic` | `ntfy_url` (default `https://ntfy.sh`), `ntfy_token` | `{"target":"ntfy","ntfy_topic":"alice-pages","ntfy_url":"https://ntfy.example.com","ntfy_token":"tk_..."}` |
| `gotify` | `gotify_url`, `gotify_token` | — | `{"target":"gotify","gotify_url":"https://gotify.example.com","gotify_token":"A1b2C3"}` |
| `pushover` | `pushover_token`, `pushover_user` | `pushover_url` | `{"target":"pushover","pushover_token":"app-token","pushover_user":"user-key"}` |
| `telegram` | `telegram_token`, `telegram_chat_id` | `telegram_url` | `{"target":"telegram","telegram_token":"123:abc","telegram_chat_id":"42"}` |
| `webhook` | `webhook_url` | `webhook_header_name`, `webhook_header_value` | `{"target":"webhook","webhook_url":"http://192.168.1.50:8080/page","webhook_header_name":"X-Api-Key","webhook_header_value":"secret"}` |

Validation happens at startup: unknown targets, missing required keys, RICs
outside 1..2097151, or function bits outside 0..3 all abort with a clear
`configuration error: ...` message listing every problem.

## Worked examples

### One person, own RICs, phone push

```json
[
  {"name": "me", "rics": [1004, 4520],
   "push": {"target": "ntfy", "ntfy_topic": "my-long-random-topic", "priority": 4}}
]
```

### Club shack: each member only their own pages + a shared display

```json
[
  {"name": "alice", "rics": [1004], "push": {"target": "ntfy", "ntfy_topic": "alice-dapnet"}},
  {"name": "bob",   "rics": [2001], "push": {"target": "telegram", "telegram_token": "...", "telegram_chat_id": "..."}},
  {"name": "shack-display", "rics": [1004, 2001],
   "push": {"target": "webhook", "webhook_url": "http://192.168.1.50:8080/page"}}
]
```

The display subscriber lists the club's RICs explicitly — it does **not** get
the whole zone feed. If you deliberately want the display to show everything
(and everyone consents), omit `rics` on that subscriber.

### Rubric/news-style traffic on function bit 3 only

```json
[
  {"name": "wx", "rics": [9], "functions": [3],
   "push": {"target": "ntfy", "ntfy_topic": "dapnet-wx"}}
]
```

### Self-hosted ntfy with an access token

```json
[
  {"name": "me", "rics": [1004],
   "push": {"target": "ntfy", "ntfy_url": "https://ntfy.home.example",
            "ntfy_topic": "dapnet", "ntfy_token": "tk_xxxx"}}
]
```

## Self-service registration (management API)

Static configuration (above) means the operator edits files and restarts.
Alternatively, enable the **management API** with `API_KEY` and let subscribers
enroll themselves and maintain their own RIC watch lists at runtime:

```ini
DAPNET_MODE=transmitter
API_KEY=a-long-random-operator-secret
API_HOST=127.0.0.1        # 0.0.0.0 + compose ports: mapping for LAN access
API_PORT=8080
SUBSCRIBERS_STATE_FILE=/data/subscribers.runtime.json   # optional; default <STATE_FILE dir>/subscribers.runtime.json
```

**Flow:** the operator shares `API_KEY` with trusted people (it is the
enrollment key). A new subscriber POSTs its name, RIC watch list and push
target; the bridge creates the subscription, persists it, and returns a
**personal `auth_key`** (shown only once, stored as a SHA-256 hash). From then
on the subscriber reads/updates/deletes **its own** entry with that key — no
operator involvement, no restart. Static `SUBSCRIBERS` entries remain
operator-managed and are read-only through the API (`409` on write attempts).

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `GET /health` | none | `{"status":"ok","mode":"transmitter"}` |
| `GET /subscribers` | operator key | list all subscribers (`managed`: `static` or `api`) |
| `POST /subscribers` | operator key | enroll: body `{"name","rics","functions","push","priority","auth_key"?}` → `201` with subscriber + personal `auth_key` |
| `GET /subscribers/{name}` | operator key or own `auth_key` | read one watch list |
| `PUT /subscribers/{name}` | operator key or own `auth_key` | partial update: any of `rics`, `functions`, `push`, `priority` |
| `DELETE /subscribers/{name}` | operator key or own `auth_key` | remove the subscription |

Auth header: `X-API-Key: <key>` or `Authorization: Bearer <key>`. Errors are
JSON `{"error": "..."}` with status 400 (validation), 401 (no key), 403 (wrong
key), 404 (unknown subscriber), 409 (duplicate name / static entry).

### curl examples

```bash
# 1) enroll (uses the operator API_KEY):
curl -s -X POST http://127.0.0.1:8080/subscribers \
  -H 'X-API-Key: a-long-random-operator-secret' \
  -H 'Content-Type: application/json' \
  -d '{"name":"alice","rics":[1004,4520],"push":{"target":"ntfy","ntfy_topic":"alice-dapnet"}}'
# → {"subscriber": {...}, "auth_key": "xK9...", "note": "store this auth_key; it is shown only once"}

# 2) alice checks her own watch list with her personal key:
curl -s http://127.0.0.1:8080/subscribers/alice -H 'X-API-Key: xK9...'

# 3) alice adds a RIC (partial update — omitted fields keep their values):
curl -s -X PUT http://127.0.0.1:8080/subscribers/alice \
  -H 'X-API-Key: xK9...' -H 'Content-Type: application/json' \
  -d '{"rics":[1004,4520,2001]}'

# 4) alice moves to a different push target:
curl -s -X PUT http://127.0.0.1:8080/subscribers/alice \
  -H 'X-API-Key: xK9...' -H 'Content-Type: application/json' \
  -d '{"push":{"target":"webhook","webhook_url":"http://192.168.1.50:8080/page"}}'

# 5) alice removes herself:
curl -s -X DELETE http://127.0.0.1:8080/subscribers/alice -H 'X-API-Key: xK9...'
```

Validation is identical to static config: RICs 1..2097151, function bits 0..3,
known push target with its required keys, priority 1..5, name matching
`[A-Za-z0-9_.-]{1,64}`. New routing takes effect immediately (the bridge
thread and the API thread share the registry under a lock).

**Persistence & security:** API-created subscribers are written atomically to
`SUBSCRIBERS_STATE_FILE` on every change and reloaded at startup (auth keys
stored as SHA-256 hashes, never plaintext). The file also contains push
targets, which may embed tokens — treat it like `.env` (`chmod 600`). The API
binds to `127.0.0.1` by default; exposing it on the LAN (`API_HOST=0.0.0.0`
plus a compose `ports:` mapping) is fine on a trusted home network, but use a
strong `API_KEY` and put a TLS reverse proxy in front if it ever leaves the
LAN. The API only exists in transmitter mode; setting `API_KEY` in rest mode
is a configuration error. If the API port is already in use, the bridge logs
the error and continues without the API.

### Web UI

The same port serves a mini web UI at `http://<host>:<port>/` — no separate
install. Sign in with the operator `API_KEY` (full view: status, all
subscribers, enroll/edit/delete, test push) or with your personal `auth_key`
plus your subscriber name (own watch list only). The key is held in
`sessionStorage` (cleared when the tab closes) and sent as the `X-API-Key`
header on each request. Subscriber-chosen `auth_key`s must be at least 16
characters; omitting `auth_key` at enrollment auto-generates a 32-character
one. See [DEPLOYMENT.md](DEPLOYMENT.md#exposing-the-management-api--web-ui-safely-temporary-internet-access)
before exposing the UI beyond localhost — it lists the built-in guardrails
(key length rules, remote-binding interlock, rate limiting, security headers,
CSP) and the recommended exposure methods (VPN first, TLS always).

## Writing a receiver (ESP32 dot-matrix and friends)

The `webhook` target POSTs one JSON object per message to your URL:

```json
{
  "title": "DAPNET → RIC 1004 (func 3)",
  "message": "meet at 18:00",
  "footer": "RIC 1004 · function 3 · 2026-12-21 14:55:39 UTC",
  "priority": 3,
  "tags": [],
  "extra": {"kind": "pocsag", "ric": 1004, "function": 3, "speed": 1,
            "numeric": false, "seq": 0, "received_at": "...", "subscriber": "shack-display"}
}
```

Your receiver only needs to read `message` (and optionally `extra.ric` /
`title`). Respond with any 2xx status; anything else counts as a failed push
and is retried.

### Testable receiver on a Pi (Python, stdlib only)

```python
# receiver.py — POST /page prints the page; run: python3 receiver.py 8080
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, sys

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        page = json.loads(body or b"{}")
        print(f"[{page.get('extra', {}).get('ric')}] {page.get('message')}", flush=True)
        self.send_response(200); self.send_header("Content-Length", "2")
        self.end_headers(); self.wfile.write(b"{}")
    def log_message(self, *args): pass

HTTPServer(("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 8080), Handler).serve_forever()
```

Point a subscriber at `http://<pi-ip>:8080/page` and watch pages arrive.

### ESP32 + MAX7219 dot-matrix (Arduino sketch template)

Untested template — adapt pins and display library to your wiring
(`MD_Parola`/`MD_MAX72XX` shown; `LedControl` works the same way). The
ESP32 runs a small HTTP server on the LAN; the bridge POSTs to it.

```cpp
#include <WiFi.h>
#include <WebServer.h>
#include <MD_Parola.h>
#include <MD_MAX72XX.h>
#include <ArduinoJson.h>

const char* SSID     = "your-lan";
const char* PASSWORD = "your-lan-password";

#define HARDWARE_TYPE MD_MAX72XX::FC16_HW
#define MAX_DEVICES 4                      // 4 x 8x8 matrices = 32x8 display
#define CS_PIN 5
MD_Parola display(HARDWARE_TYPE, CS_PIN, MAX_DEVICES);
WebServer server(80);

void handlePage() {
  if (server.method() != HTTP_POST) { server.send(405, "text/plain", "POST only"); return; }
  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain"))) { server.send(400, "text/plain", "bad json"); return; }
  String text = doc["message"] | "";
  long ric    = doc["extra"]["ric"] | 0;
  Serial.printf("RIC %ld: %s\n", ric, text.c_str());
  display.displayText(text.c_str(), PA_LEFT, 60, 0, PA_SCROLL_LEFT, PA_SCROLL_LEFT);
  server.send(200, "application/json", "{}");
}

void setup() {
  Serial.begin(115200);
  display.begin();
  display.setIntensity(4);
  display.displayClear();
  WiFi.begin(SSID, PASSWORD);
  while (WiFi.status() != WL_CONNECTED) delay(250);
  server.on("/page", handlePage);
  server.begin();
  display.displayText("DAPNET ready", PA_CENTER, 0, 0, PA_PRINT, PA_NO_EFFECT);
}

void loop() {
  server.handleClient();
  if (display.displayAnimate()) display.displayReset();   // scroll finished
}
```

Install `MD_Parola` + `MD_MAX72XX` and `ArduinoJson` via the Arduino library
manager. Subscriber config: `{"name":"display","rics":[1004,4520],"push":{"target":"webhook","webhook_url":"http://<esp32-ip>/page"}}`.

**Power notes:** an always-on WiFi + HTTP server keeps the ESP32 awake
(≡ tens of mA); the display backlight/current usually dominates anyway. For
battery operation, prefer deep sleep + periodic polling of a retained message
(MQTT or a small "latest page" endpoint on the Pi) over a persistent push
connection — and let the bridge, not the ESP32, hold the DAPNET link.

## Coding a new push target in the bridge

Subscribers are just `(allowlist, notifier)` pairs; adding a target means
adding one notifier class. Steps:

1. **`dapnet_pusher/notify.py`** — add a class with `send(self, notification: Notification)`
   that raises `NotifyError` on failure, following the existing
   `NtfyTarget`/`WebhookTarget` patterns (use the shared `_post`/`_post_json`
   helpers; accept `opener` for tests):
   ```python
   class MqttTarget:
       def __init__(self, host, port, topic, timeout=15.0, opener=None): ...
       def send(self, notification): ...   # publish notification.body() to topic
   ```
2. **Register it** in `notifier_from_mapping()` (same file) and add its
   required keys to `PUSH_REQUIRED` in **`dapnet_pusher/config.py`** (plus env
   vars on `Config` if you want env-based configuration too).
3. **Test it** in `tests/test_notify.py` with `FakeOpener` — assert URL,
   headers and payload, and that HTTP 500 raises `NotifyError`.
4. Update `.env.example`, `README.md` and this file.

`Notification` fields available to targets: `title`, `message`, `footer`,
`priority` (1–5), `tags`, `extra` (full message metadata), and `body()`
(message + footer). Map priority per target as the existing targets do
(ntfy 1–5 direct, Gotify ×2 clamped to 0–10, Pushover −1/0/1).

MQTT is the most requested addition for ESP32 use — contributions welcome.
