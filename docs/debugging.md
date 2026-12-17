# Debugging Guide

Known gotchas, in symptom-first order so you can search for what you're
seeing. Each one names the actual root cause and where it was fixed — read
the linked code before "fixing" it a different way.

## `500 Internal Server Error` from a route returning artifacts

**Symptom:** `GET /collections/{id}/artifacts` (or any route returning
`Artifact`/`ArtifactRead` data) 500s with a `ResponseValidationError` in the
logs, but only for collections that actually have artifacts with tags or
`target_compatibility` set — empty collections work fine.

**Cause:** `Artifact.tags`/`Artifact.target_compatibility` are stored as
JSON-encoded `Text` columns, but `ArtifactRead` declares them as
`list[str]`. Returning a raw SQLModel row lets FastAPI try to serialize a
JSON *string* through a schema that expects a *list* — it fails validation
silently until you look at server logs.

**Fix:** route the row through `_artifact_to_read()`
(`backend/app/api/collections.py`) or `_db_to_canonical()`
(`backend/app/services/compiler.py`), both of which `json.loads()` the two
fields first. Never `return artifact` (or `return result.scalars().all()`)
directly from a route with `response_model=ArtifactRead`.

## `response_model` silently strips fields you didn't declare

**Symptom:** an endpoint's Python code clearly builds a dict with an extra
field (e.g. `{**model.model_dump(), "token": raw_key}`), but the field never
shows up in the actual HTTP response — no error, it's just gone.

**Cause:** FastAPI serializes every response through its declared
`response_model`. If that model doesn't have the field, it's dropped during
serialization — even though the Python dict you returned had it. This bit
`create_token` for the entire lifetime of the project: it built
`{**db_token.model_dump(), "token": api_key}` under `response_model=ApiTokenRead`
(no `token` field), so the one-time "here's your new API key" response
never actually contained the key.

**Fix:** give the route its own response model that's a superset of the
"read" schema (`ApiTokenCreateResponse(ApiTokenRead)` with the extra
`token: str` field — `backend/app/models/token.py`) and use *that* as
`response_model`. If a response needs more than the standard read shape,
type it explicitly; don't rely on an untyped dict matching a narrower
schema at runtime.

## React Query shows stale/wrong data after client-side navigation

**Symptom:** a page shows 0 items (or the wrong items) right after
navigating from another page in the SPA, but a hard reload on the same URL
shows the correct data.

**Cause:** two components fetching the *same resource* with *different
filters* but the *same* React Query key. Whichever query resolves first
caches under that key; the other component reads the stale/mismatched cache
until its own query resolves and overwrites it — which can lose the race
during fast client-side navigation. This happened with the old Dashboard
(now `Home.tsx`) fetching `collections?visibility=public` under the bare key
`['collections']` while `CollectionsManager.tsx` fetched the unfiltered list
under the same key.

**Fix:** fold every filter into the query key —
`['collections', { visibility: 'public' }]` vs. `['collections']` are
different cache entries and can't collide. If two components intentionally
want to share a cache entry, they should also share the exact same filter.

## Session cookie isn't sent / user gets logged out unexpectedly

**Symptom:** a request from the frontend gets a 401 even though the user is
clearly logged in elsewhere in the app; or a hand-rolled `fetch()` call
outside `src/lib/api.ts` behaves as if unauthenticated.

**Cause:** browsers don't send cookies on `fetch()` calls by default without
`credentials: 'same-origin'` (or `'include'` for cross-origin). `api.ts`'s
shared `request()` helper sets this, but any hand-rolled `fetch()` elsewhere
(there are two, in `ImportPage.tsx`, for the scan/import calls that stream
differently) must set it too, or the session cookie silently isn't
attached.

**Fix:** always go through `src/lib/api.ts`'s `request()` helper. If you
must call `fetch()` directly, add `credentials: 'same-origin'` yourself.

## OIDC login redirects but nothing happens / state mismatch error

**Symptom:** clicking an OIDC/GitHub/Google login button starts the redirect
but the callback fails, often with an Authlib error about missing or
mismatched `state`.

**Cause:** Authlib's Starlette OAuth client stores the OIDC `state`/nonce in
`request.session` during the redirect dance — this requires
`SessionMiddleware` to be registered (`backend/app/main.py`). If it's
missing (or removed by mistake — e.g. during a middleware refactor),
`request.session` doesn't exist and the handshake breaks.

