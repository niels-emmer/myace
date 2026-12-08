# Deployment

MyACE is designed to be forked and self-hosted, not run as someone else's
SaaS. This document covers everything past the [README's Quick
Start](../README.md#getting-started): hardening a fork before exposing it,
running it in production on a single machine, and running it on a VPS
behind a reverse proxy (including a full nginx-proxy-manager walkthrough).

For the three-file Compose layering these commands build on, see
[Compose files](#compose-files) below or
[architecture.md#deployment-shapes](architecture.md#deployment-shapes).

## Fork it and make it yours

After forking, before exposing it beyond localhost:

1. Update `.env`:
   - Set **`APP_ENV=production`**. The shipped `.env.example` has
     `APP_ENV=development`, which switches *off* the hardening checks
     below (the default-secret and `TRUSTED_HOSTS` startup errors) and
     auto-creates the schema on every boot — so nothing warns you about
     the rest of this list unless this is set. (The backend logs a warning
     if it sees `APP_ENV=development` alongside a customised secret,
     `TRUSTED_HOSTS` or non-localhost `CORS_ORIGINS`.) Run
     `docker compose exec backend alembic upgrade head` yourself in
     production.
   - Set a real random `APP_SECRET_KEY` (it signs session cookies; the app
     **refuses to start** in production if you leave the default — it's a
     `RuntimeError`, not a warning). Generate with `openssl rand -hex 32`.
   - Set `DEBUG=false`. The app **refuses to start** with `DEBUG=true`
     outside development. `/docs` and `/redoc` are gated on `APP_ENV`, not
     `DEBUG`. Set `FRONTEND_BASE_URL` to your public `https://` origin as
     well: the session cookie's `Secure` flag follows its scheme, so an
     `https://` value is what keeps the cookie off plaintext HTTP.
   - Change `POSTGRES_PASSWORD` from the shipped default.
   - Register your own account, then set `ADMIN_BOOTSTRAP_ENABLED=false` and
     restart — otherwise the *next* person to register on a public
     deployment becomes an admin too, not just the first.
   - Set `CORS_ORIGINS` to your real domain(s), and **`TRUSTED_HOSTS`** too
     (required in production — the app refuses to start without it, to
     prevent Host-header injection attacks). Do **not** set `CORS_ORIGINS=*`:
     with `allow_credentials=True` a wildcard either breaks the browser's
     CORS check or reflects any Origin back with credentials, so the app
     **refuses to start** on a wildcard outside development. List the
     origins explicitly, comma-separated.
   - Set `SETTINGS_ENCRYPTION_KEY` if you plan to save SMTP or OAuth
     provider secrets from the System Settings UI (rather than only via
     `.env`) — required before those forms can save; generate with
     `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
     See [ADR-0006](adr/0006-encrypted-admin-editable-secrets.md).
2. Optionally configure OIDC/GitHub/Google SSO — via `.env`
   ([`.env.example`](../.env.example)) or from System Settings → Authentication
   Providers in the admin UI. See
   [extending.md#adding-an-sso-provider](extending.md#adding-an-sso-provider).
   **Force MFA is enforced, not advisory:** with the MFA feature on, turning
   on System Settings → Force MFA blocks every account without a TOTP factor
   at login (password *and* SSO) until it enrols. Enable it deliberately; it
   is inert while the MFA feature itself is off.
3. Optionally configure SMTP for password-reset emails, the same way — via
   `.env` or System Settings → Email (SMTP), with a "Send Test Email"
   button to verify it. See
   [extending.md#configuring-smtp-for-password-reset](extending.md#configuring-smtp-for-password-reset).
4. Deploy with `docker-compose.prod.yml` behind your own reverse proxy — see
   [Production (VPS behind a reverse proxy)](#production-vps-behind-a-reverse-proxy)
   below.

The first person to register an account automatically becomes an admin, as
long as `ADMIN_BOOTSTRAP_ENABLED` is still `true` (the default) — that's
step 1's "register your own account" above.

## Production (single machine)

The base `docker-compose.yml` publishes **no host ports** (so the same file is
safe to layer under `docker-compose.prod.yml`). To reach the SPA directly on a
single machine, add a one-line override — `docker-compose.dev.yml` also
publishes `:80`, but it additionally opens the backend on `:8000` and mounts
your home directory, which you don't want in production:

```yaml
# docker-compose.local.yml (not committed)
services:
  frontend:
    ports:
      - "80:80"
```

```bash
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
docker compose exec backend alembic upgrade head
# Access at http://localhost:80
```

## Production (VPS behind a reverse proxy)

```bash
# 1. Create an external Docker network for your proxy:
docker network create my-proxy-net

# 2. Set the network name in .env:
echo "PROXY_NETWORK=my-proxy-net" >> .env

# 3. Start the stack (no host ports exposed):
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build

# 4. Configure your proxy to forward your domain to:
#    http://frontend:80   (the SPA *and* /api/* — the frontend's nginx proxies
#                          /api/ to the backend over the stack's private network)
```

`PROXY_NETWORK` defaults to `proxy-net` if unset. The backend is deliberately
**not** attached to the proxy network — only `frontend` is — so there is no
separate API hostname to configure.

### Using nginx-proxy-manager

1. In `.env`, set `PROXY_NETWORK` to whatever Docker network your
   nginx-proxy-manager container is attached to (check with
   `docker network ls` / `docker inspect <npm-container>`), then
   `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build`.
   `frontend` will join that network and be reachable by container name
   from NPM, with no host ports of its own (the backend stays on the
   stack's private network).
2. Add one Proxy Host in NPM: your domain (e.g. `myace.example.com`) →
   Forward Hostname/IP `frontend`, Forward Port `80`. `/api/*` rides the
   same host — the frontend's nginx forwards it to the backend.
3. On that Proxy Host: enable **Force SSL** (request a cert via NPM's Let's
   Encrypt integration) and leave "Websockets Support" off — this app
   doesn't use any. NPM forwards `X-Forwarded-Proto`/`X-Forwarded-For` by
   default, which pairs with the backend's `--proxy-headers` uvicorn flag
   (`backend/Dockerfile`) to make OIDC redirect URIs resolve to `https://`
   correctly.
4. Set `CORS_ORIGINS=https://myace.example.com` in `.env` (the frontend
   domain, not the API one) and restart the backend.
5. `SessionMiddleware`'s cookie has no explicit `domain=` set, so it's
   scoped to whichever host actually issues it — fine as shipped, since the
   frontend proxies `/api/*` through its own origin (path-based, same
   domain). You'd only need `domain=".example.com"` added in
   `backend/app/main.py` if you instead split the frontend and API onto
   different subdomains and called the API directly from browser JS. The
   cookie's `Secure` flag follows `FRONTEND_BASE_URL`'s scheme (an
   `https://` value sets it), so point that at your public https origin.

If something doesn't resolve correctly behind a proxy (redirect URIs
resolving to `http://` instead of `https://`, for example), see
[debugging.md](debugging.md) — that failure mode and its fix are documented
there.

## Compose files

Three Compose files layer on top of each other:

| File | Command | Use case | Access |
|------|---------|----------|--------|
| `docker-compose.yml` | `docker compose up -d` | Base layer — no host ports; add your own `ports:` override for single-machine use (see above) | none |
| `+ docker-compose.dev.yml` | `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d` | Development | Frontend `:80`, API `:8000`, home dir mounted at `/host-home` |
| `+ docker-compose.prod.yml` | `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d` | VPS behind proxy | No host ports; frontend attaches to the `PROXY_NETWORK` network (default `proxy-net`); backend source mounted read-only |

See [`AGENTS.md`](../AGENTS.md#9-compose-file-strategy) for what each
override layer is responsible for.

### MCP server (optional)

The public MCP server ([docs/mcp.md](mcp.md)) is a fourth container, behind a
Compose *profile* rather than another compose file:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile mcp up -d
```

Without `--profile mcp` it does not start, and `https://<host>/mcp` returns 502
while everything else works — that is the intended default for anyone who does
not want a public agent endpoint.

Two `.env` values matter:

| Variable | Why |
|---|---|
| `MCP_ALLOWED_HOSTS=myace.example.com` | The container validates the `Host` header (DNS-rebinding protection) and **fails closed**: a host not listed here gets `421` on every request. Include the public hostname; the localhost/container defaults stay in the compose file as a fallback. |
| `MCP_SITE_URL` | Defaults to `FRONTEND_BASE_URL`, and is what makes the links in tool results (`url`, `zip_url`, `install_url`) point at the public site instead of an internal Docker hostname. |

No reverse-proxy change is needed: the frontend's nginx already owns `/mcp`
(`location /mcp` in `frontend/nginx.conf`) and an nginx-proxy-manager host that
forwards every path for the domain to `frontend:80` needs no new rule. The
same file also maps the exact path `/mcp/health` — through a loopback-only
helper server whose log is discarded — to the container's liveness route, which
the signed-out landing page uses to decide whether to advertise the endpoint at
all. Verify after enabling with a real handshake rather than a `curl /mcp` GET,
which may answer `405`:

```bash
curl -sS https://<host>/mcp \
  -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
```

A `421` there means `MCP_ALLOWED_HOSTS` is missing the public host; a `502`
means the profile is not running.

## Container users

Both images run as a non-root user, so a compromise inside a container is
not root: the backend runs as `app` (uid 10001), and the frontend's nginx
runs as the upstream `nginx` user (uid 101), with only
`CAP_NET_BIND_SERVICE` granted to the nginx *binary* — enough to bind its two
privileged listeners, port 80 and the loopback-only port 81 that serves the
`/mcp/health` probe (see [mcp.md](mcp.md#operational-notes)), and nothing
more. If you add a volume the app must write to, make it writable by that
uid; the paths the app already writes to (`/tmp`, and in prod nothing else)
work as shipped.

## Request body size limits

Every request body is capped, at two layers, so no route can be handed an
unbounded body to buffer into memory:

| Layer | Limit | Where |
|-------|-------|-------|
| nginx (frontend container) | 10 MB, all of `/api/*` and the SPA | `frontend/nginx.conf` (`client_max_body_size`) |
| Backend, per route | 1 MB default; 128 KB for `POST /api/v1/demo/compile`; 10 MB for `POST /api/v1/collections/import` | `backend/app/main.py` (`DEFAULT_REQUEST_BODY_MAX_BYTES` et al.) |

The backend's cap is the one that matters — it is enforced at the ASGI
layer (`backend/app/core/body_limit.py`), before FastAPI buffers and parses
the body, and it counts actual received bytes so a chunked request with no
`Content-Length` is capped too. The nginx limit is a coarse outer bound;
keep it **greater than or equal to** the backend's largest per-route cap
(the 10 MB bulk-import entry) or nginx would reject that request before the
backend ever sees it.

If you add a route that legitimately accepts a body larger than 1 MB, give
it an explicit entry in the `limits` dict in `backend/app/main.py` — it does
not inherit one — and raise nginx's `client_max_body_size` to match.

## Download-digest cron job

Owners who opt into "notify me on downloads" (a per-account preference, see
[README.md](../README.md)) get a daily digest email, not a per-download
email. There is no in-process scheduler in this backend, so the digest is
a standalone script — `backend/app/scripts/send_download_digests.py` —
meant to be invoked once a day by the host's crontab, not run in-process
or on multiple hosts concurrently (the watermark update it does isn't
safe under concurrent runs).

Add a crontab entry on the Docker host, e.g. once daily at 06:00:

```cron
0 6 * * * cd /path/to/myace && docker compose exec -T backend python -m app.scripts.send_download_digests >> /var/log/myace-digest.log 2>&1
```

The script is a no-op (logs a notice, exits 0) if SMTP isn't configured
or enabled in System Settings — safe to add to cron before SMTP is set up.

## Collection freshness digest cron job

Moderators/admins get a weekly email digest when any approved community
collection's manual freshness verification is missing or has aged past
`COLLECTION_FRESHNESS_THRESHOLD_DAYS` (default 180, ~6 months) — see
[data-model.md](data-model.md#freshness-verification) and
[ADR-0012](adr/0012-manual-collection-freshness-verification.md) for why
this is a manual signal, not an automated content check. Same
"no in-process scheduler" shape as the download-digest script above:
`backend/app/scripts/check_collection_freshness.py`, meant for the host's
crontab, not run in-process.

Add a crontab entry, e.g. once weekly on Monday at 07:00:

```cron
0 7 * * 1 cd /path/to/myace && docker compose exec -T backend python -m app.scripts.check_collection_freshness >> /var/log/myace-freshness-digest.log 2>&1
```

Also a no-op if SMTP isn't configured/enabled, and safe to add before SMTP
is set up. Unlike the download-digest script, there's no watermark to
protect — the script always recomputes today's stale count fresh each run.

## Local companion writes (opt-in)

The companion server (`myace serve`) runs on the *user's* machine, not on the
deployed stack, so direct installs need no server-side configuration: the
companion calls the same authenticated `POST /api/v1/profiles/compile`
endpoint `myace pull` already uses, with the token saved by `myace login`.
Two deployment-relevant points:

- The write routes stay disabled unless the user starts `myace serve
  --allow-apply` (or sets `MYACE_COMPANION_ALLOW_APPLY=1`); nothing in the
  server or reverse-proxy layer can turn them on.
- The compiled profile is re-fetched at confirm time, so the backend must be
  reachable from the user's machine when they click install, and the token
  must be allowed to compile that profile — exactly the same access
  `myace pull --profile <name>` requires. No new scopes, routes, or
  server-side state are involved. See
  [cli.md](cli.md#direct-install-myace-serve---allow-apply) and
  [ADR-0016](adr/0016-companion-direct-apply.md).

## Backups

Database backups (retention, restore procedure, offsite copy guidance) are
covered separately in [backups.md](backups.md).

## Deploying updates

`scripts/deploy.sh` brings a running install to a newer commit and runs only
the steps the change needs. Run it on the server, from the project checkout:

```bash
scripts/deploy.sh --status      # deployed commit, container health, protected counts
scripts/deploy.sh --plan-only   # what would run for origin/main; changes nothing
scripts/deploy.sh               # plan, confirm, deploy origin/main
scripts/deploy.sh --check       # exit 3 if seeded packs differ from their files
```

It classifies the files that changed between the deployed commit and the
target:

| Changed | Step |
|---|---|
| `backend/Dockerfile`, `backend/pyproject.toml`, `backend/constraints.txt` | rebuild the backend image |
| `backend/app/`, `backend/alembic/`, `collections/` | restart the backend (source and packs are bind-mounted; new packs seed on boot) |
| any backend run | `alembic upgrade head`, a no-op when nothing is pending |
| `frontend/` (not tests or docs) | rebuild the frontend image |
| `mcp/` (not tests or docs) | rebuild the `mcp` image, when it is deployed here |
| `collections/` or the seed registry | reconcile seeded packs |
| `docker-compose*.yml` | `docker compose up -d` |
| docs, tests, CI, scripts | nothing beyond the pull |

A real run then: takes a `pg_dump` to `~/backups/myace-pre-deploy/` (set `BACKUP_DIR` to change it; it is not under the repo's `backups/`, which the backup sidecar owns as root; verified with
`gzip -t`), fast-forwards, migrates with the new code before the backend serves
it, rebuilds or restarts, waits for health, and runs the reconcile **dry run**.
Applying it is a human decision: the script shows the dry run and asks. It
applies `--update-content --update-metadata` (override with
`--reconcile-flags`), re-runs the dry run to confirm it is clean, and finally
checks that users, ratings, verifications, API tokens and settings counts, and
the seeded packs' ratings, use counts and verifications, are exactly what they
were before. A mismatch fails the deploy loudly and prints the backup path.

Safety properties worth knowing:

- It refuses a dirty working tree, a target that is not a fast-forward, and a
  host with no running backend.
- With `--yes` it still refuses to apply a reconcile that soft-deletes items
  unless you also pass `--allow-removals`.
- It never rolls back on its own. Recovery is manual: restore the printed
  backup ([backups.md](backups.md#restore)), `git checkout` the previous commit
  it prints, and rebuild.
- It is deliberately not triggered by a merge. Reconcile soft-deletes renamed
  or removed items and `--update-metadata` overwrites in-app edits to pack
  names, categories and descriptions, so a person reads the dry run first.

Set `COMPOSE_FILES` if you do not use the `docker-compose.prod.yml` layer, and
`--site-url` (or `FRONTEND_BASE_URL` in `.env`) for the post-deploy smoke test
of the public pack list and, when deployed, the MCP server.

### Rebuilding one service without touching the rest

`docker compose ... up -d --build` recomputes the whole project's dependencies
and can recreate (or rebuild) services you did not mean to touch. To rebuild
and restart only the frontend — the common "new static build" case — build that
image and start just that container:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml build frontend
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps frontend
```

`build frontend` builds only that service's image. `up -d --no-deps frontend`
recreates only the `frontend` container and leaves `backend`, `postgres` and
the rest running. Without `--no-deps`, `up` also starts the service's declared
dependencies. Adding `--build` to `up` with no service argument rebuilds every
service in the project; with a service argument it rebuilds that service *and
its dependencies* — so `up -d --build frontend` still reaches the backend.
Either way, a frontend-only change ends up rebuilding and re-resolving the
backend. The same pattern applies to any single service (`backend`, `mcp`).

A backend rebuild is now reproducible: `backend/constraints.txt` pins every
Python dependency (direct and transitive) to an exact version, and both the
image and CI install through it (`pip install ... -c constraints.txt`). It is
regenerated with `scripts/compile_backend_lock.sh` (see
[AGENTS.md rule 46](../AGENTS.md#46-backend-dependencies-are-locked)).
What the lock does **not** cover is the base image (`FROM python:X-slim`) and
the OS packages installed with `apt-get` — those still move when their tag or
package index does.

## Reconciling seeded packs after a content change

The boot-time seed never re-reads a pack it has already imported (AGENTS.md
rule 25), so an edit to an existing pack — a rename, an added skill, a
corrected body — reaches a fresh install and nothing else. Restarting does
not help. On an already-seeded deployment, run the reconcile command from the
backend container:

```bash
# 1. See what differs. Writes nothing.
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  exec -T backend python -m app.scripts.reconcile_seeded_collections

# 2. Apply the structural changes: add what the files have, soft-delete what
#    they dropped, collapse duplicate names, recompute artifact counts.
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  exec -T backend python -m app.scripts.reconcile_seeded_collections --apply

# 3. Optional: also rewrite the text of items that exist on both sides but
#    changed on disk. This overwrites any in-app edit to a seeded item.
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  exec -T backend python -m app.scripts.reconcile_seeded_collections \
  --apply --update-content

# 4. Optional: also rewrite each pack's own name, category, description and
#    relations from the registry. The dry run (step 1) already lists every
#    difference as "~ metadata: field: old -> new (not applied)".
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  exec -T backend python -m app.scripts.reconcile_seeded_collections \
  --apply --update-metadata
```

Add `--only <slug>` (e.g. `--only editor`) to restrict a run to one pack. It
only ever looks at `seed://` collections, so packs you built yourself are
untouched. Stale items are soft-deleted, never removed, so a backup plus the
row's `deleted_at` is enough to undo a run. Take a dump first per
[backups.md](backups.md) if the deployment matters.

Two things it refuses to guess about, because for this command a missing
directory would otherwise look like "every item was deleted":

- a missing or wrong `collections_root` (the default `/app/collections` only
  exists inside the container) prints an error and exits non-zero without
  touching anything;
- a registry pack whose own directory is missing is listed as skipped, and its
  rows are left alone.

By default it reconciles artifacts only. A changed pack `name`, `description`,
`category` or `relations` in the registry reaches an existing row only with
`--update-metadata`, which touches those four fields and nothing else (not
ratings, verification dates, moderation state, visibility or ownership). It
overwrites any in-app edit to them, so read the dry run first.

It is deliberately manual: making it part of startup would let every restart
rewrite seeded content, which is exactly the guarantee the seed's
idempotency provides.

