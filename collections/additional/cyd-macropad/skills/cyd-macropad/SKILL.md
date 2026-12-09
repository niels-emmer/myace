---
name: CYD Macropad
description: Drive a CYD (ESP32 "Cheap Yellow Display") desk touchscreen over its REST/MCP API — show dashboards, push alerts and progress, ask the human yes/no or up-to-4-choice questions with answer buttons, read taps, run Home Assistant controls, and configure the device. Offline-safe, timeout-aware patterns for use during live agent sessions.
version: "1.0.0"
priority: 50
compatibility: [opencode, claude-code, cursor, codex-cli, windsurf, aider, cline, continue-dev, goose, amazon-q, copilot-cli, pi-dev]
tags: [cyd-macropad, interaction, approval, touchscreen, mcp, rest, home-assistant, status]
---
## Purpose

The CYD is a small touchscreen on the user's desk that runs its own HTTP
server. An agent draws a declarative screen, a person taps, and the answer
comes back — in the same call for a question. It is a second, always-visible
channel beside the chat: good for approving an action, choosing between
options, watching a long task, and hands-on controls.

The device **is** the server: there is no daemon, no account, and no runtime
you have to keep alive. **MCP Streamable HTTP** at `POST /mcp` exposes the 20
tools; a **REST mirror** at `/api/*` mirrors them — all but `help` — and adds a
couple of script-only conveniences (`/api/alert` to list active alerts,
`/api/events/wait` to block for the next tap). Both use one bearer token.
Prefer the REST mirror from a shell or script (see [Connecting](#connecting)).
Everything a screen needs lives in one document —
a title, a theme and up to 8 typed rows. You never write pixels, colours or
coordinates.

## Connecting

Ask the user for the device URL and token once, or read them from the
environment. Never hardcode them into a pack, a script, or a screen.

```sh
export CYD_URL="http://<device-ip>"        # e.g. http://192.168.1.50
export CYD_TOKEN="<device-token>"         # a 16-64 char bearer token; keep it secret
```

The device prints `joined "<ssid>" ip=<ip> http://<ip>/mcp` at boot, and its
DHCP hostname is usually `cyd4agents`. Discovery needs no token:

```sh
curl -s "$CYD_URL/.well-known/mcp.json"     # name, mcp path, protocol, tool count
curl -s "$CYD_URL/health"                   # {"ok":true,"uptime":1234} — liveness only
```

A tiny shell wrapper makes every call below one line. It uses `curl -d` (a
measurable body, so it never triggers the device's `501` on chunked
requests) and prints the HTTP status so failures are visible:

```sh
cyd() {  # cyd METHOD /path [json-body]
  local method=$1 path=$2 data=${3:-}
  if [ -n "$data" ]; then
    curl -sS -m 30 -X "$method" "$CYD_URL$path" \
      -H "Authorization: Bearer $CYD_TOKEN" -H 'Content-Type: application/json' \
      -d "$data" -w '\nHTTP %{http_code}\n'
  else
    curl -sS -m 30 -X "$method" "$CYD_URL$path" \
      -H "Authorization: Bearer $CYD_TOKEN" -w '\nHTTP %{http_code}\n'
  fi
}
```

**MCP clients.** For a harness that speaks Streamable HTTP, point it at
`$CYD_URL/mcp` with the bearer header. Claude Code:
`claude mcp add --transport http cyd4agents $CYD_URL/mcp --header "Authorization: Bearer $CYD_TOKEN"`.
OpenCode (`opencode.json`):

```json
{"mcp": {"cyd4agents": {"type": "remote", "url": "http://<device-ip>/mcp",
  "headers": {"Authorization": "Bearer <device-token>"}, "enabled": true}}}
```

A stdio-only or HTTPS-only client can bridge with
`npx -y mcp-remote $CYD_URL/mcp --header "Authorization: Bearer $CYD_TOKEN"`.
`GET /mcp` is `405` by design: there is no SSE stream.

## Availability and offline behaviour

Treat the device as **optional infrastructure**. Before the first call of a
session, probe it with a short timeout; cache the answer for the session:

```sh
curl -sS -m 3 "$CYD_URL/health" >/dev/null && echo up || echo down
```

- If it is down, do not retry in a loop and do not block the task — fall back
  to asking in chat. Say once that the panel is unreachable.
- `503` from a call means "busy or not ready" (another blocking wait is in
  flight, Home Assistant is unconfigured/unreachable, or a transient OOM
  guard). Read the `{"error": ...}` body and decide; don't retry blindly.
- `401` means the token is wrong or missing. Stop and ask for the right token;
  do not guess.
- A device on a different network, asleep, or powered off is the normal case —
  the feature must never be the only path to an answer.

## When to use the device (and when not to)

Use it when it genuinely helps the human:

- **A blocking decision or approval** — a yes/no, a "pick one of up to four",
  or a plan/scope fork, especially when the human is away from the keyboard.
- **Progress on a long task** — a message card that updates in place, or a
  `presence` line ("build · testing…"), so the desk shows what is happening.
- **Something that needs their hands** — run a scene, toggle a light, set a
  thermostat, or offer a couple of physical buttons.
- **An ambient status** they asked to keep visible (a dashboard).

Do **not** use it to:

- repeat a question the chat is already showing, or ask something you can
  resolve yourself;
- spam alerts or replace a dashboard the user is using without reason;
- carry secrets or personal data (see [Safety](#safety)), or stand in for a
  real authorization boundary;
- gate a task on a device that may be off — always keep a chat fallback.

## Ask a question and get the tap

This is the headline interaction. `POST /api/ask` shows a modal with 1–4
options and blocks until a tap or the per-call window (default 25 s). The
answer returns in the same response.

```sh
cyd POST /api/ask '{"agent":"Claude","question":"Deploy to production?","options":[{"id":"yes","label":"Yes","tone":"ok"},{"id":"no","label":"No","tone":"err"}]}'
# {"promptId":7,"option":"yes"}
```

Rules and edge cases that keep it reliable:

- **Timeout is not an error.** `{"promptId":7,"timeout":true}` means nobody
  tapped yet. The prompt is held for a **~10 s grace**; keep waiting with
  `POST /api/ask/{id}/wait` (`{"timeoutMs":10000}`) inside that window. A
  prompt is auto-cancelled after **5 minutes**.
- **One waiter at a time.** A second `ask`/`wait` is refused with `503`.
  Serialise asks; never run two concurrently.
- `{"promptId":7,"replaced":true}` means a newer `ask` replaced yours (only
  when no call was waiting). Don't re-issue `ask` blindly on timeout — that
  replaces the pending prompt.
- To stop waiting, `DELETE /api/ask/{id}` (`cancel_prompt`), then fall back to
  chat and say the panel did not answer.
- Keep the client timeout **≥ 30 s** for `ask`, because the call can block 25 s.
- Set `agent` so the person sees who is asking. Add `"urgent":true` to escalate
  the LED/backlight for something time-critical.

A durable wait loop for a human who may take a while (also survives a device
that briefly drops a single call):

```sh
resp=$(cyd POST /api/ask '{"agent":"Claude","question":"Run the migration?","options":[{"id":"yes","label":"Run","tone":"ok"},{"id":"no","label":"Cancel","tone":"muted"}]}')
# parse promptId/option from $resp; if timeout, keep calling:
#   cyd POST /api/ask/<id>/wait '{"timeoutMs":10000}'
# until an option arrives (within the 5-minute prompt life), then move on.
```

For approvals that might sit for a long time, prefer the **persistent
action-button** pattern in [Approvals via action buttons](#approvals-via-action-buttons):
it has no 25 s cap.

## Approvals via action buttons (persistent)

When a decision may wait for minutes, draw buttons as `action` rows whose tap
emits an event, then poll the event ring while you do other work. There is no
blocking call and no expiry.

```sh
cyd POST /api/screen '{"title":"Approval","rows":[
  {"id":"q","type":"message","sender":"Claude","text":"Apply DB migration 0042 to production?"},
  {"id":"approve","type":"action","label":"Approve","action":{"kind":"event","event":"reply","data":"approve"}},
  {"id":"deny","type":"action","label":"Deny","action":{"kind":"event","event":"reply","data":"deny"}}
]}'
# later, read taps since the last cursor:
cyd GET "/api/events?after=0"
# {"events":[{"seq":41,"ts":912340,"row":"approve","kind":"tap","data":"approve"}],"nextSeq":42,"dropped":0}
```

Match on the event's **`row`** id (`approve`/`deny`), not on ordering. Keep the
`after` cursor between polls; the ring holds 16 events and `dropped` tells you
if you fell behind. This is also the right pattern for a small control panel
(scene buttons, toggles) that stays up while a task runs.

## Keep the desk informed (alerts, presence, messages)

- **Alert banner** — grabs attention; sticky until dismissed, or auto-dismiss
  after a timeout (1–60 s).
  ```sh
  cyd POST /api/alert '{"agent":"Claude","title":"Build failed","body":"Check the log","tone":"err","sticky":true}'
  # {"id":3}
  cyd DELETE /api/alert/3
  ```
- **Presence** — a status-strip line like "Claude · thinking…"; `idle` clears
  it, and it self-clears after ~60 s without a keepalive.
  ```sh
  cyd POST /api/presence '{"agent":"Claude","state":"thinking","detail":"running tests"}'
  ```
- **Message card** — a chat-like row you can update in place with no rebuild:
  ```sh
  cyd POST /api/screen '{"title":"Task","rows":[{"id":"note","type":"message","sender":"Claude","text":"Step 1 of 4…"}]}'
  cyd PATCH /api/screen/row/note '{"value":"Step 2 of 4 — tests pass"}'
  ```
  `row_update`'s `value` is capped at **24 chars** even on a `message` row, so
  keep patched text short; for longer text, re-`set` the row with `screen_edit`
  (or `screen_set`), whose `text` allows up to 120.

`tone` is `ok` (green), `warn` (amber), `err` (red) or `muted` (grey).

## Screens: the document model

A screen is `{title?, theme?, rows[]}` with at most **8** rows. `theme` is
`slate` (dark, default), `paper` (light) or `contrast` (large type). You cannot
set colours or coordinates — only typed rows.

```json
{"title":"Office","theme":"slate","rows":[
  {"id":"out","type":"status","label":"Outside","value":"3.8","unit":"°C","tone":"ok"},
  {"id":"lamp","type":"entity","label":"Desk lamp","entity":"light.office_desk"},
  {"id":"vol","type":"entity","label":"Volume","entity":"number.office_volume","min":0,"max":100,"step":5}
]}
```

Row types, in one line each. For the live table, call the device's MCP `help`
tool with `{"section":"rows"}` (there is no REST mirror of `help`):

- **`status`** — a label/value line with a tone dot. With `entity`, the poller
  keeps the value current from the entity state. A tap emits an event.
- **`action`** — a button. `action` kinds: `ha` service, `ha_scene`, or
  `event` (emits into the ring); a tap runs it and emits an event.
- **`toggle`** — an on/off switch bound to an `entity`; calls
  `homeassistant.toggle` (or `service`).
- **`stepper`** — `−`/`+` clamps a value to `min..max` by `step` and calls a
  service with `{field: value}`.
- **`divider`** — a separator (no `id`, nothing to tap).
- **`climate`** — a thermostat row; tapping opens the on-device sheet and
  Apply calls `climate.set_temperature`.
- **`multi_status`** — up to 3 polled cells (`{label,value?,entity?,attr?,unit?,tone?}`);
  2–3 reads best.
- **`scene_bar`** — up to 4 scene buttons (scene entities); a tap runs
  `scene.turn_on`.
- **`entity`** — a generic Home Assistant control whose tap opens the right
  sheet (light/switch/fan, cover, lock, media_player, vacuum, scene, select,
  number). `climate` keeps its own row.
- **`message`** — a two-line card; `row_update` replaces its text in place.

Three ways to change a screen, cheapest first:

1. **`row_update`** — `PATCH /api/screen/row/{id}` with
   `{value?, on?, tone?, label?}`. Patches one row in place; no rebuild, no
   flicker. Use it for changing numbers, status and message text.
2. **`screen_edit`** — `POST /api/screen/edit` with
   `{title?, theme?, clear?, set?: [row], delete?: [id]}`. Inserts/replaces
   rows by id (max 8) or deletes them; apply order is clear → delete → set →
   title/theme. A no-op change returns `{"changed":false}` and does not bump
   the revision.
3. **`screen_set`** — `POST /api/screen` with the whole document. Replaces
   everything. Prefer only when building a fresh screen; it clobbers what was
   there.

Limits that matter in practice: title ≤ 32 chars, label ≤ 24, value ≤ 24,
unit ≤ 9, entity id ≤ 63, row id `^[a-z0-9][a-z0-9-]{0,31}$` and unique,
screen document ≤ 3072 bytes, request body ≤ 4096 bytes. Anything over a limit
is `400` and nothing is applied.

## Reading taps and events

Every tap, toggle, step, answer and cancellation lands in a RAM ring (16
entries, lost on reboot). Follow it with a cursor:

```sh
cyd GET "/api/events?after=0"     # first read
cyd GET "/api/events?after=42"    # then pass the last nextSeq
```

The event key is **`row`** (the row id), `kind` is one of `tap`, `step`,
`toggle`, `answer`, `cancelled`, `replaced`, `user_call`, and `dropped` > 0
means you fell behind the 16-entry ring.

## Home Assistant (when the device is paired with it)

The device polls and controls Home Assistant directly; bound rows stay live
even with no agent attached.

```sh
cyd GET  /api/ha/entities?domain=light              # discover real entity ids
cyd GET  /api/ha/states?entity=sensor.living_temp   # read one entity
cyd POST /api/ha/call '{"domain":"light","service":"toggle","entity_id":"light.kitchen"}'
cyd GET  /api/scenes                                # list scenes
```

Use `ha_entities`/`ha_scenes` to find real ids before building `entity` or
`scene_bar` rows instead of guessing. A failed poll or call is reported, and
bound rows show `-` until the next successful read.

## Configure the device (only when the human asks)

These change persistent device state; do them only on request, and state the
effect.

- **Backlight** — `cyd POST /api/brightness '{"percent":40}'` (0–100, persisted
  across reboot).
- **Theme** — set `theme` in a `screen_set`/`screen_edit` (persisted with the
  screen).
- **Home Assistant endpoint** — `GET /api/ha/config` reports
  `{url,configured,hasToken}`; `POST /api/ha/config '{"url":"http://…:8123","token":"…"}'`
  stores it. The HA token is **write-only** — never returned, echoed or logged
  — and changing the URL while a token is stored requires the token in the
  same call (a stored token is never forwarded to a new host).
- **Status** — `cyd GET /api/device` gives firmware, IP, hostname, SSID,
  uptime, free heap, WiFi/HA state, screen revision and any pending prompt.

## Errors and reliability

- **`400`** — invalid JSON, a value over a limit, an unknown field/enum. Read
  the `{"error": …}` message (it names the field); nothing was applied.
- **`401`** — wrong/missing bearer token. Stop; get the right token.
- **`405`** on `GET /mcp` — there is no SSE stream; POST to `/mcp` instead.
- **`503`** — busy (another blocking wait), HA not configured/unreachable, or
  a transient memory guard. Not a reason to retry a tight loop.
- **Chunked bodies are refused (`501`).** A body must carry `Content-Length`.
  `curl -d '<string>'` does; a client that switches to chunked above ~975 bytes
  cannot post a whole screen — use `screen_edit` with one small row at a time.
- **Idempotent writes.** Posting the same screen twice is a no-op (the revision
  does not move), so a retry after a dropped response is safe.
- **Concurrency.** One screen and one question at a time; last writer wins for
  the screen, and a new `ask` replaces a pending one that no call is waiting
  on. Don't run two blocking waits.

## Safety

- **The token is a credential.** Keep it in the `Authorization` header or an
  environment variable; never in a URL, a screen row, a log, a commit, or a
  chat message.
- **The panel is a shared physical surface.** Anything you draw is readable by
  anyone at the desk and stored in the device's flash — no secrets, credentials
  or personal data. Summarise the reason for an approval, not the sensitive
  value.
- **A tap is not authentication.** The device has one bearer token and no
  per-user identity, so a tap is "whoever is at the desk". That is fine for a
  personal desk and for workflow approvals; it is not an authorization boundary
  for a multi-user or remote system. Keep the chat confirmation for anything
  that must be attributable.
- **LAN only, plain HTTP.** The device has no TLS and no PSRAM to spare. Never
  expose it to the internet, port-forward it, or tunnel it.

## Quick reference

| Need | Call |
|---|---|
| Is it up? | `GET /health` (public) |
| Who am I talking to? | `GET /api/device` |
| Ask yes/no or 1–4 choices | `POST /api/ask` → maybe `POST /api/ask/{id}/wait` |
| Stop waiting | `DELETE /api/ask/{id}` |
| Persistent buttons + poll taps | `POST /api/screen` (action rows) + `GET /api/events?after=` |
| Alert banner | `POST /api/alert` / `DELETE /api/alert/{id}` |
| Presence line | `POST /api/presence` |
| Replace / edit / patch the screen | `POST /api/screen` / `POST /api/screen/edit` / `PATCH /api/screen/row/{id}` |
| Change brightness | `POST /api/brightness` |
| Home Assistant | `GET /api/ha/entities`, `GET /api/ha/states`, `POST /api/ha/call`, `GET /api/scenes` |

The full wire contract (every tool, argument and limit) ships with the device
at `docs/MCP-API.md` in
[`niels-emmer/cyd4agents`](https://github.com/niels-emmer/cyd4agents); ask the
device itself with the MCP `help` tool when unsure what it can draw.