**Fix:** `SessionMiddleware` must always be registered in `main.py`, keyed
by `settings.app_secret_key`. It also happens to be what backs the actual
user session after login succeeds — see
[architecture.md](architecture.md#authentication--authorization).

## GitHub/Google/OIDC login fails with "redirect URI is not associated with this application" behind a reverse proxy

**Symptom:** the OAuth provider's callback URL is registered correctly
(exactly matching `https://your-domain/api/v1/auth/callback/<provider>`),
but the provider still rejects the login with a redirect-URI-mismatch
error. Hitting `GET /auth/login/<provider>` directly and inspecting the
`Location` header shows the `redirect_uri` query param is `http://...`
instead of `https://...`.

**Cause:** the backend builds its OAuth `redirect_uri` from
`request.url_for(...)` (`backend/app/api/auth.py`), which trusts the
`X-Forwarded-Proto` header (uvicorn's `--proxy-headers` in
`backend/Dockerfile`). In a `docker-compose.prod.yml` deployment behind an
external reverse proxy (e.g. nginx-proxy-manager), the request actually
passes through **two** proxy hops: the external reverse proxy → the
`frontend` nginx container's `/api/` location → the `backend` container.
If the frontend's `nginx.conf` sets `proxy_set_header X-Forwarded-Proto
$scheme;`, it silently overwrites whatever the external proxy correctly
sent with its *own* `$scheme` — which is always `http`, since that nginx
container never terminates TLS itself. The backend then always thinks the
original request was plain HTTP, no matter what the external proxy saw.

**Fix:** `frontend/nginx.conf` must forward the already-set header from
upstream rather than overwrite it, falling back to `$scheme` only when
nothing set it (e.g. the frontend container is the direct edge listener,
as in the base `docker-compose.yml` single-machine setup with no reverse
proxy in front):
```nginx
map $http_x_forwarded_proto $proxy_x_forwarded_proto {
    default $http_x_forwarded_proto;
    ''      $scheme;
}
# ... in the /api/ location:
proxy_set_header X-Forwarded-Proto $proxy_x_forwarded_proto;
```
This affects every OAuth provider (OIDC/GitHub/Google) equally, since they
all build their `redirect_uri` the same way.

## A SQLAlchemy `.where(Column == True)` clause looks wrong to a linter

**Symptom:** ruff flags `E712` ("avoid equality comparisons to `True`; use
`Column:` for truth checks") on code like
`.where(Collection.is_active == True)`, or mypy complains that a class-level
column attribute doesn't have a method like `.in_()` that it clearly has at
runtime.

**Cause:** both tools are reasoning about `Collection.is_active` as if it
were a plain Python `bool`/`UUID` (the type the *instance* attribute has),
not the SQLAlchemy `InstrumentedAttribute` it actually is when accessed on
the *class* to build a query. `Column == True` and `Column.in_(...)` are
SQLAlchemy operator overloads that build a SQL expression — the linter-
suggested "fix" (`is True`, or treating the column as unsupported) would
either silently break the query or is simply wrong.

**Fix:** don't "fix" these. `E711` and `E712` are both disabled project-wide
in `backend/pyproject.toml` for exactly this reason — `== None` and
`== True`/`== False` are the correct way to build SQL `IS NULL`/boolean
comparisons in SQLAlchemy `.where()` clauses. The mypy `.in_()`-style errors
are a known SQLModel/SQLAlchemy-vs-mypy limitation without native stub
support in this project yet — they're currently informational only (mypy
runs in CI as advisory, not blocking — see
[extending.md](extending.md#improving-type-coverage) if you want to help
close this gap for real).

**A worse variant, specific to nullable `date`-typed columns:** comparing
one with `<`/`>` (e.g. `Collection.last_verified_at < some_date`, wrapped
in `or_(...)` with an `== None` check) gets mypy errors like `Unsupported
operand types for > ("date" and "None")` and `Argument 1 to "or_" has
incompatible type "bool"` — worse than the `.in_()` case because mypy
resolves the column as a plain `date | None` here, not even an
`InstrumentedAttribute`-shaped `Any`. Nullable `datetime`-typed columns
(e.g. `Artifact.deleted_at == None`, used all over this codebase) don't
have this problem — it's specific to `date`. `backend/app/api/freshness.py`
has a working example of the fix: narrowly-scoped `# type: ignore[arg-type]`
/ `# type: ignore[arg-type,operator]` / `# type: ignore[union-attr]`
comments on exactly the affected sub-expressions, each with a one-line
comment explaining why, rather than a blanket file-level ignore.

## `alembic upgrade head` does nothing on a fresh clone / migrations seem to not exist

**Symptom:** a freshly cloned repo has `backend/alembic/versions/` with only
a `.gitkeep` (or is missing migration files entirely that you know exist
upstream).

**Cause:** this actually happened — `.gitignore` used to contain
`backend/alembic/versions/*.py` with a `.gitkeep` exception, which silently
excluded **every** migration file from version control from the very first
commit. The initial schema migration existed on disk in development but was
never actually committed. `git status` didn't even show it as untracked,
because gitignored files don't show up in status output by default — the
gap was invisible until a second migration was added and someone went
looking for why it "wasn't showing up."

**Fix:** already fixed — the `.gitignore` rule is gone, and both migrations
are tracked. If you ever see `alembic/versions/` suspiciously empty on a
clone that should have history, check `.gitignore` first before assuming
the migrations were never written.

## A new migration's `down_revision` guess is stale, or `alembic upgrade head` reports multiple heads

**Symptom:** you write a new migration with `down_revision` set to what
looks like the most recent file under `alembic/versions/` (by filename or
by eyeballing recent git history), but `alembic upgrade head` either fails
with "Multiple head revisions are present" or silently creates a second,
disconnected chain that never gets applied.

**Cause:** filenames and commit recency are not reliable indicators of the
actual head — a merge migration, a branch that added a migration out of
commit order, or simply miscounting recent files can all point you at a
revision that already has a child. The only way to know the true head is
to walk the `revision`/`down_revision` graph, not guess from the
filesystem.

**Fix:** before writing a new migration, get the actual head programmatically:

```bash
docker compose exec backend alembic current   # what the target DB thinks is current
docker compose exec backend alembic heads     # what the migration files themselves resolve to
```

If you don't have a running DB to check `alembic current` against (e.g.
planning a migration before any environment exists), reconstruct the chain
yourself — for every file in `alembic/versions/`, extract `revision` and
`down_revision`, then find the one revision that is never referenced as
anyone else's `down_revision`:

```bash
cd backend
for f in alembic/versions/*.py; do
  rev=$(grep -m1 "^revision" "$f" | sed "s/.*= *//")
  down=$(grep -m1 "^down_revision" "$f" | sed "s/.*= *//")
  echo "$rev <- $down :: $f"
done
```

This is exactly what caught a stale head guess during the
community-enhancements plan's preflight — the plan's research had assumed
`f6a7b8c9d0e1` was current, but two more migrations (`a7b8c9d0e1f2`,
`b8c9d0e1f2a3`) had landed since, which only the graph walk revealed.

## An upsert on a soft-deleted row 500s with a unique-constraint violation

**Symptom:** a "find-or-create" upsert route works the first time, works
after an update, but 500s (`IntegrityError` / `UniqueViolation`) the second
time a user does create → delete → create again on the same logical
resource.

**Cause:** the upsert's lookup query filters on `deleted_at == None` (to
only match "live" rows), finds nothing after a soft-delete, and falls
through to an `INSERT` — but the table's unique constraint isn't scoped to
live rows, so the soft-deleted row still occupies that key. This is exactly
what `CollectionRating`'s `(collection_id, user_id)` constraint hit before
it was fixed: `DELETE /collections/{id}/rating` correctly soft-deleted
(rule 15 — never hard-delete), but the re-rate path only looked at
non-deleted rows before deciding whether to `INSERT` or `UPDATE`.

**Fix:** the lookup for an upsert against a soft-deletable table must
ignore `deleted_at` entirely (find the row regardless of its deleted
state), then either revive it (clear `deleted_at`, overwrite the mutable
fields) or update it in place — never decide "not found" based on a
`deleted_at`-filtered query when the table's uniqueness isn't similarly
scoped. See `_get_rating_row()` in `backend/app/api/ratings.py` for the
reference implementation, and rule 31 in `AGENTS.md`.

## The scanner can't find a path that clearly exists on the host

**Symptom:** `POST /collections/scan` (local mode) 404s with "Directory not
found" for a path you can `ls` on the host machine.

