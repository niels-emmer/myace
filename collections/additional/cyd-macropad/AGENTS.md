# CYD Macropad

## Reach For The CYD When A Human Must Decide

<!-- myace: priority=70 tags=cyd-macropad,interaction,approval -->

The CYD is a desk-side touchscreen the agent can drive. Use it when a real
decision is blocking progress and the human is not typing in the chat — a
yes/no approval, a "pick one of up to four" choice, or a plan/scope fork. An
`ask` puts the question on the panel with answer buttons and returns the tap
to the same call; a persistent action-button screen covers approvals that may
take minutes. Do not use it for trivia, for anything you can resolve yourself,
or to repeat a question the chat is already showing. Show it as a convenience,
never as the only way to answer: if the device is offline, ask in chat.

## Prefer The REST Mirror For Scripted Calls

<!-- myace: priority=50 tags=cyd-macropad,rest,mcp -->

The device exposes 20 tools over MCP (`POST /mcp`); a thin REST mirror
(`/api/*`) mirrors them — all but `help` — and adds a couple of script-only
routes (`/api/alert` to list active alerts, `/api/events/wait` to block for the
next tap). From a shell, a script, or any tool-calling loop, the REST mirror is
the safer default: `curl -d '<json>'` sends `Content-Length`, while
the embedded HTTP server rejects `Transfer-Encoding: chunked` with `501`, and
some clients switch to chunked above ~975 bytes. Use MCP when the harness
already speaks Streamable HTTP; otherwise use `/api/*`.

## Never Put Secrets Or Personal Data On The Screen

<!-- myace: priority=90 tags=cyd-macropad,security,privacy -->

The panel is a physical surface anyone at the desk can read, and the screen
document is stored in the device's flash. Never put tokens, passwords, API
keys, private keys, customer PII, or confidential internal data in a screen
row, an alert, a message card, or a question. Summarise ("Approve rotating the
prod key?") instead of echoing the value. The bearer token itself belongs only
in the `Authorization` header — never in a URL, a screen, or a chat message.

## Degrade Gracefully When The Device Is Offline

<!-- myace: priority=70 tags=cyd-macropad,reliability,offline -->

The device is a LAN appliance that may be powered off, asleep, or off-network.
Probe `GET /health` (public, no token) with a ~3 s timeout before relying on
it, and treat any failure as "not available this session". Never let a device
call block the task or leave a waiter hanging: on timeout, cancel the prompt
and fall back to the normal channel, saying the panel did not answer. Never
expose the device to the internet or tunnel it — it is plain HTTP on a
trusted LAN by design.

## Read The Screen Before You Change It

<!-- myace: priority=50 tags=cyd-macropad,screen,coexistence -->

The human may already have a dashboard they care about, and one screen is
shared by every agent. Call `screen_get` first. Prefer `row_update` (in-place,
no flicker) or `screen_edit` (one row by id) over `screen_set` (replace the
whole screen), and when you must repurpose the screen, save the document you
found and restore it when your task ends. A screen you leave behind is a
message to a person — make it legible and current.

## One Blocking Ask At A Time

<!-- myace: priority=50 tags=cyd-macropad,ask,concurrency -->

Only one blocking wait may be in flight at a time: a second `ask` or
`wait_for_answer` is refused with `503`. A per-call `ask` blocks for at most
25 s, then the prompt is held for a ~10 s grace; keep waiting with
`wait_for_answer` inside that grace to extend it, but the prompt is
auto-cancelled after 5 minutes. Never run two asks concurrently from the same
agent — serialise them, and `cancel_prompt` when you stop waiting.