**Cause:** the backend runs in a container. In dev, the host's home
directory is mounted at `/host-home` (`docker-compose.dev.yml`), and
`_resolve_path()` in `backend/app/services/scanner.py` rewrites common
prefixes (`/root`, `/home`, `/Users`) to that mount — but only for patterns
it knows about, including following broken symlinks through the mount.

**Fix:** if you're adding a new host-path convention, extend
`_resolve_path()`'s prefix table rather than special-casing it in the
route. See [extending.md](extending.md) if you're changing how the dev
mount works.

## Backend refuses to start: `RuntimeError: APP_SECRET_KEY is still the default`

**Symptom:** the backend crashes on startup with:
`RuntimeError: APP_SECRET_KEY is still the default placeholder value...`

**Cause:** this key signs session cookies (`SessionMiddleware`). The
default value is an intentionally obvious placeholder
(`change-me-to-a-random-64-char-string`); the app now **refuses to start**
in production if it's still in use (was a warning in earlier versions, now
a `RuntimeError`). Anyone who knows the default value can forge a valid
session cookie for any user.

**Fix:** set a real random `APP_SECRET_KEY` in your `.env` before exposing a
deployment beyond localhost. Generate with `openssl rand -hex 32`.

## `APP_ENV=development but this looks like a real deployment` warning at startup

**Symptom:** the backend logs `APP_ENV=development but this looks like a
real deployment (custom secret key, TRUSTED_HOSTS or non-localhost
CORS_ORIGINS)...`

**Cause:** `.env.example` ships `APP_ENV=development`, and every
production hardening check in `app/main.py` (the default-`APP_SECRET_KEY`
`RuntimeError`, the `TRUSTED_HOSTS` requirement, the `DEBUG` and
CORS-wildcard `RuntimeError`s, the cookie-`Secure` warning, and the
`ADMIN_BOOTSTRAP_ENABLED` warning) is gated on `APP_ENV != development`.
A deployment that customised its `.env` but left that one line alone
therefore runs with none of them.

**Fix:** set `APP_ENV=production` in `.env`. The backend will then refuse
to start until `APP_SECRET_KEY` and `TRUSTED_HOSTS` are set — that's the
intended behaviour, not a regression.

## Backend refuses to start: `RuntimeError: DEBUG is true outside app_env=development`

**Symptom:** the backend (or its container) exits on boot with
`RuntimeError: DEBUG is true outside app_env=development...`

**Cause:** `.env.example` ships `DEBUG=true` for local convenience, so a
deployment that copied the file without reviewing it is exactly the case this
check catches. `/docs` and `/redoc` are gated on `APP_ENV` now, not `DEBUG`,
so the check is a shipped-default tripwire rather than the thing that hides
the API schema.

**Fix:** set `DEBUG=false` in `.env`. Do **not** dodge it by setting
`APP_ENV=development` — that switches off every other hardening check too,
including the default-secret and `TRUSTED_HOSTS` errors.

## `ADMIN_BOOTSTRAP_ENABLED` warning at startup

**Symptom:** the backend logs `ADMIN_BOOTSTRAP_ENABLED is true: the next
person to register becomes an admin...`

**Cause:** the same pattern as the `APP_SECRET_KEY` check — it defaults to a
value that is convenient for local dev but unsafe to leave on for a deployment
reachable beyond localhost. `ADMIN_BOOTSTRAP_ENABLED=true` means the *next*
person to register becomes an admin, not just the very first person ever.

**Fix:** set `ADMIN_BOOTSTRAP_ENABLED=false` in `.env` once you've registered
your own admin account. The warning only fires when `APP_ENV != development`,
so a local dev setup is unaffected.

## A Dependabot PR fails CI with an unrelated-looking peer dependency error

**Symptom:** a grouped Dependabot PR (e.g. `chore(frontend): bump the
frontend-deps group...`) fails `npm ci`/`pip install` with an `ERESOLVE` or
similar dependency-resolution error, even though nothing about the failure
looks related to the actual code changes.

**Cause:** `.github/dependabot.yml`'s groups used to match `patterns: ["*"]`
with no `update-types` filter, which bundles *every* update in an ecosystem
— including unrelated major-version bumps — into one PR. One instance of
this bundled `typescript` 5→7 with `react` 18→19, `tailwindcss` 3→4, `vite`
5→8, and a dozen others in a single PR; `typescript-eslint@8.x`'s peer
range (`>=4.8.4 <6.1.0`) doesn't allow TS7 yet, so `npm ci` failed before
any of the actually-relevant packages were even considered. Worse, even a
"fix" for that one conflict would've shipped Tailwind 4 (a config-format
breaking change) and React 19 in the same PR — neither of which current CI
would catch as a silent runtime/styling break.

**Fix:** each `groups.<name>` block in `.github/dependabot.yml` now scopes
itself to `update-types: [minor, patch]`. Routine, low-risk bumps still get
grouped into one convenient PR; anything major falls outside every group
and lands as its own individually-reviewable PR instead. If you hit this
again, check whether the failing PR is a major-version bump that should
never have been grouped in the first place, rather than trying to patch
around the peer-dependency error directly.

## A dependency is stuck on an old major even though Dependabot keeps running

**Symptom:** a package never gets an update PR. The Dependabot log says
`Pull request #NN already exists for <package> with latest version <v>`, but
`#NN` is closed and was never merged. Manually re-running Dependabot does
not create a replacement.

**Cause:** Dependabot treats its closed PR as still owning that update, so
it will not recreate the branch or open a new PR until a *newer* release
appears. This hit `typescript`: PR #117 bumped 5.9.3 → 7.0.2, failed
`npm ci` because `typescript-eslint@8`'s peer range is
`>=4.8.4 <6.1.0`, and was closed. Dependabot then never offered the
compatible 6.0.x line, leaving the project on 5.9.3 indefinitely.

**Fix:** bump the package by hand to the newest version inside the
dependent tool's peer range — here `typescript@6.0.3` — and add an
`ignore:` entry to `.github/dependabot.yml` for the unsupported major, so
the incompatible release stops being re-proposed:

```yaml
    ignore:
      - dependency-name: "typescript"
        versions:
          - "7.x"
```

Remove the ignore once `typescript-eslint` ships TypeScript 7 support
(TS 7 is the Go-native compiler; its stable programmatic compiler API is
the missing piece, expected in 7.1). Verify the manual bump with
`npm run build`, `npm run lint` and `npx vitest run` — the lockfile diff
should only touch that package.

## Backend dependency PR fails with `ResolutionImpossible` because `pytest-httpx` pins `httpx`

**Symptom:** a Dependabot backend-deps PR (e.g. #254) fails every backend job
at install with
`ERROR: ResolutionImpossible` — `pytest-httpx 0.36.2 depends on httpx==0.28.*`
versus `The user requested (constraint) httpx==0.29.0` — and the
`Backend (lockfile drift)` job regenerates a lock that still says
`httpx==0.28.1`.

**Cause:** `pytest-httpx`'s latest release (0.36.2) caps `httpx` at `0.28.*`.
Grouping the `httpx` bump with the other backend packages makes the whole PR
uninstallable even though the other bumps (`fastapi`, `pyotp`, `ruff`,
`uvloop`) resolve fine.

**Fix:** keep the other bumps, leave `httpx` at `0.28.1` in
`backend/constraints.txt`, and add an ignore for the blocked line to
`.github/dependabot.yml` (under the `/backend` pip entry):

```yaml
    ignore:
      - dependency-name: "httpx"
        versions:
          - "0.29.x"
```

Regenerate the lock with `scripts/compile_backend_lock.sh` (pip-tools 7.7.0)
and confirm it matches. Remove the ignore once `pytest-httpx` allows
`httpx` 0.29.

## Tailwind CSS 4 uses a separate PostCSS plugin and renamed several utilities

**Symptom:** after upgrading `tailwindcss` from 3 to 4, `npm run build` (and
the Docker frontend image, which also runs the build) fails with
`It looks like you're trying to use 'tailwindcss' directly as a PostCSS
plugin. The PostCSS plugin has moved to a separate package...`.

**Cause:** Tailwind 4 is CSS-first. The `tailwindcss` package no longer ships a
PostCSS plugin, the `@tailwind base/components/utilities` directives are gone,
and several utilities were renamed without aliases.

**Fix (all of these must stay together):**

- `postcss.config.js` lists only `'@tailwindcss/postcss'`. `autoprefixer` is no
  longer needed (v4 bundles Lightning CSS) and is removed from `devDependencies`.
- `src/index.css` starts with `@import "tailwindcss";` followed by
  `@config "../tailwind.config.js";`, which keeps the existing JS theme (the
  `hsl(var(--…))` palette, the `brand` scale, border radii). v4 auto-detects
  source files; the JS `content` globs are no longer what selects them, but
  `index.html` and `src/**` are still scanned.
- `flex-shrink-0` → `shrink-0` and `shadow-sm` → `shadow-xs`. v4 renamed these
  **suffixed** scale names and does not alias the old suffixes (bare `rounded`
  and `shadow` survive as deprecated aliases in 4.3.5, but the suffixed names
  do not). A dropped utility emits no CSS and fails silently —
  `flex-shrink-0` was used ~74 times and would have disabled every
  intentionally non-shrinking flex item.
- v4's preflight also stopped setting `cursor: pointer` on buttons, so
  `index.css` carries a `button:not(:disabled), [role="button"]:not(:disabled)`
  base rule. Without it every real `<button>` falls back to the arrow cursor.
- No `dark:` *utility variants* are used in this app; dark mode comes from the
  `.dark` CSS-variable block, so no `@custom-variant dark` is required. If a
  `dark:` utility is added later, define that variant or it will fall back to
  `prefers-color-scheme`.

**Verify:** `npm ci && npm run build`, then confirm a renamed selector
(`.shrink-0`, `.shadow-xs`) is present in `dist/assets/*.css`. A class that is
used in JSX but missing from the emitted CSS is the silent-failure mode.

## A Dependabot security alert on a transitive frontend dependency won't clear

**Symptom:** a Dependabot alert on a transitive dependency in
`frontend/package-lock.json` stays open after `npm update`, or re-opens on
the next scan, even though a patched version of that package exists. Three
live examples are pinned in `frontend/package.json`'s `overrides`:
`brace-expansion` (patched at `5.0.12`), `postcss-selector-parser` (patched
at `7.1.6`) and `minimatch` (floor now `11.0.7`: the original globparts-DoS
`GHSA-g3hv-75wg-m249` / CVE-2026-118764 was patched at `11.0.1`, but
`11.0.0`–`11.0.6` then regressed on wildcard-pattern compile time
(`GHSA-cf2h-pxjq-68xw` / CVE-2026-140008, patched at `11.0.7`)).

**Cause — this comes in two shapes:**

- The patched version is *inside* the parent's semver range, but a stale
  lockfile still pins an older one. `minimatch` allows `brace-expansion
  ^5.0.8`, so `5.0.12` already satisfies it — nothing forces a refresh.
- The patched version is a **major bump outside** the parent's range. The
  only patched `postcss-selector-parser` is `7.1.6+`, but `tailwindcss@3.4`
  and `postcss-nested@6` both declare `^6`, so a normal install can never
  reach it. (The maintainer did backport the fix to `6.1.5` for the Tailwind
  3 line, but advisory `GHSA-rj75-hqrm-r3gf` still lists `< 7.1.6` as
  vulnerable, so Dependabot holds the alert open until `7.x` lands.) Since the
  Tailwind 4 upgrade nothing in the tree depends on `postcss-selector-parser`
  at all, so this particular override is now inert; it is kept because the
  rule below says not to delete an override.
  `minimatch` is the same shape: `eslint@10`, `@eslint/config-array` and
  `@typescript-eslint/typescript-estree` all declare `^10`, and the fix
  landed only in `11.x`.

**Fix:** pin the patched version with an `overrides` block in
`frontend/package.json`. This is the one dependency change CI cannot verify
for you — there is no `npm audit` gate — so prove it locally:

1. `npm install` to regenerate `package-lock.json`, keeping the diff to the
   affected packages only.
2. For a CSS-affecting pin (`postcss-selector-parser`): `npm ci &&
   npm run build`, then diff the emitted CSS against the previous build. For
   a Tailwind-3-compatible `7.x` override the production CSS is
   byte-identical — that diff *is* the evidence the forced major is safe.
   For a JS-only pin, check the forced major's changelog against how the
   parents actually call it — `minimatch@11` removed `makeRe()` and
   `.regexp`, but ESLint's chain only uses `new Minimatch(...).match()` and
   `minimatch()`, both retained. Pinning it cleared ten advisories at once,
   because the whole eslint/typescript-eslint chain hung off the vulnerable
   `minimatch`.
3. `npm run lint` and `npx vitest run`. Lint is real evidence here, not a
   formality: it globs every source file, so an ignore-pattern regression
   from the forced major shows up as `dist/` being linted instead of skipped.

Keep the pin at the **newest** patched release, not the first one that closed
an alert: `minimatch` was pinned at `11.0.1`, then needed `11.0.7` once a
later advisory covered `11.0.0`–`11.0.6` — a second round trip for the same
package.

Do not delete the `overrides` block as cruft: removing it re-resolves the
parent's `^6`/`^10` range and re-opens the alert it was added to close.

## A Dependabot PR bumps the backend image's Python ahead of what CI tests

**Symptom:** a `chore(docker): bump python from X-slim to Y-slim in /backend`
PR changes only `backend/Dockerfile`, CI is green, and it looks free to
merge — but the image it builds now runs an interpreter the test suite has
never run on.

**Cause:** that `FROM` line is the production runtime. Dependabot edits the
tag and nothing else, so unless a CI job's `python-version` moves with it,
the only thing verified is that the image *builds*, not that the app works
on it. The comment above the line in `backend/Dockerfile` spells out the
lockstep requirement; see
[`AGENTS.md` rule 9](../AGENTS.md#9-compose-file-strategy).

**Fix:** move `.github/workflows/ci.yml`'s `Backend (pytest, ruff, Python
<version>)` job to the new version **in the same PR** (leave the required
`Backend (pytest, ruff)` job on the `requires-python` floor), and run the
suite on the new interpreter before merging. The exact image works for that:

```bash
docker run --rm -v "$PWD:/repo" -w /repo/backend python:3.15-slim \
  sh -c "apt-get update -qq && apt-get install -y -qq git && \
         pip install -e '.[dev]' && pytest"
```

Mount the whole repo, not just `backend/`: `tests/test_seed_collections.py`
scans `collections/` from the repo root, and a `backend/`-only mount makes
those tests fail with `assert 0 == 23` — an artifact of the mount, not a
Python incompatibility. Rather than merging an untested bump, revert the
`FROM` line and leave the image where CI can vouch for it.

## `TypeError: can't compare offset-naive and offset-aware datetimes` comparing an expiry field

**Symptom:** comparing a stored `datetime` column (e.g. `expires_at`,
`reset_token_expires_at`) against `datetime.now(UTC)` raises this `TypeError`
— but only sometimes, or only in tests.

**Cause:** SQLite (used by the test suite — see `tests/conftest.py`) doesn't
have a native timezone-aware timestamp type, so a `DateTime(timezone=True)`
column round-trips as a naive `datetime` under `aiosqlite`, even though the
same column comes back tz-aware under real Postgres. Comparing that naive
value directly against `datetime.now(UTC)` (tz-aware) raises `TypeError`.

**Fix:** call `.replace(tzinfo=UTC)` on the stored value before comparing —
`app/core/deps.py`'s `ApiToken.expires_at` check and `app/api/auth.py`'s
`reset_password` both do this. It's a no-op under Postgres (already UTC) and
fixes the SQLite case. Don't reach for `expires_at.tzinfo is None` branching
— the `.replace()` call is safe unconditionally since every such column is
always stored/interpreted as UTC.

## A running dev container doesn't pick up a newly-added Python dependency

**Symptom:** after adding a new package to `backend/pyproject.toml`'s
`dependencies`, the already-running `myace-backend` dev container (started
via `docker-compose.dev.yml`, which bind-mounts `backend/` for hot-reload)
crashes on reload with `ModuleNotFoundError`, even though the source code
change that imports it is correct and present in the container.

**Cause:** the bind mount syncs *source files*, not the installed package
set — `pyproject.toml` changing doesn't trigger a `pip install` inside an
already-running container. The container's `site-packages` is frozen as of
whenever the image was last built.

**Fix:** for local dev iteration, `docker exec myace-backend pip install
<package>` to unblock the running container immediately, then `docker
compose ... up -d --build` (or just restart the container) once you're done
iterating so the image itself picks up the new dependency for the next
person who builds it. Don't forget the actual fix is the `pyproject.toml`
change — the `pip install` inside the container is a dev-loop shortcut, not
a substitute for it. The image installs through the committed lock, so also
run `scripts/compile_backend_lock.sh` and commit `backend/constraints.txt`
(rule 46), or CI's lockfile-drift job fails.

## CI's `Backend (lockfile drift)` check fails after a dependency change

**Symptom:** a PR that edited `backend/pyproject.toml` (often a Dependabot
bump) fails the `Backend (lockfile drift)` job with
`backend/constraints.txt is stale` or `The backend dependency lock is missing`,
even though the tests themselves pass.

**Cause:** `backend/constraints.txt` pins the backend's exact Python package
versions and is generated from `pyproject.toml`. Changing one without
regenerating the other leaves them out of sync — a dependency bump that would
otherwise silently reach production unpinned. See
[AGENTS.md rule 46](../AGENTS.md#46-backend-dependencies-are-locked).

**Fix:** install `pip-tools==7.7.0` once (match the version CI's drift job
uses) and run `scripts/compile_backend_lock.sh` from the repo root, then
commit the updated `backend/constraints.txt` in the same PR. Never hand-edit
the lock; if the regenerated diff looks wrong, fix the `pyproject.toml` ranges
instead.

## Restoring from a backup dump

**Symptom:** the database is corrupted, accidentally dropped, or you need to
roll back to a known-good state. The `postgres-backup` sidecar has been
writing daily dumps to `./backups/`, but you've never actually tested the
restore path.

**Cause:** the backup sidecar only handles the *dump* side — there's no
automated restore mechanism. You need to run `pg_dump`'s inverse (`psql`)
manually.

**Fix:**
```bash
# 1. List available backups
ls -lh backups/

# 2. Restore a specific dump into the running Postgres container
gunzip -c backups/myace-<date>.sql.gz | \
  docker compose exec -T postgres psql -U myace myace
```

**Before you need it:** test this against a scratch Postgres instance (e.g.
`docker run --rm -e POSTGRES_PASSWORD=test postgres:16-alpine`) to confirm
the dump is valid end-to-end. An untested backup is not a backup.

**Gotcha — the backup sidecar uses the same `POSTGRES_PASSWORD` from `.env`
as the `postgres` and `backend` services.** If you change the password in
`.env` without rebuilding the stack, the backup container will fail to
authenticate on its next scheduled run. Restart the backup container after
any credential change: `docker compose restart postgres-backup`.

## `502 Bad Gateway` from nginx after a backend container restart

**Symptom:** after a `docker compose up -d --build` (or any operation that
recreates the backend container), the frontend returns 502s on every `/api/*`
request. The nginx error log shows `connect() failed (111: Connection refused)
while connecting to upstream`.

**Cause:** nginx resolves upstream hostnames at startup and caches the IP
address. When the backend container is recreated, Docker assigns it a new
internal IP — nginx still points to the old one, which no longer exists.

**Fix:** `frontend/nginx.conf` now uses a variable in `proxy_pass`
(`set $backend_upstream http://backend:8000;`), which forces nginx to resolve
DNS at runtime rather than caching at startup. If you add a new `proxy_pass`
directive elsewhere in the config, use the same variable pattern — a bare
`proxy_pass http://service:port;` will have the same caching problem.

**If you're running an older nginx.conf without the variable fix:** restart
the frontend container after any backend restart:
`docker compose restart frontend`.

## Wiki Sync Action fails with `repository '....wiki.git' not found`

**Symptom:** `.github/workflows/wiki-sync.yml` (`scripts/sync_wiki.py`) fails
on `git push` with `remote: Repository not found.` / `fatal: repository
'https://github.com/<owner>/<repo>.wiki.git/' not found`, even though the
repo's Wiki is enabled (`has_wiki: true`) and the workflow's `GITHUB_TOKEN`
has `contents: write`.

**Cause:** enabling the Wiki feature flag does not provision its git
backend. GitHub only creates a repo's `<repo>.wiki.git` repository the first
time a page is saved through the web UI's page editor. Before that, the
repo genuinely doesn't exist server-side — no `git push`, from CI or
otherwise, with any token, can create it first. This is a one-time,
UI-only bootstrap step; there's no REST/GraphQL API for it.

**Fix:** open `https://github.com/<owner>/<repo>/wiki`, click "Create the
first page," and save anything (even a one-line placeholder). Then re-run
the workflow (`workflow_dispatch`, or push another `docs/` change) — it
overwrites that placeholder with the real generated content. `sync_wiki.py`
detects this specific failure and prints this fix inline rather than a raw
traceback.

## My starter-pack content edit isn't showing up on an existing deployment

**Symptom:** you edit a file under `collections/base/` or
`collections/additional/` in this repo — e.g. add a `handoff_to:` field
to an existing agent, fix a typo in `orchestrator.md`, change a skill's
body — merge it, deploy, restart the backend... and the change is
nowhere to be found on an install that had already seeded that starter
collection before your change landed. A brand-new install (empty
database) picks up the edit just fine.

**Cause:** `seed_starter_collections()`
(`backend/app/services/seed_collections.py`) is idempotent by the stable
`seed://<collection_type>/<slug>` `git_url` at the **collection** level
only (AGENTS.md rule 25): an existing row is skipped before any artifact
is looked at, so its source files are never re-read. It was designed to
make repeated startups/restarts/replicas safe (never duplicate a seeded
pack), not to propagate in-place content edits to files it already
imported once. Adding a brand-new pack (a new slug in
`STARTER_COLLECTIONS` or `COMMUNITY_CONTRIBUTED_COLLECTIONS`) always
works, because that's a collection that's never existed before; editing an
*existing* one's files does not, because the collection row this check
keys off of already exists from the previous seed. (The `is_starter_pack`
flag itself *is* reconciled on each boot, so moving a slug between those
two maps reclassifies it in place.)

**Fix:** run the reconcile command from the backend container:

```bash
docker compose exec -T backend python -m app.scripts.reconcile_seeded_collections
docker compose exec -T backend python -m app.scripts.reconcile_seeded_collections --apply
```

The first is a dry run that prints which packs differ and how (added, removed,
duplicate, content). With `--apply` it adds what the files have, soft-deletes
what they dropped, collapses same-named duplicates and recomputes
`artifact_count`. `--update-content` additionally rewrites items whose text
changed on disk (overwriting any in-app edit to a seeded item), and
`--update-metadata` also rewrites each pack's `name`, `category`, `description`
and `relations` from the registry (the symptom: the library card still shows an
old description or category), and `--only <slug>` restricts the run to one pack. Only `seed://` collections are
considered, so a pack you built yourself is never touched. Details:
[deployment.md](deployment.md#reconciling-seeded-packs-after-a-content-change).

Do **not** reach for the older workaround of deleting the collection row and
restarting. Setups reference packs by id (`profiles.base_collection_id` and
`additional_collection_ids`), so a delete/reseed cycle leaves those setups
pointing at a row that no longer exists while the reseed creates a new one.
The reconcile path keeps ids stable, which is why it is the supported fix.

A single pack edit is not the only thing this catches: a long-lived deployment
accumulates every rename and addition that shipped after it was first seeded.
A real deployment had nine stale packs, including an editor agent that had
been renamed `docs-writer` → `technical-writer` upstream and a
`security-auditor` agent that collided with the base pack's same-named agent.
One reconcile run brought all 28 packs back in line.

A fresh install (or one where that specific pack has never been seeded
before) always reflects the current state of `collections/` in this repo,
since idempotency only ever short-circuits on a match.

## A compiled profile is missing a rule/skill/agent that's definitely enabled in one of its collections

**Symptom:** a profile combining a `base/` collection with one or more
`additional/` collections compiles successfully, but a specific agent,
skill, or rule you know is enabled just isn't in the output.

**Cause:** `compile_profile()` (`backend/app/services/compiler.py`)
deduplicates artifacts **by name alone**, across every collection in the
profile at once: `seen_names[canonical.name] = canonical`, iterated in
`[base_id] + additional_ids` order, so a later collection's artifact
silently replaces an earlier one that happens to share its exact name. Two
starter collections can define, say, an agent both named `security-auditor`
with materially different behavior (different handoff targets, different
scope) — compose them into one profile and only one survives.

**As of AGENTS.md rule 32, this is no longer completely silent**: the
compile response's `warnings` field carries a `name_collision`
`ValidationIssue` naming both collections and which one won —
`myace pull` prints it (yellow) after the file table, and
`TargetExporter.tsx` shows it in a dismissible panel above the file
output. If you're troubleshooting via the API/CLI/UI, check there first.
The steps below are for finding and *fixing* a collision in this repo's
own `collections/` source before it ships, which the warning alone
doesn't help with.

**Fix:** compare the artifact's name (skill: frontmatter `name:`;
agent/workflow: file stem; rule: `AGENTS.md` `##` heading text) against
every other collection in the profile:

```bash
grep -rn "^name:" collections/*/*/skills/*/SKILL.md | sort -t: -k3
```

If two collections do collide, rename the artifact in whichever collection
is the `additional/` one (see rule 29 in `AGENTS.md`) rather than the
`base/` one — base collections' own agents tend to be referenced by name
from other files in the same collection (e.g. `orchestrator.md`'s hardcoded
pipeline routing), so renaming there has a wider blast radius. This is also
why the shipped starter packs use `security-compliance-auditor` /
`security-audit-checklist` (in `additional/auditor`) and `technical-writer`
(in `additional/editor`) instead of names that would collide with
`base/software-engineer`'s `security-auditor` / `security-checklist` /
`docs-writer`.

## My handoff_to reference doesn't resolve (dangling_handoff)

**Symptom:** the compile response's `warnings` field carries a
`dangling_handoff` `ValidationIssue`, e.g. `"Agent 'orchestrator'
declares handoff_to 'reviewr', which is not present in the compiled
artifact set."` — or, in Pipelines
(`frontend/src/pages/OrchestrationGallery.tsx`), a node in the flow
diagram renders dashed/red with a "not found" badge instead of the
agent's normal card.

**Cause:** `handoff_to` (Epic 3.1/ADR-0010) is a plain list of agent
*names* — a string, not a foreign key — same tradeoff as
`Profile.additional_collection_ids` (see
[data-model.md](data-model.md)). Nothing enforces referential integrity
at write time: a typo in an agent's `handoff_to` frontmatter, a renamed
or deleted target agent, or a `handoff_to` pointing at an agent that
only exists in a collection *not* included in the current profile will
all produce the same symptom. `compile_profile()`'s dangling-handoff
pass (`backend/app/services/compiler.py::_check_dangling_handoffs`) only
catches this once the final, deduplicated, whole-profile artifact set is
known — the same reason it runs as a separate pass after the
per-collection dedup loop rather than inline with it (see AGENTS.md rule
32's extension for this field). A `handoff_to` target that's dangling
*within this specific profile* may resolve cleanly in a different
profile that happens to include the collection defining it.

**Fix:** compare the referenced name against every agent name available
across the collections you actually intend to compose into one profile
(not just the one collection the referencing agent lives in):

```bash
grep -rln "handoff_to" collections/*/*/agents/*.md
```

then check each `handoff_to` entry against the target agent's actual
file stem (agent name = file stem, same as `_parse_agent_file`). Like
`name_collision`, this warning is advisory only — compilation still
succeeds and produces every other file; only the file(s) whose
`handoff_to` prose depends on the missing agent are affected in
practice (nothing prevents the compiled output from shipping, since
`handoff_to` isn't consumed by any adapter's `translate()` today — it's
metadata for the Pipelines gallery/wizard, not the compiled file
content itself).

## The Pipelines diagram shows the agents but no connectors between them

**Symptom:** `/packs/pipelines`, or the composition wizard's preview at
`/packs/pipelines/new`, renders every agent as a card but draws no
handoff arrows at all — even though the same agent's `handoff_to` is
populated and `PipelineFlow.tsx`'s `layoutPipeline()` clearly returns
edges.

**Cause:** React Flow only draws an edge when both endpoint nodes expose
a handle it can anchor to (`getEdgePosition()` in `@xyflow/system`
returns `null` when `internals.handleBounds` is empty), and a *custom*
node type renders no handles unless it includes `<Handle>` itself.
`PipelineNode` was just a `<div>`, so every edge was silently dropped —
no console error in the shipped library version, just no arrows.

**Fix:** `frontend/src/components/PipelineFlow.tsx`'s `PipelineNode`
renders a `<Handle type="target" position={Position.Left}>` and a
`<Handle type="source" position={Position.Right}>`. Keep both when
restyling the node. Their inline `style` is deliberate: the library's
handle CSS ships inside `@layer xyflow` (v13+), which outranks Tailwind
utilities in this app's layer order, so utility classes won't resize or
recolor them. `PipelineFlow.test.tsx` guards against removing them.

## The Install zip download doesn't match the on-screen preview

**Symptom:** `/setups/:id/install` (TargetExporter.tsx) shows a compiled setup with
several files — e.g. `CLAUDE.md`, `.claude/agents/*.md`,
`.claude/skills/*/SKILL.md` — but clicking "Download as .zip" produces an
archive containing a single, often much larger, file (commonly `AGENTS.md`
from the Goose or OpenCode adapters, which merge everything into one file).

**Cause:** `handleDownloadZip()` in `frontend/src/pages/TargetExporter.tsx`
used to build its `POST /profiles/compile/zip` request body from the *live*
`selectedProfile`/`selectedTarget` dropdown state, not from `result.profile_id`/
`result.target` — the values that actually produced the on-screen preview.
Changing either dropdown after clicking Compile (e.g. comparing two target
frameworks) without clicking Compile again leaves the preview showing the
old result while silently changing what the zip endpoint gets asked to
compile, since the "Download as .zip" button stays enabled as long as
`result` is non-null — it doesn't require re-compiling first.

**Fix:** `handleDownloadZip()` now reads `result.profile_id` and
`result.target` for the request body, guaranteeing the zip always matches
what's rendered on screen regardless of subsequent dropdown changes. See
`TargetExporter.test.tsx`'s "downloads the zip for the compiled result, not
the live target dropdown" test, which reproduces the exact scenario (compile
with one target, switch the dropdown, download, assert the original target
was used) — any future change to this component should keep that test
passing rather than relying on manual reproduction.

## A moderator/admin logs in but the Moderation/System nav item is missing until they reload

**Symptom:** An account with `role="moderator"` or `role="admin"` (or
`is_admin=True`) logs in with email+password and the Settings group in the
sidebar (rule 38) only shows "Account" — no "Moderation"/"System". Reloading
the page (or logging out and back in via SSO instead) makes the item appear
immediately. `GET /api/v1/auth/me` returns the correct `role` the whole
time.

**Cause:** `POST /auth/login` (`login_with_password()` in
`backend/app/api/auth.py`) used to hand-build its response as
`UserRead(id=..., email=..., ..., is_admin=..., created_at=...)` and simply
never listed `role` — so it silently fell back to `UserRead`'s field
default, `"user"`, regardless of the account's actual role.
`AuthContext.login()` sets `user` straight from this response, so the
sidebar's `getSettingsGroup(user)` (`frontend/src/lib/navigation.ts`)
correctly finds `role !== 'moderator' && role !== 'admin'` and hides the
item — using stale, wrong data. It self-corrects on the next full page
load because `AuthContext`'s mount-time `refresh()` calls `GET /auth/me`
instead, which serializes the live `current_user` ORM row through
`response_model=UserRead` and gets `role` right.

**Fix:** `login_with_password()` now returns `UserRead.model_validate(user)`
instead of a hand-built `UserRead(...)` — see rule 39 in `AGENTS.md` for
why that's the right fix here specifically (and why returning the raw
`user` ORM object instead would have been a different bug: this route has
no `response_model`, so an unfiltered return would have leaked
`password_hash`/`totp_secret`/`reset_token_hash`). See
`backend/tests/test_role_management.py::TestLoginResponseIncludesRole` for
the regression coverage — it asserts on the `POST /auth/login` response
body directly, not a follow-up `/auth/me` call, since that's exactly the
distinction this bug hid in.

## The macOS `myace` binary is blocked by Gatekeeper (or exits with `Killed: 9`)

**Symptom:** on macOS, the first run of a downloaded `myace` binary is
blocked with "Apple could not verify … is free of malware that may harm your
Mac" or "… cannot be opened because the developer cannot be verified", or the
process dies immediately while the shell prints `Killed: 9` (exit status
`137`).

**Cause:** the release binaries are not signed with an Apple Developer
certificate — neither `.github/workflows/cli-build.yml` nor
`release-cli.yml` has a signing or notarization step. A browser download
carries `com.apple.quarantine`, which Gatekeeper enforces. `Killed: 9` is
the *other* signature problem: the ad-hoc linker signature PyInstaller
usually leaves on the binary was lost (a transfer or rewrite tool dropped
it), and the kernel SIGKILLs an unsigned/invalidly-signed arm64 binary. The
two symptoms have different fixes; `xattr` cannot supply a missing
signature.

**Fix:** for the Gatekeeper dialog, clear quarantine on the binary —
`xattr -cr ./myace` before moving it (or the asset filename for a browser
download), `sudo xattr -cr /usr/local/bin/myace` after installing, or
System Settings → Privacy & Security → **Open Anyway**. For `Killed: 9`,
re-sign it ad hoc: `codesign --force --sign - /usr/local/bin/myace`. See
[cli.md](cli.md#quick-install-binary-no-python-required).

## MCP tool calls all fail with `400 Invalid host header`

**Symptom:** Against a real deployment, every MCP tool that touches a pack
(`search_packs`, `get_pack`, `download_pack`, `list_targets`) returns
`{"error": "MyACE backend returned HTTP 400."}` — while `tools/list` works
fine and the public `install.md` URL returns data. CI is green.

**Cause:** The `mcp` container called `http://backend:8000`, so httpx sent
`Host: backend:8000`. A production backend runs `TrustedHostMiddleware` with
`TRUSTED_HOSTS` set to the public domain (AGENTS.md rule 27) and answers
`400 Invalid host header` to anything else. The MCP tests stub the backend
with `httpx.MockTransport`, which fakes the transport layer but not the
headers, so nothing in the suite could see it — `tools/list` needs no
backend call and `install.md` arrives through nginx with the correct Host,
which is why the endpoint looked healthy.

**Fix:** `BackendClient._forwarded_headers()` (`mcp/backend.py`) presents the
public host from `MCP_SITE_URL` on every backend call, and `build_app()` logs
a startup warning when that variable is unset. Do **not** "fix" it by adding
`backend` to `TRUSTED_HOSTS`: that widens a deliberate hardening boundary.
Verify changes to this area against a real deployment — a header change is
invisible to the stubbed tests.

## MCP `download_pack` returns a list of frameworks instead of files

**Symptom:** `download_pack(pack_id, target="claude")` returns prose like
"Choose a coding framework for …" with a list of `- \`claude-code\` — URL`
entries, sometimes as an MCP tool error reading `Expecting value: line 1
column 1`.

**Cause:** `install.md` deliberately answers `200 text/markdown` — not a 4xx —
for a target it does not recognise (a typo, a stale link, or a
`supported_targets()` alias like `claude`, which is never a valid compile
target; AGENTS.md rule 23). A client that unconditionally calls
`response.json()` either raises `JSONDecodeError` or, worse, hands that prose
back as `application/zip`.

**Fix:** check the content type before parsing or returning bytes
(`BackendClient.install()`, `mcp/backend.py`), and raise an error whose
message *is* the guidance, so the agent gets the target list. Use an id from
`list_targets()`, not an alias.

## A pack card or page shows an old description, category or "Works with" row

**Symptom:** after a release, a library card still shows last release's
description or category, a pack's "Works with" row lists fewer frameworks than
the product compiles to, or "Layers on / Pairs well with" is missing.

**Cause:** those live in the database, and the boot-time seed never re-reads a
pack it already imported (AGENTS.md rule 25). Item text is reconciled with
`--update-content`; the pack's own `name`, `category`, `description` and
`relations` need `--update-metadata`. The "Works with" row is derived from each
item's `compatibility:` list, so an adapter missing from those lists (the
`pi-dev` case) shows up as a framework missing from the row.

**Fix:**

```bash
docker compose exec -T backend python -m app.scripts.reconcile_seeded_collections
docker compose exec -T backend python -m app.scripts.reconcile_seeded_collections \
  --apply --update-content --update-metadata
```

The dry run prints each metadata difference as `~ metadata: field: old -> new`.
Take a dump first; metadata reconcile overwrites any in-app edit to those four
fields and never touches ratings, verification, moderation or ownership.

## The Preview install tab shows an error or no tab at all

- **No tab:** it is only offered for published, approved packs. A draft or
  unpublished pack, even your own, has no anonymous install route to call.
- **"Too large to preview":** the install route caps its response
  (`PACK_INSTALL_MAX_BYTES`, default 2 MiB). Use **Download zip** instead.
- **"Too many requests":** the route shares the storefront rate limit
  (`STOREFRONT_RATE_LIMIT`, per IP). Wait a minute.
- **MCP command missing:** it appears only when `/mcp/health` answers, i.e.
  the `mcp` compose profile is running (see
  [mcp.md](mcp.md)).

