# MyACE — AI Agent Maintenance Guidelines

This document defines the rules and conventions for AI coding agents (Claude Code, OpenCode, Codex, etc.) maintaining the MyACE codebase. It is the single source of truth for agent-facing rules and gotchas — `CLAUDE.md` imports this file (via Claude Code's `@AGENTS.md` memory-import syntax) and adds only genuinely Claude-Code-specific notes on top, so don't duplicate content there.

## What this is

MyACE ("My Agentic Coding Environment") makes AI agent configurations (rules, skills, agent definitions, workflows, model configs) portable across frameworks (OpenCode, Claude Code, Cursor, and others). It stores everything as a **Canonical Intermediate Representation (IR)** — Markdown with YAML frontmatter — and translates that IR into target-framework-specific files via adapters. See [docs/architecture.md](docs/architecture.md) for the full picture.

Three components:
- **`backend/`** — FastAPI + SQLModel API (Postgres in prod, SQLite for tests) that stores collections/artifacts/profiles and compiles profiles into target files.
- **`frontend/`** — React + Vite + TailwindCSS SPA (served by nginx in prod, proxies `/api/*` to the backend).
- **`cli/`** — Python Typer CLI (`myace`) that pulls compiled profiles from the server and can scan local config directories to import them.

## Commands

### Backend (from `backend/`)
```bash
pip install -e ".[dev]"          # install with dev deps
pytest                           # run all tests
pytest tests/test_adapters.py    # run one test file
pytest tests/test_adapters.py::test_name -v   # run a single test
ruff check .                     # lint
mypy app                         # type check (strict mode; advisory in CI — see rule 1)
alembic revision --autogenerate -m "description"   # new migration
alembic upgrade head              # apply migrations
```
Tests use SQLite (`aiosqlite`) via `tests/conftest.py`, not Postgres — no running DB needed to run the suite. The `db_session` fixture spins up a fresh in-memory SQLite engine per test and overrides the `get_session` FastAPI dependency to point at it (`app.dependency_overrides[get_session]`); any test that exercises an authenticated route should depend on `async_client` (which itself depends on `db_session`), not construct its own client. Requires `greenlet` installed (a runtime dependency of SQLAlchemy's async engine, listed explicitly in `pyproject.toml` since it isn't pulled in automatically by `sqlmodel`/`asyncpg`).

### Frontend (from `frontend/`)
```bash
npm install
npm run dev       # Vite dev server on :5173, proxies /api to :8000
npm run build     # tsc -b && vite build
npm run lint       # eslint .
npm run test       # vitest
```
`npm run dev`'s proxy target (`vite.config.ts`) is `http://localhost:8000`, not the Docker-network hostname `backend` — the frontend's Docker image always serves a static nginx build (see `docker-compose.yml`), so this proxy is only ever exercised by `npm run dev` running on the host, per `docker-compose.dev.yml`'s own comment. Run `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d` first so the backend is reachable on `localhost:8000`, then `npm run dev` separately for HMR.

### CLI (from `cli/`)
```bash
pip install -e ".[dev]"
pytest
myace --help
```

### Full stack (Docker)
```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
docker compose exec backend alembic upgrade head
```
Dev stack: frontend on `:80`, backend on `:8000` directly, home dir mounted at `/host-home` (needed for the scanner to reach host config dirs like `~/.claude`, `~/.config/opencode`). See the compose file table in [docs/deployment.md](docs/deployment.md#compose-files) for the dev/prod override layering.

## Repository Architecture Rules

### 1. Strict Typing Standards

**Backend (Python):**
- All function signatures MUST include type annotations.
- Use `SQLModel` models for all database entities.
- Use `Pydantic v2` for all API request/response schemas.
- Never use `Any` or `dict` without a concrete type parameter.
- Use `X | None` (PEP 604), not `Optional[X]` — enforced by ruff's `UP` rules (`backend/pyproject.toml`), which run in CI.
- **`mypy --strict` is advisory, not a gate.** CI runs `mypy app || true`
  (`.github/workflows/ci.yml`), so a type error reports but never fails the
  build — treat the rules above as review standards, not something the build
  enforces. Measured at the time of writing (mypy 2.4.1): **117 errors across
  18 files**.
  The large majority are SQLAlchemy/SQLModel stub artifacts, not real defects:
  `type-arg` on bare `dict`, `attr-defined`/`union-attr` on column expressions
  mypy resolves as plain Python scalars (e.g. `Collection.avg_rating.desc()`
  read as `float.desc()`, and `.is_starter_pack.is_()` as `bool.is_()` — the
  same class rule 37 documents for a `date` column), and `arg-type` on
  `.join(... == ...)`. ~76 are missing return annotations, mostly on route
  handlers whose shape is already pinned by `response_model=`. Making this a
  gate means clearing that backlog first — a deliberate, separate project, not
  a drive-by change. Annotating a helper's return type clears its own
  `no-untyped-def` error, but the `attr-defined`/`union-attr` ones on the same
  lines persist — mypy still evaluates `Collection.avg_rating.desc()` as
  `float.desc()`, so those need a narrowly-scoped `# type: ignore[...]` with a
  comment, exactly as rule 37 does for the `date` column. Don't assume an
  annotation fixes them. The one deliberate `Any` in the backend is
  `freshness.py`'s `stale_collections_query() -> Any`: `select(Entity)`
  resolves through SQLModel's stubs to a scalar-select generic with no
  cleanly importable name, so naming it precisely is not worth the coupling.

**Frontend (TypeScript):**
- All function parameters and return types MUST be annotated.
- Use `interface` over `type` for object shapes.
- Define shared types in `src/types/` matching backend Canonical IR.

### 2. Database Migration Rules

- Every schema change requires an Alembic migration.
- Migrations must be reversible (`downgrade()` defined).
- Never modify a committed migration — create a new one.
- Name migrations descriptively: `add_profile_visibility_column`.

### 3. Target Adapter Structure

Each adapter in `backend/app/adapters/` MUST implement:

```python
class BaseAdapter(ABC):
    @abstractmethod
    def adapter_name(self) -> str: ...

    @abstractmethod
    def expected_paths(self) -> list[str]: ...

    @abstractmethod
    def translate(self, artifacts: list[CanonicalArtifact]) -> dict[str, str]: ...
```

- `translate()` returns a dict of `{filename: file_content}` for the target framework.
- `expected_paths()` (added Phase 4, rule 35) returns this adapter's conventional local file/directory names, used by the local setup audit — must match what `translate()` actually writes.
- Adapters are stateless — all state lives in the composition engine.
- **Artifact text is untrusted — escape it where an adapter embeds it.**
  Names, descriptions and bodies are user-controlled (and public
  collections are readable by other users). Use
  `safe_path_component(artifact.name)` (`backend/app/adapters/base.py`) for
  any name that becomes part of an output path — otherwise `../../.bashrc`
  becomes a traversing zip entry — and `yaml_scalar()` for any value
  written into a hand-built `key: value` frontmatter line (adapters that
  use `yaml.safe_dump` already get this for free). TOML output
  (`codex_cli.py`) goes through its `_toml_string`/`_toml_multiline_body`/
  `_toml_key` helpers; never interpolate artifact text into TOML directly.
  `model_config` artifacts named `mcp:<name>` are MCP servers, not models:
  adapters with no MCP config (Aider, Codex, Pi) skip them.

### 4. API Versioning

- All routes are prefixed with `/api/v1/`.
- Breaking changes require a new version prefix (`/api/v2/`).
- Backward-compatible additions are allowed within a version.

### 5. Canonical IR Schema

The Canonical Intermediate Representation is the single source of truth:

```yaml
type: rule | skill | agent | workflow | model_config
name: str
version: str (semver)
target_compatibility: list[str]
priority: int (0-100)
tags: list[str]
description: str
body: str (markdown)
```

### 6. Testing Requirements

- Backend: pytest with httpx AsyncClient for API tests.
- Frontend: Vitest + React Testing Library for component tests.
- CLI: pytest with Typer CliRunner for integration tests.
- Minimum coverage: 80% for new code.

### 7. Git Workflow

- Branch from `main`: `feat/description`, `fix/description`, `chore/description`.
- Commits follow conventional commits: `feat:`, `fix:`, `chore:`, `docs:`.
- PRs merge on green CI. There is currently **no required approving review**
  — branch protection sets `required_approving_review_count: 0` because the
  project has a single maintainer (see `CONTRIBUTING.md`). If that changes,
  enable a required review and update this rule with it.
- **`main` is protected** — the four required status checks must pass, stale
  reviews are dismissed on new pushes, and force-pushes are blocked. Never
  push directly to `main`; always work from a feature/fix/chore branch.

### 8. Scanner Module (CLI + Backend)

Two parallel scanner implementations exist — keep them in sync:

- `cli/myace_cli/scanner.py` — used by `myace import` CLI command
- `backend/app/services/scanner.py` — used by `POST /api/v1/collections/scan` endpoint

Both MUST support scanning these directory structures:

| Directory | File Pattern | Artifact Type |
|-----------|-------------|---------------|
| `skills/<name>/` | `SKILL.md` | `skill` |
| `agents/` | `*.md` | `agent` |
| `commands/` | `*.md` | `workflow` |
| root | `AGENTS.md` (## sections) | `rule` |
| root | `opencode.json` (models + MCP) | `model_config` |

The backend scanner includes Docker path resolution (`/host-home/` mount, broken symlink handling).

The backend scanner additionally supports scanning a Git repository (`scan_git_repository()` — shallow clone to a temp dir, then delegates to the same directory-scanning logic). This is **web-only**: the CLI's `myace import` still only accepts `--path`. If you add git-source support to the CLI, keep its artifact discovery in sync with both existing scanners per the table above.

Backend scans are **confined**, and the git path has its own limits — keep
all of it if you touch `scanner.py`: `_resolve_path()` `resolve()`s before
checking `settings.scan_root` (a lexical check lets `/host-home/../etc`
through); `_scan_tree()` skips any file whose symlink-resolved path leaves
its `confine_to` root (`scan_root` for local scans, the temp clone for git
scans — a hostile repo can't commit `agents/x.md -> /etc/passwd`);
`scan_git_repository()` confines to its own clone (it does *not* go through
`scan_root`), rejects `subdirectory` values that leave the clone, rejects
hosts resolving to non-public addresses (SSRF), disables HTTP redirects via
`GIT_CONFIG_*` env (GitPython blocks `--config` as unsafe), and caps the
clone at `settings.git_clone_timeout_seconds`. It is blocking, so the route
calls it via `asyncio.to_thread`.

`backend/app/services/github_export.py` is the inverse: converts canonical artifacts back into this same directory layout and pushes them to a GitHub branch + PR via the REST API. Keep `artifacts_to_files()` (export) and the scanner's parsers (import) symmetric — a collection exported to GitHub should scan back to the same artifacts.

### 9. Compose File Strategy

Three compose files with layered overrides:

| File | Purpose |
|------|---------|
| `docker-compose.yml` | Base — publishes **no** host ports; layer dev/prod (or your own `ports:` override) on top |
| `docker-compose.dev.yml` | Dev — adds `:8000` for backend, mounts `~/` to `/host-home/`, CORS for Vite |
| `docker-compose.prod.yml` | VPS — removes host ports, attaches external proxy network via `PROXY_NETWORK` |

- **Deploy with `scripts/deploy.sh`, not by hand.** It classifies the diff into
  the steps a change needs (backend restart vs image rebuild, migration,
  frontend/mcp rebuild, reconcile), backs up first, gates reconcile behind a
  human reading the dry run, and verifies that users, ratings, verifications,
  tokens and settings are unchanged. Its classification is the part tests cover
  (`tests/test_deploy_script.py`, via `--plan-only`): if you add a path that
  needs a deploy step (a new bind mount, a new image), teach `classify()` and add
  a test. Never auto-run it on merge; see
  [deployment.md](docs/deployment.md#deploying-updates).
- **The `mcp` service is opt-in** (`profiles: ["mcp"]` in
  `docker-compose.yml`), so a self-hoster who does not want a public MCP
  surface never runs it. It has no `env_file` and no database — only
  `MCP_BACKEND_URL`, `MCP_SITE_URL` and the DNS-rebinding allow-list — and it
  is reachable only through the frontend's `location /mcp`. Without the
  profile, that location 502s and the rest of the site is unaffected. See
  rule 43 and [ADR-0018](docs/adr/0018-public-read-only-mcp-server.md).

Usage: `docker compose -f docker-compose.yml -f docker-compose.<layer>.yml up -d`

- **`PROXY_NETWORK` is real now**: `docker-compose.prod.yml` names its
  external network `${PROXY_NETWORK:-proxy-net}`. Only `frontend` joins it —
  the backend stays private and `/api/*` rides the frontend's nginx — so
  there is no separate API hostname to proxy.
- **The prod layer mounts `./backend:/app:ro`.** The base file bind-mounts
  the host checkout over the image's code (dev hot reload); prod keeps that
  (a deploy that does `git pull && docker compose up -d` without
  `--build` still picks up new code) but read-only. Don't remove the mount
  from the base file without checking how the VPS deploys.
- **nginx security headers live in `frontend/security-headers.conf`**,
  `include`d at server level *and* inside every location that declares its
  own `add_header` — nginx drops inherited `add_header`s in a location that
  sets any, which silently stripped the CSP/X-Frame-Options from the SPA
  shell. A new `location` with an `add_header` must include it too.
- **The backend image installs runtime dependencies only** (`pip install
  -e .`, no `[dev]`); tests/lint run from the host. Both images carry an
  informational `HEALTHCHECK` that nothing `depends_on`.
- **The backend image's `FROM python:X-slim` must be a version CI actually
  runs the suite on.** Shipping an interpreter the tests never ran against
  means a green build says nothing about the image that serves traffic — a
  Dependabot PR that edits only that `FROM` line is exactly how that happens.
  CI therefore has two backend jobs: the required `Backend (pytest, ruff)`
  job stays on the `requires-python` floor (3.12), and `Backend (pytest,
  ruff, Python 3.15)` runs the same steps on the shipped version. A Python
  bump moves `backend/Dockerfile` and that job's `python-version` together,
  in one PR. Don't convert the existing job into a matrix to avoid the
  duplication: GitHub appends matrix values to check-run names, so the
  required `Backend (pytest, ruff)` check would stop being reported and every
  PR would sit at "Expected — Waiting for status to be reported". Raising
  `requires-python` itself is a separate compatibility decision (the CLI's
  PyInstaller release builds run on 3.12), not part of a routine image bump.

### 10. Security Rules

- Never log tokens, secrets, or PII.
- All database IDs are UUIDs, not auto-increment integers.
- API keys are hashed with bcrypt before storage.
- OIDC state parameters use cryptographically random nonces.
- OIDC authorization code flow uses PKCE (S256) — `code_verifier` is stored
  in the session, `code_challenge` is sent with the authorize redirect. Never
  skip PKCE when adding a new OIDC provider.
- **`auth_callback()` must explicitly forward the stashed `code_verifier`.**
  Authlib only auto-manages PKCE (generating and replaying the verifier via
  its own session-backed state) when `code_challenge_method` is set on the
  client *at registration time*. This codebase passes `code_challenge`/
  `code_challenge_method` per-request to `authorize_redirect()` instead (so
  the same generic client works for all three providers), which means
  Authlib's internal state never contains a verifier — `auth_callback()`
  must `request.session.pop("code_verifier", None)` and pass it explicitly
  to `client.authorize_access_token(request, code_verifier=code_verifier)`.
  Omitting this doesn't fail locally against mocked tests; it 500s against
  every real provider at the token-exchange step with a PKCE mismatch
  error, since nothing else in the request/response cycle surfaces the
  problem until a provider actually validates a real `code_challenge`
  against a missing `code_verifier`.
- **GitHub is plain OAuth2, not OIDC — it needs an explicit `userinfo_endpoint`
  and provider-specific field mapping.** `get_oauth_client()`
  (`backend/app/core/security.py`) must register GitHub with
  `api_base_url`/`userinfo_endpoint` set to `https://api.github.com/` /
  `https://api.github.com/user` — there's no discovery document for Authlib
  to find `userinfo_endpoint` from, so omitting it makes
  `client.userinfo()` raise `KeyError: 'userinfo_endpoint'`. GitHub's
  `/user` response also doesn't use OIDC claim names (`id` not `sub`,
  `login`/`avatar_url` not `preferred_username`/`picture`), and `email` is
  null unless the user made one public *even with the `user:email` scope
  granted* — the real address lives at `/user/emails`, which
  `auth_callback()` falls back to via `_fetch_github_primary_email()`. Any
  new non-OIDC provider needs this same explicit-endpoint-plus-field-mapping
  treatment, not the generic `sub`/`email`/`name`/`picture` path that works
  for true OIDC providers (Google, generic OIDC).
- Every route (except `/health` and the auth entry points listed in rule 13) requires `Depends(get_current_user)` — never accept a client-supplied `owner_id`/`user_id` as the source of truth for who's making the request. Ownership on create always comes from `current_user.id`.
- The GitHub PR export endpoint (`POST /collections/{id}/export/github`) takes a `github_token` in the request body, uses it for that single request only, and never persists or logs it — same rule as any other token, just worth calling out since it's user-supplied per-request rather than stored server-side.
- **Registration must never authenticate without a password.** The
  `/auth/register` endpoint returns a fake `UserRead` (with a random UUID)
  when the email already exists, to prevent both user enumeration and
  authentication bypass. Never set `request.session["user_id"]` or return
  the real user row in the duplicate-email path.
- **Bound bcrypt verification loops.** When matching a Bearer token against
  stored hashes, cap the candidate list at 10 before iterating — prevents
  DoS via crafted tokens that share a prefix with many active tokens.
- **Use `Literal` types for constrained string fields.** `artifact_type`,
  `source_type`, and `target` use `Literal` to reject invalid values at the
  schema validation layer (422) rather than at the business logic layer
  (400). Add `Literal` to any new field that has a fixed set of allowed
  values.

- **SSO links to an existing account by email only when the provider
  vouches for it.** `auth_callback()` requires OIDC `email_verified`
  (GitHub's addresses are verified-only by construction) before attaching
  an `oidc_sub` to a pre-existing user, never re-points an account that is
  already linked to a different `(provider, sub)`, and honours
  `SystemSettings.allow_registration` before creating a brand-new SSO user
  (`_registration_allowed()`, shared with `/auth/register`). Registration
  itself is unverified, so without this an attacker could pre-register a
  victim's address and ride the link. Known, accepted gap: an SSO login
  does not apply the account's local TOTP — the IdP is trusted for that.
- **Credential-guessing routes carry `@auth_limiter.limit(...)`**:
  `/auth/login`, `/register`, `/forgot-password`, `/reset-password` use
  `settings.auth_rate_limit` (10/minute per client IP) and
  `/login/mfa`, `/me/mfa/totp/verify|disable` use `settings.mfa_rate_limit`
  (5/minute — a TOTP code is only 6 digits). Same in-memory, per-process
  caveat as rule 36. `tests/conftest.py` switches `auth_limiter` off for
  every test (they log in far more often than the limit) — a test of the
  limiter itself must turn it back on and `reset()` it.
- **One-time codes and the MFA login token travel in the JSON body**, not
  the query string (access logs, browser history): `{"code"}` for
  `/me/mfa/totp/verify|disable`, `{"mfa_token", "code"}` for `/login/mfa`.
  The old query parameters are still accepted as a deprecated fallback so
  existing clients don't break; new clients must use the body.
  `/me/mfa/totp/setup` 400s if MFA is already enabled — it must never
  silently replace an active secret.
- **`mfa_forced` is enforced at login, for password and SSO alike.** With the
  MFA feature on and System Settings → Force MFA enabled, an account with no
  enrolled TOTP factor gets **no session** from either `login_with_password()`
  or `auth_callback()` — only a scoped enrolment challenge, which it must
  complete via `POST /me/mfa/totp/setup` + `.../verify` before entering the
  app. `mfa_forced` is deliberately inert while `mfa_enabled` is off:
  `setup_totp()` refuses to run then, so enforcing it alone would lock every
  unenrolled account out with no way to comply. Enabling Force MFA is a
  deliberate operator decision, never a side effect of upgrading. The MFA
  login token is single-use (`users.mfa_token_used_hash`) and a TOTP code
  cannot be replayed inside its 30-second step (`users.last_totp_counter`).
- **`DELETE /doc-cache/{id}` is admin-only** — the cache is one global
  resource shared by every user, not owned by whoever fetched it.
- **Frontend transitive security pins live in `frontend/package.json`'s
  `overrides`, never a hand-edited lockfile.** When a Dependabot alert on a
  transitive frontend dep needs a version outside its parent's semver range
  — e.g. `postcss-selector-parser`, patched only at `7.x`, under
  `tailwindcss@3.4`'s `^6`, or `minimatch`, patched only at `11.x` while
  `eslint@10`/`@typescript-eslint` declare `^10` — pin it there and prove it
  with a byte-identical CSS-output diff (a JS-only pin instead proves out
  through the forced major's changelog plus `npm run lint`/`vitest`/`build`).
  There is no `npm audit` gate in CI, so that proof is the verification.
  Never remove an existing override; it re-opens the alert it was added to
  close, and keep its floor at the newest patched release — `minimatch`'s pin
  went `11.0.1` → `11.0.7` because a later advisory covered `11.0.0`–`11.0.6`.
  See
  [debugging.md](docs/debugging.md#a-dependabot-security-alert-on-a-transitive-frontend-dependency-wont-clear).
- **Frontend TypeScript is capped at 6.0.x.** `typescript-eslint@8` peer-
  requires `typescript >=4.8.4 <6.1.0`; TypeScript 7 (the Go-native
  compiler) has no compatible release yet. `.github/dependabot.yml`
  therefore ignores `typescript` `7.x` — remove that ignore only after
  `typescript-eslint` supports TS 7. See
  [debugging.md](docs/debugging.md#a-dependency-is-stuck-on-an-old-major-even-though-dependabot-keeps-running).

### 11. Artifact Response Serialization

`Artifact.tags` and `Artifact.target_compatibility` are stored as JSON-encoded `Text` columns, but `ArtifactRead` (and `CanonicalArtifact`) declare them as `list[str]`. Never return a raw SQLModel `Artifact` row from an API route — FastAPI's response validation will 500 (`ResponseValidationError`) on any row with actual tags/compatibility data. Always convert through `_artifact_to_read()` in `backend/app/api/collections.py` (or `_db_to_canonical()` in `backend/app/services/compiler.py` for the compiler path), which `json.loads()` both fields first.

### 12. Frontend React Query Cache Keys

When two components fetch the same resource with different filters (e.g. an unfiltered list vs. a `visibility=public` list), give them distinct query keys — fold the filter into the key, e.g. `['collections', { visibility: 'public' }]`. Reusing a bare `['collections']` key for differently-filtered queries causes cache collisions: whichever query resolves first silently overwrites the cached data for every other component using that key, and the wrong data can appear during client-side (non-reload) navigation.


- **Concrete case, fixed:** `CollectionDetail.tsx` (`include_disabled: true`)
  and `ProfileDetail.tsx`/`ProfileComposer.tsx` (`include_disabled: false`)
  all fetch a collection's artifacts. Every one now folds the filter into
  its key (`['artifacts', cid, { include_disabled: … }]`); invalidating the
  bare `['artifacts', cid]` prefix still hits all of them.
  `src/pages/ArtifactQueryKeys.test.tsx` pins this — a new page fetching
  artifacts needs the same, not a bare `['artifacts', id]`.

### 13. Authentication & Authorization

- **Two auth mechanisms, one dependency.** `get_current_user` (`backend/app/core/deps.py`) accepts either a session cookie (`request.session["user_id"]`, web UI) or a Bearer API token (CLI). Public routes are the explicit exception list: `/health`, `/auth/register`, `/auth/login`, `/auth/login/mfa` (completes a login the caller already passed the password step of, via a signed 5-minute `mfa_token`), `/auth/logout` (clears the caller's own session; nothing to protect), `/auth/forgot-password` and `/auth/reset-password` (the caller can't be logged in — a signed one-hour reset token is the credential), `/auth/login/{provider}`, `/auth/callback/{provider}`, `/auth/providers`, `POST /demo/compile` (rule 36), and the eight anonymous public reads: the six `GET /api/v1/collections/community*` storefront reads (ADR-0014, rule 42; the sixth, `/community/topics`, maps pack id to derived topics and must stay registered above `/community/{collection_id}`, rule 16), `GET /api/v1/collections/community/{id}/install.md` (ADR-0018), and `GET /api/v1/frameworks` — each a deliberate, narrowly-scoped exception rather than a precedent for public routes in general. Everything else requires it.
- **Authorization is ownership + visibility, not per-route roles.** Use `authorize_access()` (single resource) and `owner_or_public_clause()` (list endpoints) from `backend/app/core/authz.py` — don't hand-roll owner checks. `authorize_access` 404s (not 403s) on denial, matching the rest of the codebase's convention of not revealing a resource's existence to someone who can't see it. `current_user.is_admin` bypasses both.
- **`Artifact` has no `owner_id` of its own.** Authorize against its parent `Collection` — load the collection first, call `authorize_access` on that, then proceed.
- **Bulk/cross-resource operations need a check per resource touched.** `bulk_export_artifacts`'s target collection needs its own write-check independent of the source collection's read-check — don't assume checking one resource covers every resource an endpoint touches.
- **No more placeholder users.** `backend/app/services/placeholder_user.py` is gone. If you're tempted to special-case a nil/empty `owner_id`, that's a sign the route is missing `Depends(get_current_user)`.
- **Admin-on-another-user actions never touch the caller's own row.** `PATCH /auth/users/{id}?is_active=<bool>` and `DELETE /auth/users/{id}` (`backend/app/api/auth.py`) both 400 if `user_id == current_user.id` — self-service account changes go through `/auth/me`/`DELETE /auth/me` instead. This isn't just a UX nicety: it's what guarantees these two routes can never lock out every admin, since the caller (`require_admin` + `get_current_user`'s active-only filter) is always a distinct, active admin — don't add a separate "last admin" counting check on top, it would be dead code.
- **`DELETE /auth/users/{id}` mirrors `DELETE /auth/me`'s cascade exactly** (soft-deactivate owned collections, soft-delete owned profiles, deactivate API tokens — see `_deactivate_owned_resources()`). If you change one, change the other, or extract further shared logic rather than letting them drift.

### 14. Documentation Maintenance

This project maintains documentation for two audiences, and both are kept up to date in the same PR as the code they describe — not as follow-up cleanup:

- **Human documentation**: `README.md` (what MyACE is, how to run it, public-facing) and `docs/` (deep dives — see [`docs/README.md`](docs/README.md) for the full index: architecture, data model, invariants, ADRs, debugging, extending).
- **Agentic documentation**: this file (`AGENTS.md`) and `CLAUDE.md` (terse, enforceable rules and gotchas for AI coding agents working in this repo).

Concretely, before you consider a change done:

- **New route, model field, or config setting** → update the relevant table in `README.md` and, if it changes the data model or an invariant, `docs/data-model.md`/`docs/invariants.md`.
- **New non-obvious pattern, gotcha, or convention** → add a numbered rule here (or to `CLAUDE.md`) *and* a corresponding entry in `docs/debugging.md` if it's the kind of thing someone will hit and need to search for.
- **A decision that's expensive to reverse or could reasonably have gone another way** (a new auth mechanism, a data model shape, a deployment change) → write an ADR in `docs/adr/` — see [`docs/adr/README.md`](docs/adr/README.md) for when and how.
- **A rule or doc becomes stale** (the code changed, the doc didn't) → fix it in the same PR, don't leave it for later. A stale doc is worse than no doc, because it's actively misleading.
- **Removing a feature or file** → grep for it across `README.md`, `AGENTS.md`, `CLAUDE.md`, and `docs/` before considering the removal complete; dangling references to deleted code are a common way this drifts.

If you're an AI agent and you're not sure whether a change is "documentation-worthy," err toward writing the one or two sentences — it's cheap now and expensive to reconstruct later.

- **The GitHub Wiki is a generated mirror of `docs/`, never a second copy to
  maintain by hand.** `.github/workflows/wiki-sync.yml` runs
  `scripts/sync_wiki.py` on every push to `main` that touches `docs/**`,
  republishing the human-facing subset of `docs/` (architecture, data model,
  invariants, extending, debugging, deployment, CLI, backups, CI drift
  check, ADRs, adapter research — see the page
  map in `scripts/sync_wiki.py`) as Wiki pages with rewritten links/images.
  `docs/plans/*.md`, `AGENTS.md`, and `CLAUDE.md` are deliberately excluded
  — they're design records and agent rules, not visitor-facing reference
  docs. **Never edit a Wiki page directly** — it will be silently
  overwritten by the next sync; edit the source file in `docs/` instead and
  let CI republish it, same as every other doc in this rule.
- **A repo's Wiki git backend doesn't exist until a page has been created
  through the web UI at least once**, even with `has_wiki: true` — no
  amount of `git push` (including this sync) can bootstrap it first. See
  [debugging.md](docs/debugging.md#wiki-sync-action-fails-with-repository-wikigit-not-found)
  if the sync Action fails with `repository '....wiki.git' not found`.

### 15. Soft-Delete Rule

- **Never hard-delete user data.** Artifacts, profiles, and doc cache entries
  use soft-delete (`deleted_at = datetime.now(UTC)`) instead of
  `session.delete()`. Collections use `is_active = False`. API tokens use
  `is_active = False`. Every list/get query must filter out soft-deleted
  rows (`deleted_at == None` or `is_active == True`). If you add a new
  resource type, use soft-delete — never hard-delete.

### 16. Community Collections Route Ordering

- **Static `/community` routes must be registered before the dynamic
  `/{collection_id}` route** in `backend/app/api/collections.py`. FastAPI
  matches routes by registration order, and "community" looks like a UUID
  path parameter — if `/{collection_id}` comes first, all `/community/*`
  GET requests fail with a 422 UUID parse error. The fix is registering
  `/community`, `/community/top`, and `/community/categories` above
  `get_collection`.

### 17. Import Updates download_count

- **`POST /{collection_id}/import` must increment `download_count` on the
  source collection.** This is the only place `download_count` is written
  (it's never set by publish — that only sets `published = True`). If you
  add another import-like operation for community collections, update the
  counter there too.

### 18. Publish Goes Through Moderation, Not a GitHub PR — and Is Unrelated to Starter Packs

- **The publish UI is now the four-step wizard at `/packs/:id/publish`
  (`frontend/src/pages/PublishPack.tsx`)** — it PATCHes pack metadata
  (including `license`) and then calls `POST /collections/{id}/publish`,
  showing the Draft → In review → Approved / Changes requested →
  Unpublished tracker from `components/PublishStatusTracker.tsx`. The owner's
  inline edit/bulk tools moved to `/packs/:id/manage` so the unified pack
  detail (`/packs/:id`) has the same layout for every pack.
- **Packs have no `tags` column** (tags live on items). The wizard
  deliberately has no pack-tag field; adding one needs a migration, not a
  form field.
- **`POST /{collection_id}/publish` only submits for review — it is not a
  self-serve publish anymore.** It moves `Collection.moderation_status`
  from `draft`/`denied`/`unpublished` to `submitted` (409 otherwise) and never touches
  `published`/`visibility`. The *only* code path that sets
  `published=True` (Community listing) is
  `POST /moderation/{collection_id}/approve` (moderator/admin only, via
  `require_moderator_or_admin` — never `authorize_access`, whose
  owner-bypass would let an owner approve their own submission).
  `GET /collections/community` still filters on
  `published=True AND is_active=True`, but that predicate is only ever
  true for `moderation_status="approved"` rows now.
- **`visibility="public"` is a separate, owner-controlled flag — link
  sharing, not Community listing.** The collection page's Share dialog
  PATCHes `visibility` directly (`CollectionUpdate`), and that is
  deliberate: a `public` collection is readable by any signed-in user who
  has its ID (and usable in their profiles, see rule 13), but it never
  appears in `/collections/community`, can't be rated or commented on, and
  is not "published" — all of which still require `published=True` /
  `moderation_status="approved"` via the moderation flow. Don't add a
  moderation gate to the `visibility` PATCH, and don't treat `visibility`
  as evidence a collection was reviewed. See
  [ADR-0008](docs/adr/0008-collection-moderation-state-machine.md) for the
  full state machine and rule 30 below for the role that gates it.
- **This still isn't a GitHub PR.** The old self-serve flow described in a
  previous version of this rule (`app/services/publish.py`, removed) opened
  a GitHub PR against this repo's `collections/` folder with UI copy
  promising "an admin will review and approve" — it didn't actually gate
  anything, the DB flag flipped regardless of the PR's fate, so that
  review step was fake. The moderation queue described above is the real
  version of that promise: an actual DB-state gate, enforced server-side,
  with no GitHub involvement. Don't reintroduce a PR-based publish flow.
- **The starter-pack set (rule 25) is a completely separate, one-directional
  thing.** It's a fixed list hand-maintained in this repo's `collections/`
  directory, changed via the normal branch → PR → CI → merge → deploy
  workflow (by a human or an agent working in this repo), and picked up by
  `seed_starter_collections()` on backend boot — seeded straight to
  `moderation_status="approved"`, never routed through the queue. Nothing
  a user publishes through the API ever flows into it automatically.
- **`approved` can move to `unpublished`, post-hoc, via
  `POST /{collection_id}/unpublish`** — callable by the collection's owner
  *or* a moderator/admin (unlike `publish`/`approve`/`deny`, this one
  deliberately isn't owner-vs-moderator exclusive). Sets
  `published=False`, `visibility="private"`, reuses `moderation_reason`/
  `moderated_at`/`moderated_by`. This doesn't reopen ADR-0008's
  self-approval question — there's still no path back to `approved`
  except a fresh `publish` + moderator approval. See
  [ADR-0013](docs/adr/0013-post-hoc-unpublish.md) and rule 40.

### 19. Admin-Editable Secrets Must Go Through `app/core/crypto.py`

- **Any secret an admin can enter via System Settings (SMTP password, OAuth
  client secrets) must be encrypted before it touches the database** — use
  `encrypt_secret()`/`decrypt_secret()` from `backend/app/core/crypto.py`
  (Fernet, keyed by `settings.settings_encryption_key`). See
  [ADR-0006](docs/adr/0006-encrypted-admin-editable-secrets.md).
- Follow the established shape: the "Update" Pydantic schema takes a
  plaintext, write-only field (e.g. `smtp_password`); the route handler
  encrypts it into the `_encrypted` DB column; the "Read" schema exposes
  only a computed `{field}_set: bool`, never the encrypted value itself.
  `system_settings.py`'s `SystemSettingsRead.from_settings()` is the
  reference implementation.
- `get_effective_*_config()` helpers in
  `backend/app/services/effective_settings.py` are where "DB value
  overrides env var if non-empty, else env var" is resolved — new
  admin-editable config should extend that module rather than re-deriving
  the precedence rule inline at each call site.

### 20. OAuth Clients Are Rebuilt Per-Request From Effective Config, Not Registered Once at Import

- **`security.py` no longer holds a module-level `oauth` singleton.**
  `get_oauth_client(provider, config)` builds (or returns a cached) Authlib
  remote app from the provider's *effective* config (DB override merged
  over env — see rule 19), keyed by a fingerprint of that config. This is
  what lets a credential saved via System Settings take effect on the next
  login/callback request without restarting the backend.
- Authlib's `OAuth.create_client()` permanently caches the first client it
  builds for a given name — calling `oauth.register()` again with new
  credentials does **not** rebuild an already-cached client. `get_oauth_client()`
  works around this by constructing a fresh `OAuth()` registry (cheap) only
  when the fingerprint changes, rather than mutating Authlib's internal
  `_clients` cache directly.
- Every call site (`login()`, `auth_callback()`, `get_providers()` in
  `backend/app/api/auth.py`) must call `get_effective_oauth_config(provider,
  session)` first and pass the result to `get_oauth_client()` — never call
  `get_oauth_client()` with hand-built config, and never reintroduce a
  module-level `oauth.create_client(provider)` call.

### 21. Adapter Enable/Disable — Enforce at the compile_profile() Choke Point

- **Adapters themselves stay static, stateless Python classes** (rule 3) —
  `system_settings.disabled_adapters` (a JSON-encoded `list[str]`, admin-only,
  toggled via `PATCH /admin/adapters/{name}?enabled=<bool>`) is an
  *enforcement* layer on top of the registry, not a change to how adapters
  are registered.
- **The enforcement check lives in `compile_profile()`**
  (`app/services/compiler.py`), immediately before `get_adapter(target)` is
  called, raising `AdapterDisabledError` if `target` is in the disabled
  list. Both `/profiles/compile` and `/profiles/compile/zip` funnel through
  this one function — if you add a third way to compile a profile, route it
  through `compile_profile()` too rather than calling `get_adapter()`
  directly, or it will silently bypass the disabled check.
- The frontend additionally filters disabled adapters out of
  `TargetExporter.tsx`'s target picker — that's a UX nicety, not the
  enforcement boundary. Don't rely on it alone; the backend check is what
  actually matters for a direct API call or a CLI `myace pull`.
- If you add a new adapter, no `disabled_adapters` change is needed — it
  defaults to enabled (absent from the list) automatically.

### 22. Zip Compile Endpoint Filename Sanitization

- `POST /profiles/compile/zip` (`backend/app/api/profiles.py`) builds its
  `Content-Disposition` filename via `github_export.py`'s `slugify()`,
  never the raw `profile.name`/`target`. Profile names are
  attacker-controllable on profiles you don't own (public profiles), so an
  unsanitized filename would be a header-injection vector into another
  user's response. Any new route that echoes a user-supplied string into a
  response header needs the same treatment.

### 23. Frontend Adapter Pickers Must Read `adapter.name`, Not `adapter.targets`

- `GET /adapters`/`GET /adapters/{name}` responses include each adapter's
  `supported_targets()` aliases (e.g. `claude-code`/`claude`) purely as
  metadata. Only the primary `adapter_name()` is ever a valid compile
  `target` or lookup key. UI code building a target picker (e.g.
  `TargetExporter.tsx`) must read `adapter.name`, not flatten
  `adapter.targets` into options.

### 24. Local Companion Server (`myace serve`) Security Model

- `cli/myace_cli/local_server.py` runs a small FastAPI app on
  `127.0.0.1:8765` (lazy-imports `fastapi`/`uvicorn` — only
  `pip install "myace-cli[serve]"` needs them, not the base CLI) so the web
  UI can scan the user's *own* machine without the browser needing
  filesystem access. It reuses `cli/myace_cli/scanner.py`'s
  `scan_directory()` directly — no third parallel scanner implementation.
- Security model — preserve all of it if you touch this file: refuses to
  start without existing `myace login` credentials; binds loopback-only;
  CORS reflects exactly the logged-in server's origin (never `*`);
  every non-`GET /health` route (`/scan`, `/audit`, `/apply/preview`,
  `/apply`) additionally requires a custom `X-MyACE-Companion` header
  (forces a real preflight, blocks blind `no-cors` POSTs) and a
  server-side `Origin` check (not just a CORS response header) so a
  non-browser client can't skip the dance. Also implements Chrome's
  Private Network Access preflight (`Access-Control-Allow-Private-Network`)
  since a page on a public origin fetching a loopback address gets an
  extra preflight beyond normal CORS.
- **Direct install (`/apply/preview`, `/apply`) is opt-in and off by
  default.** The write routes only exist when `myace serve` was started
  with `--allow-apply` or `MYACE_COMPANION_ALLOW_APPLY=1`; without it they
  return 403. `GET /health` advertises `apply.supported`,
  `apply.targets`, and `apply.machine_targets` so a client can hide the
  option; leaving both off must remain the default. See
  [ADR-0016](docs/adr/0016-companion-direct-apply.md).
- **The write path's safety properties are load-bearing — keep every one
  of them when editing this file.** `/apply/preview` fetches the compiled
  profile with the stored CLI credentials (never logging the token) and
  returns a per-file diff plus a single-use, five-minute, in-memory
  `preview_id` (no disk persistence of tokens). `/apply` requires
  `confirm: true` and that token, re-fetches and re-diffs, and returns 409
  if anything changed since the preview — the diff digest covers both the
  new content *and* each destination file's pre-existing sha256, so a
  local edit between preview and apply also invalidates it. Overwritten
  files are copied to `<root>/.myace-backups/<UTC timestamp>/` **before**
  any write; writes go through a temp file + `os.replace()`; nothing is
  ever deleted. Paths must stay inside the resolved install root
  (`location: "project"` = the confirmed absolute, existing
  `project_root`, default cwd; `location: "machine"` = the framework's
  home root): `safe_output_path()` rejects lexical escapes and
  `resolve(strict=False)` rejects symlink escapes, and `.myace/` /
  `.myace-backups/` are unwritable targets. A successful apply records
  `.myace/<target>.manifest.json` via `sync.write_manifest()` so
  `myace check`/`watch` see it exactly like a `myace pull`. Requests are
  capped (64 KiB `Content-Length`, 500 files, 5 MiB compiled output).
  `location: "machine"` returns 400 for targets whose adapter output is
  project-only (`aider`, `goose`, `cline`, `copilot-cli`) rather than
  confining writes to the whole home directory.
- **`MACHINE_SUBDIRS`/`MACHINE_TARGETS` (`local_server.py`) are a
  hand-maintained mirror of the adapters' conventional per-framework home
  locations, not an import** — same syncing contract as
  `ADAPTER_EXPECTED_PATHS` (rule 35). Adding or renaming an adapter means
  updating this map (and the project-only set) by hand, or `location:
  "machine"` silently rejects or misplaces that target.
- **Gotcha — never add `from __future__ import annotations` to this
  file.** Its FastAPI app, route handlers, and Pydantic model are all
  defined *inside* `build_app()` so the base CLI install never needs
  fastapi/uvicorn. PEP 563 turns every annotation into a string that
  FastAPI resolves via `typing.get_type_hints()` against the function's
  *module* globals — which don't include names only bound in
  `build_app()`'s local scope, so `Request`/the request model silently
  fail to resolve and every route 422s as if the parameters don't exist.
- **Follow-up calls (`/scan`, `/audit`, `/apply/*`) go to the URL that
  answered `/health`**, not `COMPANION_URLS[0]`: `useCompanionHealth()`
  (`LocalCompanionSetup.tsx`) returns `baseUrl` alongside the health body.
  The companion binds `127.0.0.1` only, so on a machine where `localhost`
  resolves to `::1` the first candidate never answers.
- The web UI's "Local Machine" import source (`ImportPage.tsx`) talks to
  this server exclusively. The backend's own
  `POST /collections/scan?source_type=local` route is left in place for
  direct-API/dev use but is unreachable from the hosted web UI — on a real
  deployment it would scan the *server's* filesystem, not the visitor's.
  `ImportPage.tsx` polls `GET /health` on this server while "Local
  Machine" is selected and shows a setup panel when it's unreachable.

### 25. Starter Packs Are Seeded, Not Scanned

- `backend/app/services/seed_collections.py` turns
  `collections/{base,additional}/<slug>/` into `Collection`+`Artifact` row
  sets on every backend startup (`seed_starter_collections()`, called from
  `app/main.py`'s lifespan), owned by a dedicated, **passwordless** system
  account (`starter-packs@myace.local` — `password_hash` stays `None`, so
  it can never authenticate via `/auth/login`) that exists purely to
  satisfy `Collection.owner_id`'s `NOT NULL` FK. Every seeded collection
  ships `published=True` + `visibility="public"` +
  `moderation_status="approved"`; `is_starter_pack` is `True` for
  `STARTER_COLLECTIONS` and `False` for `COMMUNITY_CONTRIBUTED_COLLECTIONS`.
- Idempotent by the stable `seed://<collection_type>/<slug>` `git_url`
  lookup — safe to call
  unconditionally on every restart/replica, unlike `init_db()` (dev-only).
  Seeding failures (e.g. schema not migrated yet on a brand-new
  deployment) are caught and logged, never raised — a seeding problem must
  never block the app from starting; the next restart after migrations
  land picks it back up.
- Deliberately does **not** call the public `scanner.scan_directory()` —
  that function's path resolution confines scans to `settings.scan_root`
  as a security boundary against arbitrary *user-supplied* local-machine
  paths, which doesn't apply to these hardcoded, trusted paths. It reuses
  the scanner's private per-file parsers (`_parse_skill_file`,
  `_parse_agent_file`, `_parse_command_file`, `_parse_agents_md`,
  `_parse_opencode_json`) directly
  against a local directory walk instead, so the on-disk format stays in
  sync with what the scanner (and therefore the community-import flow)
  already understands.
- To add a starter pack: create the directory under
  `collections/{base,additional}/<slug>/` in the scanner's format, then
  add an entry to `STARTER_COLLECTIONS` in `seed_collections.py` with its
  display `name`/`category`/`description` — no migration needed. To ship a
  highly-specialized add-on on the community shelf instead — still
  published + approved + public, but `is_starter_pack=False`, so
  `packSource()` calls it Community and the Home/landing highlights can
  show it — add it to `COMMUNITY_CONTRIBUTED_COLLECTIONS` instead. Never
  list the same slug in both maps.
- Third-party writing material used as a source for pack content is credited
  in `README.md`'s Acknowledgements section, not copied wholesale into the
  artifacts. State what each source contributed and its license. A source
  that ships no license (or a non-permissive one) is re-expressed in this
  repo's own wording — the ideas are fine to use, the text is not — and the
  Acknowledgements entry says so explicitly. Adding pack content also means
  updating the item/rule/skill/agent/workflow counts near the top of
  `README.md` and the add-on list under "Packs out of the box"; seed the real
  numbers with the backend seeder rather than estimating them.
- **Seeding is idempotent by the stable `seed://<collection_type>/<slug>`
  `git_url`, not by name.** An existing row is skipped for *content*, but
  its `is_starter_pack` flag is reconciled to whichever map currently
  holds the slug, so moving a pack between the starter and
  community-contributed sets reclassifies the existing row in place on the
  next restart rather than inserting a duplicate.
- **A content-only edit to an already-shipped pack file (no new
  collection, no new registry entry) will NOT reach an already-seeded
  deployment on its own.** The seed skips any collection whose `seed://`
  ref already exists, before any artifact is looked at — it never
  re-scans that collection's files. Restarting (or redeploying) an install
  that already seeded `software-engineer` will not pick up a changed
  `orchestrator.md`, an added `handoff_to:` field, or any other
  in-place edit to that collection's source files — only a *new*
  collection (new slug/name) is ever picked up automatically. On an
  existing deployment, an in-place content change is applied with the
  reconcile command — a dry run by default, `--apply` to write, and
  `--update-content` to also rewrite items whose text changed:
  `python -m app.scripts.reconcile_seeded_collections` (see
  [deployment.md](docs/deployment.md#reconciling-seeded-packs-after-a-content-change)).
  It adds what the files have, soft-deletes what they dropped, collapses
  same-named duplicates, recomputes `artifact_count`, and ignores every
  non-`seed://` collection. The logic is `reconcile_seeded_collections()` in
  `app/services/seed_reconcile.py`, and it builds rows through the same
  `artifact_from_scanned()` helper the seed uses, so a reconciled pack has
  the exact shape a freshly seeded one does. Never make it run on boot: a
  restart must not rewrite seeded content. Open a backup first if the
  deployment matters. It reconciles **artifacts** by default; a changed pack
  `name`, `description`, `category` or `relations` in the registry reaches an
  existing row only with `--apply --update-metadata` (dry run lists each
  field's old and new value; it never touches ratings, verification,
  moderation, visibility or ownership, and overwrites any in-app edit to those
  four fields). Reconcile also stamps `Collection.content_updated_at` when it
  changes a pack's items (metadata-only runs do not). Two guards mirror the seed, because absence of files must
  never read as "every item was deleted": a missing `collections_root`
  returns an empty report (the CLI exits non-zero) and a missing pack
  directory is reported as skipped. See
  [debugging.md](docs/debugging.md#my-starter-pack-content-edit-isnt-showing-up-on-an-existing-deployment)
  for the concrete symptom/fix.

### 26. Session `user_id` Must Be Parsed Back Into a `uuid.UUID` Before Querying

- The session cookie stores `str(user.id)` (session payloads are JSON, no
  native UUID type), so `_user_from_session` (`backend/app/core/deps.py`)
  must do `uuid.UUID(raw_user_id)` before comparing against `User.id`.
  Comparing the raw string directly works against `asyncpg`/Postgres
  (which coerces loosely) but throws
  `AttributeError: 'str' object has no attribute 'hex'` under SQLite's
  `Uuid` bind processor — this only surfaces once a test actually
  exercises a session-cookie-authenticated route against real SQLite (see
  the `db_session` fixture note under Commands, above).

### 27. Production Hardening Checks in `app/main.py`

- `APP_SECRET_KEY` still being the placeholder is a `RuntimeError` in
  production (not just a warning) — see
  [debugging.md](docs/debugging.md#backend-refuses-to-start-runtimeerror-app_secret_key-is-still-the-default).
- `TrustedHostMiddleware` is **always** registered: it defaults to `['*']`
  in development, but raises a `RuntimeError` at startup in production if
  `TRUSTED_HOSTS` is unset. This is what prevents Host-header injection
  behind a reverse proxy — never relax it to a default-allow in
  production.
- `DEBUG=true` outside development is a `RuntimeError` at startup. `/docs`
  and `/redoc` are gated on `APP_ENV`, not `DEBUG`, so this is a
  shipped-default tripwire rather than the thing that hides the schema —
  see [debugging.md](docs/debugging.md#backend-refuses-to-start-runtimeerror-debug-is-true-outside-app_envdevelopment).
- A wildcard `CORS_ORIGINS` (`*`) outside development is also a
  `RuntimeError` (`validate_cors_origins()`): `CORSMiddleware` runs with
  `allow_credentials=True`, so a wildcard either breaks every credentialed
  request or reflects any `Origin` back with credentials attached.
- `Settings.session_cookie_secure` derives the session cookie's `Secure`
  flag from `FRONTEND_BASE_URL`'s scheme, never from `DEBUG`. Outside
  development a non-`https://` `FRONTEND_BASE_URL` logs a startup warning,
  because the cookie would otherwise be sent over plaintext. Set
  `FRONTEND_BASE_URL` to the public https origin.
- `backend/Dockerfile`'s uvicorn `CMD` runs with `--proxy-headers` and
  `--forwarded-allow-ips` set to the **private ranges** (`127.0.0.1,
  10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`), **never `*`**. With `*`,
  uvicorn takes the *left-most* `X-Forwarded-For` entry, which the client
  controls: a forged header spoofed `request.client` and defeated every
  per-IP rate limit (rule 10) — found on the live deployment, where
  `X-Forwarded-For: 203.0.113.77` was logged as the client. With explicit
  ranges uvicorn walks the header from the right and stops at the first
  untrusted address, i.e. the real client as appended by the outermost
  proxy. Every hop in the prod chain (reverse proxy, the frontend's nginx)
  is a private Docker address, and `docker-compose.prod.yml` exposes no
  host port. `tests/test_forwarded_ips.py` feeds the Dockerfile's actual
  value through uvicorn's middleware; if you change the chain (another
  proxy hop outside private ranges, a public-IP load balancer), add its
  range here rather than reverting to `*`.
- That `X-Forwarded-Proto` trust only helps if it survives the full hop
  chain. In `docker-compose.prod.yml`, requests pass through an external
  reverse proxy *and* the `frontend` nginx container's `/api/` location
  before reaching the backend — `frontend/nginx.conf` must forward the
  header it already received (`map`-based fallback to its own `$scheme`
  only when nothing set it), never unconditionally overwrite it with
  `$scheme`, or every OAuth `redirect_uri` silently becomes `http://` no
  matter what the external proxy saw. See
  [debugging.md](docs/debugging.md#githubgoogleoidc-login-fails-with-redirect-uri-is-not-associated-with-this-application-behind-a-reverse-proxy).

- **Every one of those checks is gated on `APP_ENV != development`, and
  `.env.example` ships `APP_ENV=development`.** A deployment that
  customises its secret/hosts/CORS but leaves that line alone runs with
  none of them (no default-secret, `TRUSTED_HOSTS`, `DEBUG` or
  CORS-wildcard error, no cookie-`Secure` warning, and the schema is
  auto-created each boot). `app/main.py`'s lifespan now logs a
  warning via `looks_like_real_deployment()` when it sees that combination;
  `docs/deployment.md` lists `APP_ENV=production` as the first `.env` step.
  Don't "fix" this by flipping the default to production — it would break
  local dev for anyone without a `.env`.
- **SQL logging is `SQL_ECHO`, not `DEBUG`, and never includes bound
  parameters.** `get_engine()` (`app/core/database.py`) sets
  `echo=settings.sql_echo` (default off) and `hide_parameters=True`
  unconditionally — with `echo=settings.debug` (the old behaviour, and
  `debug` defaults to true) every statement's parameters, including
  `password_hash`, `totp_secret`, reset-token hashes and emails, went to
  the log, against rule 10.

### 28. Frontend Structure Gotchas

- **`CollectionDetail.tsx` no longer has an "Export to GitHub" button.** It
  was removed — publishing a pack now goes exclusively through
  "Publish to Community" (rule 18). The backing
  `POST /collections/{id}/export/github` endpoint and
  `backend/app/services/github_export.py` (rules 8, 10) are untouched and
  still reachable by direct API use; nothing in the frontend surfaces them
  anymore. Don't reintroduce the button — if GitHub export needs a UI again,
  get explicit product direction first. `TargetExporter.tsx`
  (`/setups/:id/install`) remains a separate, unrelated concept: it installs
  a **setup** into a target framework's files (copy-paste, zip download, or CLI pull).
- `ImportPage.tsx`'s Local Machine / GitHub Repository source toggle
  shares one scan → select → import flow, but Local Machine scans hit the
  `myace serve` companion server (rule 24), not the backend.
- `UserSettings.tsx`'s "CLI Setup" block is generated, not static copy —
  it interpolates `window.location.origin` and the just-created API
  token. Never hardcode a server URL or placeholder token back into it; a
  wrong one silently breaks first-run onboarding.
- `CollectionDetail.tsx`'s confirm-before-destructive-action modal is this
  codebase's only such pattern — copy it (don't invent a new one) for any
  new destructive frontend action.
- When two components fetch the same resource with different filters
  (rule 12), or need distinct list scoping, give them distinct React
  Query keys — `CollectionDetail.tsx` scopes to `['collection', id]` /
  `['artifacts', id, typeFilter]` rather than the shared `['collections']`/
  `['profiles']` keys used elsewhere.

### 29. Starter-Collection Artifact Names Must Be Unique Across Collections, Not Just Within One

- **`compile_profile()` deduplicates artifacts by name alone, across every
  collection in the profile, with later collections silently overriding
  earlier ones** (`backend/app/services/compiler.py`, step 4 of
  `compile_profile()`'s docstring). An agent, skill, or rule that shares
  its name with one in another collection doesn't merge or conflict
  loudly — one copy just vanishes from the compiled output.
- **This is no longer silent in the API response or the UI** — see rule 32.
  A `name_collision` warning is generated automatically on every compile,
  so the `grep` below is a way to *prevent* collisions proactively in
  `collections/` (this repo's own starter packs); it's no longer the only
  way to *detect* one after the fact.
- This matters most for `additional/` collections, since they're
  explicitly designed to layer onto a `base/` collection in the same
  profile. Before adding or renaming an agent/skill/rule in
  `collections/`, check it isn't reusing a name already used by another
  starter collection likely to be composed with it — run:
  ```bash
  grep -rn "^name:" collections/*/*/skills/*/SKILL.md | sort -t: -k3
  ```
  for skills (name comes from the frontmatter `name:` field — see
  `_parse_skill_file` in `backend/app/services/scanner.py`), or compare
  filenames under `agents/` (agent name is the file stem — see
  `_parse_agent_file`) and `##` headings in `AGENTS.md` (rule name is the
  heading text — see `_parse_agents_md`).
- `additional/auditor`'s `security-compliance-auditor` agent and
  `security-audit-checklist` skill are named the way they are
  specifically to avoid colliding with `base/software-engineer`'s
  `security-auditor` agent and `security-checklist` skill when the two
  collections are composed (a very natural pairing — `software-engineer`
  is the most commonly-chosen base). Likewise `additional/editor`'s
  `technical-writer` agent avoids colliding with
  `base/software-engineer`'s `docs-writer`, whose handoff chain and
  `memory-system` skill integration `editor`'s agent doesn't share. Follow
  this pattern — rename the `additional/` side, not the `base/` side,
  since base collections' internal pipelines (e.g. `orchestrator.md`'s
  hardcoded stage routing) are more expensive to keep consistent than an
  additional collection's own naming.

### 30. Moderator Role — Additive, Community-Scoped, Never Merged With `require_admin`

- **`User.role: Literal["user", "moderator", "admin"]` is additive
  alongside `is_admin`, not a replacement.** `is_admin` still gates every
  pre-existing `require_admin`/`authorize_access` bypass unchanged. The
  two are kept in sync one-directionally: `PATCH /auth/users/{id}/role`
  (admin-only) sets `is_admin = (role == "admin")` in the same
  transaction whenever `role` changes. Any other code path that creates or
  mutates a `User` with `is_admin=True` (registration/OIDC bootstrap-admin
  paths in `app/api/auth.py`) must set `role="admin"` alongside it, or
  that admin will fail `require_moderator_or_admin` despite being a real
  admin. See [ADR-0007](docs/adr/0007-additive-user-role-column.md).
- **`require_moderator_or_admin` (`backend/app/core/deps.py`) reads `role`
  only, never `is_admin`.** It gates every route under
  `/api/v1/moderation/*`, plus two Phase-4 additions under other URL
  prefixes that are the same community-content-review capability in
  substance — `GET /admin/freshness-queue` and
  `POST /collections/{id}/verify` (rule 37) — and nothing else. Never
  widen it to accept `is_admin` alone, never merge it with `require_admin`,
  and never use `authorize_access()`'s owner-bypass on a route it gates —
  a collection's own owner must never be able to approve or deny their own
  submission, including an owner who happens to also be a moderator or
  admin viewing the route through a different capability.
- Moderator scope is deliberately narrow: review/approve/deny submissions,
  edit collection metadata (`PATCH /moderation/{id}/meta`), delete
  comments. No user management, system settings, or adapter toggles.
  Widening it is a deliberate, reviewed decision, not a drive-by change.

### 31. Ratings and Comments Gate on `moderation_status`, Soft-Delete, Block Self-Rating

- **Rating and commenting both require `Collection.moderation_status ==
  "approved"`, not `published`/`visibility` alone.** Those two fields are
  only ever set together with `moderation_status="approved"` today (see
  rule 18), but a future change should still check `moderation_status`
  directly rather than assume that invariant holds.
- **Self-rating is blocked**: `PUT /collections/{id}/rating` 400s if
  `current_user.id == collection.owner_id`. There is no equivalent
  self-comment block — an owner can comment on their own collection.
- **`CollectionComment` and `CollectionRating` both use soft-delete
  (`deleted_at`), never `session.delete()`** — this extends rule 15 to
  both new tables. `CollectionRating`'s unique constraint on
  `(collection_id, user_id)` is **not** scoped to live rows, so
  `PUT /collections/{id}/rating` must look up an existing row regardless
  of `deleted_at` and revive it (clear `deleted_at`, overwrite `stars`)
  rather than insert a second row — a naive "only look at live rows, then
  INSERT if none found" upsert will 500 on the constraint the moment a
  user re-rates after deleting their rating. `Collection.avg_rating`/
  `rating_count` recomputation must filter `deleted_at == None`, or a
  withdrawn rating keeps counting toward the average.
- **Comment deletion authorization is comment-author OR collection-owner
  OR moderator/admin** — checked in the route handler
  (`backend/app/api/comments.py::delete_comment`), not a DB constraint.
  The frontend delete icon on a comment mirrors this exact rule so it
  doesn't render and then 403 on click.

### 32. Compile-Time Validation Warnings — Additive, Response-Only, Not Yet Blocking

- **`compile_profile()` (`backend/app/services/compiler.py`) returns a
  `warnings: list[ValidationIssue]` field alongside its pre-existing
  `{profile_id, profile_name, target, artifact_count, files}` shape**
  (`ValidationIssue = {level: "warning", code: str, message: str}`,
  `backend/app/models/profile.py`). This is response-only — nothing is
  persisted, there's no migration, and no new table (see
  [data-model.md](docs/data-model.md)). Both `POST /profiles/compile` and
  `POST /profiles/compile/zip` funnel through this one function (same
  choke point as rule 21's adapter-disabled check), so a new warning rule
  added here reaches both routes automatically.
- **The only rule implemented so far is `name_collision`** — the
  artifact-name-dedup step described in rule 29 now emits a warning
  whenever an override actually crosses a collection boundary, naming
  both collections and which one won. `code` is deliberately a generic
  string (not a closed enum) and the schema is deliberately generic
  (`code`/`message`, not name-collision-specific fields) — a planned
  follow-up (dangling `handoff_to` references once that field exists)
  reuses this exact same plumbing rather than inventing a second warnings
  mechanism.
- **Warnings never block compilation** — `level` is currently always
  `"warning"`, and every consumer treats them as advisory: the CLI's
  `myace pull` prints them (yellow) after the file table but still writes
  the files (outside `--dry-run`, where nothing is written either way),
  with a `--strict` flag to opt into a non-zero exit code rather than
  skipping the write/dry-run itself; the zip route appends a
  `_myace_warnings.txt` file inside the archive (a zip's HTTP response has
  no room for a second JSON payload) only when there's something to
  report; `TargetExporter.tsx` renders a dismissible amber (not red) panel
  above the file output. If a future `"error"` level is ever added, that's
  a deliberate, reviewed widening of the `Literal` — not an implicit one.
- **Don't hand-roll a second ad hoc warnings mechanism for a new
  compile-time check.** Add a new `code` and append to the same
  `warnings` list inside `compile_profile()`'s existing collection loop
  (or a clearly-marked follow-up pass over `all_artifacts` for
  whole-profile checks) instead.

### 33. CLI Sync Manifest Format, and the compile-status Endpoint's Cost Trade-off

- **`myace pull` writes `.myace/<target>.manifest.json`** next to the files
  it just wrote (`cli/myace_cli/sync.py`'s `write_manifest()`), shaped
  `{profile_id, profile_name, target, compiled_hash, pulled_at, files:
  {filename: sha256(content)}}`. `files` records a hash of what actually
  ended up on disk for each path — a file the user declined to overwrite
  keeps its *old* on-disk hash, not the new server content's hash, or the
  very next `check` would wrongly report it as in sync. Filenames rejected
  by `pull`'s path-traversal guard (`sync.py`'s `safe_output_path()` — rejects
  absolute paths, `..`/empty segments, backslashes and NUL, but **allows
  nested relative paths** like `.claude/agents/x.md`, which almost every
  adapter emits; it is lexical on purpose, so a user's symlinked
  `.claude/agents` still works; `pull`, `watch --auto-pull` and
  `check`'s manifest reads all share it) are excluded entirely (never written,
  not real paths). Re-running `pull` overwrites the manifest in place —
  it never appends or merges with a previous run. See
  [ADR-0009](docs/adr/0009-manifest-based-drift-detection.md) for why this
  is a local file rather than new server-side state.
- **`myace check`/`watch` diff two independent things per target**, both
  implemented in `check_target()` (`cli/myace_cli/sync.py`): `locally_modified`
  (recompute each manifest-tracked file's hash from disk right now,
  zero network calls) and `stale` (one `GET
  /profiles/{id}/compile-status?target=X` call, comparing its
  `compiled_hash` against the manifest's stored value). A target is
  `in_sync` only when both are clean and the network call succeeded.
- **`compile-status` is transfer-cheap, not compute-cheap — don't oversell
  it as free in code or docs.** `compute_compile_status()`
  (`backend/app/services/compiler.py`) still resolves every artifact and
  runs the adapter's `translate()` exactly like a full `/compile` call; it
  only skips shipping the resulting file *content* back over the wire.
  `myace watch`'s interval poll therefore still costs the server a full
  compile per tick, per watched target, for every user running `watch`.
  If that becomes a real load concern, the fix is a server-side cache of
  compiled output keyed by a hash of the profile's resolved inputs — not
  implemented yet, deliberately left as documented future work in
  ADR-0009 rather than solved speculatively.
- **`myace watch --auto-pull` must never overwrite a locally-modified
  file, full stop.** The check-then-maybe-pull decision is a pure function,
  `decide_watch_action()` — `locally_modified` always wins over `stale`
  regardless of `--auto-pull`, and is the thing to unit-test directly
  rather than the real `watchfiles` event loop (`run_watch_iteration()`
  is the one-network-call-per-target orchestration around it; both are
  exercised in `cli/tests/test_watch.py` without ever invoking
  `watchfiles.watch()` itself).
- **`myace check --report`/`myace watch --report` are the only things that
  ever write a `SyncStatus` row, and only when that flag is passed.**
  Nothing about `pull`, `check`, or `watch` reports to the server by
  default — see invariant 21 in
  [docs/invariants.md](docs/invariants.md) and rule 13's ownership rule:
  `POST /sync/report` always upserts under `current_user.id`, never a
  client-supplied user id.

### 34. Orchestration UX — `handoff_to` Is Advisory Metadata, Not Enforced Routing

- **`Artifact.handoff_to: list[str] | None` is a nullable JSON-text
  column, agent artifacts only** — same storage/conversion pattern as
  `tags`/`target_compatibility` (rule 11), but `NULL` ("not declared") is
  kept distinct from `[]` ("declared, terminal — never hands off")
  rather than defaulting to `"[]"` like those two fields do, since most
  agent rows never set this at all. See
  [ADR-0010](docs/adr/0010-structured-handoff-field.md) for why this is
  a plain name list on the existing table rather than a join table with
  real foreign keys.
- **References are by agent *name*, not artifact ID, and are never
  enforced at write time.** A `handoff_to` entry can legitimately point
  at an agent that only exists in a different collection than the one
  being scanned/imported/created — resolution only happens at compile
  time, once a specific profile's full, deduplicated artifact set is
  known. `compile_profile()`'s `_check_dangling_handoffs()` pass (added
  *after* the existing per-collection dedup loop, not inside it — see
  rule 32's `name_collision` for the pairwise/streaming check that
  correctly *is* loop-embedded, and why this one can't be) reuses the
  same `warnings: list[ValidationIssue]` plumbing to emit a
  `dangling_handoff` warning for anything that doesn't resolve. Like
  `name_collision`, this never blocks compilation.
- **Both scanners parse an optional `handoff_to:` frontmatter key on
  agent files** (`_parse_agent_file` in both
  `backend/app/services/scanner.py` and `cli/myace_cli/scanner.py`,
  kept in sync per rule 8) — a plain YAML list, not the `mode`/`model` →
  tag-string transformation those two fields get. The prose "##
  Handoff" section in every hand-written starter-pack agent
  (`collections/base/software-engineer/agents/*.md`) stays the
  human-readable version of the same routing fact; frontmatter is the
  machine-readable version. Nothing enforces the two stay consistent —
  keep them that way by hand when editing either.
- **`POST /{collection_id}/artifacts` (`backend/app/api/collections.py`)
  is the only single-artifact-create route** — every other artifact
  creation path (bulk-import, `/scan`-derived import) is bulk. It
  follows the same `authorize_access(write=True)` convention as the
  existing artifact PATCH/bulk-delete routes on this resource, and
  updates `Collection.artifact_count` like every other artifact-mutating
  route must (invariant 20). `ArtifactCreate` (`backend/app/models/
  artifact.py`) is this route's request body and deliberately has no
  `collection_id` field — the path parameter is the single source of
  truth, not a client-supplied body field (same reasoning as rule 13).
- **Pipelines (`/packs/pipelines`) and the pipeline wizard
  (`/packs/pipelines/new`, `frontend/src/pages/OrchestratorBuilder.tsx`)
  derive everything client-side from artifacts the API already
  exposes — no dedicated backend endpoint for either beyond the create
  route above.** A "recipe" is any agent with a `mode:primary` tag
  (still encoded as a tag string, e.g. `"mode:primary"` — not a first-
  class field) and a non-empty `handoff_to`. **Both diagrams are built by
  `buildPipelineGraph()` in `frontend/src/lib/pipelines.ts`** — a real
  BFS over each visited agent's own `handoff_to` (so back-edges like
  `verifier -> builder` render), so the gallery and the wizard preview
  draw the same shape for the same pipeline instead of the wizard
  faking a straight-line chain. The two resolve that shape against
  different agent sets on purpose: the gallery only knows the pipeline's
  own pack, while the wizard knows every pack in the selected setup, so a
  stage that lives in another pack of the setup can still render as
  "not found" in the gallery after saving. Both still render through
  `frontend/src/components/PipelineFlow.tsx`'s
  `layoutPipeline`/`PipelineFlowDiagram` rather than duplicating the
  `@xyflow/react` setup — extend that file, don't fork it, if a third
  page ever needs a pipeline diagram. **Its custom node must keep its
  `<Handle>` pair**: React Flow silently drops every edge whose endpoint
  node exposes no handle (symptom: agents render, no connectors — see
  [debugging.md](docs/debugging.md#the-pipelines-diagram-shows-the-agents-but-no-connectors-between-them)).
  A pipeline's "destination setup" isn't persisted anywhere; both pages
  derive it with `setupsForCollection()` from the **signed-in user's own
  setups** (the wizard prefills its setup select from it) so the detail's
  metadata and the editor can't disagree — scope that query with
  `owner_id`, because `GET /profiles` also returns other users' public
  setups.

### 35. Local Setup Audit — `expected_paths()` Is a Hand-Maintained Contract, Not a Shared Import

- **`BaseAdapter.expected_paths() -> list[str]`** (implemented by all 12
  backend adapters, `backend/app/adapters/*.py`) returns each target
  framework's conventional local file/directory names — directory entries
  end with `/` (e.g. `.claude/agents/`), file entries don't (e.g.
  `CLAUDE.md`). It must match what that adapter's `translate()` actually
  writes; if you change one, check the other. Nothing enforces this at
  runtime — no test cross-checks `expected_paths()` output against
  `translate()` output — so keep them in sync by hand when editing either.
- **The companion server's `POST /audit` route**
  (`cli/myace_cli/local_server.py`, same security model as `/scan` — see
  rule 24, unchanged) uses this to scan every detected target's
  conventional location under a given root, via `cli/myace_cli/audit.py`'s
  `audit_directory()`. It computes cross-target coverage gaps (an artifact
  name present under one target's paths but absent from another's),
  within-target duplicate names, and a documented, deliberately rough
  0-100 score — say so in any UI surfacing it (`SetupAudit.tsx` does),
  not just in code comments.
- **`cli/myace_cli/audit.py`'s `ADAPTER_EXPECTED_PATHS` is a hand-maintained
  mirror of the 12 backend adapters' `expected_paths()` values, not an
  import.** The CLI package doesn't depend on the backend package (same
  reasoning as the two parallel scanner implementations, rule 8) — if you
  add a 13th adapter or change an existing one's `expected_paths()`,
  update this dict too, or the audit will silently miss/misreport that
  target.
- **Two tiers of parsing fidelity inside `audit.py`'s `scan_target()`**,
  and don't blur them: directories named `agents/`/`skills`/`commands/`
  (Claude Code, OpenCode, Codex CLI) are handed to the *real*
  `scan_directory()` parsers (pointed at the parent directory, since
  that's what `scan_directory()` itself expects); every other directory
  convention (Cursor/Windsurf/Amazon Q/Cline/Continue/Copilot's flat
  rules-or-instructions folders) has no per-file parser here and falls
  back to "one artifact per `.md`/`.mdc` file, named by filename stem." If
  you add real per-file parsing for one of those frameworks, keep the
  fallback for whichever frameworks still lack it — don't remove the
  tiering assumption elsewhere in the module.

### 36. Public Demo Compile Endpoint — the Auth-Exception + Rate-Limiter Pattern

- **`POST /demo/compile` (`backend/app/api/demo.py`) is the only
  fully-public *data* route in this backend beyond the auth-entry list in
  rule 13** — see [ADR-0011](docs/adr/0011-public-demo-sandbox.md) for the
  full reasoning. If a future feature seems to need another public route,
  read that ADR first; it's a deliberate, narrowly-scoped exception, not
  a precedent that public routes are now fine in general.
- **The pattern to copy, if you ever add another one:** no
  `Depends(get_current_user)` *and* no DB session dependency at all (so
  there's structurally nothing to persist by accident — see invariant 22
  in `docs/invariants.md`), a capped/validated input size, a fixed small
  scope (3 adapters here, not all 12), and a per-route `slowapi`
  `@limiter.limit(...)` decorator. Don't reach for session-based/anonymous
  auth to gate a route like this — if there's genuinely nothing to own,
  there's nothing an auth check would protect.
- **`slowapi`'s `Limiter` + `RateLimitExceeded` exception handler are
  registered once, globally, on the FastAPI app** (`app/main.py`:
  `app.state.limiter` + `app.add_exception_handler(...)`). This is
  required plumbing for `@limiter.limit(...)` to raise 429s at all — it is
  **not** app-wide rate limiting. Only routes explicitly decorated with
  `@limiter.limit(...)` are throttled; as of this writing that's `POST
  /demo/compile` (its own `limiter`) plus the credential-guessing-sensitive
  auth routes (`auth_limiter` in `app/core/ratelimit.py` — see rule 10). Don't assume adding this registration protects any
  other route, and don't remove it thinking it's dead weight — every
  route that *does* carry the decorator depends on it.
- **The rate limiter's storage is in-memory and per-process** — in a
  multi-replica deployment the effective limit is `10 × replica_count`,
  not a hard global 10. Acceptable for a demo-abuse deterrent today
  (documented in ADR-0011's consequences); if MyACE grows a documented
  multi-replica production shape, this needs a shared backend (e.g.
  Redis), not a bigger in-memory number.

### 37. Collection Freshness Verification — Manual, Honest, and Not a Live Check

- **`Collection.last_verified_at`/`verified_by`** (nullable `Date`/FK to
  `users.id`) record that a moderator/admin manually looked at a community
  collection recently and confirmed it's still good. This is **not** an
  automated check against live tool documentation — every surface that
  shows it (API docstrings, `FreshnessBadge.tsx`'s tooltip copy) says so
  explicitly. Don't let a future change make this look more automated than
  it is (e.g. auto-setting it from a passing CI run) without a deliberate,
  reviewed decision to change what "verified" means. See
  [ADR-0012](docs/adr/0012-manual-collection-freshness-verification.md)
  for why manual, not automated, was the deliberate choice here.
- **`GET /admin/freshness-queue` and `POST /collections/{id}/verify`
  (`backend/app/api/freshness.py`, `backend/app/api/collections.py`) are
  both gated by `require_moderator_or_admin`, per rule 30's extended
  scope** — not `authorize_access`, and not a self-verification block the
  way moderation approval has a self-approval block (rule 18): verifying
  is additive/non-destructive to the collection in a way approving a
  submission isn't, so there's no equivalent risk in letting a
  moderator/admin who also owns a collection verify it themselves.
- **`freshness.py`'s `stale_collections_query()` is the single source of
  truth for "what counts as stale."** Both the queue route and
  `app/scripts/check_collection_freshness.py` (the weekly digest cron
  script, same "no in-process scheduler" shape as
  `send_download_digests.py` — see `docs/deployment.md`) call this one
  function. If you change the staleness definition, change it there once
  — don't let the route and the script hand-roll two copies of the same
  `WHERE` clause that can drift apart.
- **`settings.collection_freshness_threshold_days` (default 180, ~6
  months) is not exposed via any API endpoint today.** The frontend
  badge's own threshold (`frontend/src/components/FreshnessBadge.tsx`) is
  a hardcoded mirror of that default, not read live from the server — an
  admin-overridden threshold (there's currently no UI to override it
  anyway; it's env/settings-only) won't be reflected in the badge. Known,
  accepted gap for a "rough signal" feature; revisit if the threshold ever
  becomes admin-editable via System Settings.
- **A handful of `# type: ignore` comments in `freshness.py`/
  `check_collection_freshness.py`** cover a genuine mypy/SQLAlchemy stub
  gap specific to comparing a nullable `date`-typed column (`<`, wrapped
  in `or_()`) — mypy resolves `Collection.last_verified_at` as a plain
  `date | None` in that context rather than a SQLAlchemy `ColumnElement`,
  unlike the `datetime`-typed nullable columns elsewhere in this codebase
  (e.g. `Artifact.deleted_at == None`), which don't need one. Each ignore
  is scoped to one line with a comment explaining why; don't blanket-ignore
  the file, and don't be surprised if a `datetime` column doesn't need the
  same treatment.

### 38. Frontend Navigation Is Grouped by Task, With `lib/navigation.ts` as the Single Source of Truth

- **The sidebar (`frontend/src/components/Layout.tsx`) is now four
  task-based areas, not a flat link list.** **Home** (`/`) and **Setups**
  (`/setups`) are single links; **Packs** (Browse packs `/packs`, My packs
  `/packs/mine`, Pipelines `/packs/pipelines`) and **Settings** (Account,
  Moderation†, System†) are collapsible groups. **My machine** (`/machine`)
  is a secondary link in the sidebar footer, deliberately *not* a fifth
  group. The desktop top bar is a slim 52px header inside the main column:
  breadcrumb left and the ⌘K search button (plus theme toggle) right.
- **The Packs group's hub is the library itself, not a `SectionHub` page.**
  `/packs` renders `PacksLibrary.tsx`; the group's "Browse packs" child
  links there with `end` so it isn't highlighted on `/packs/mine`. Only
  `SettingsHub.tsx` remains a `SectionHub` wrapper, and it still calls
  `useAuth()` and passes the live `user` into `getSettingsGroup(user)` so
  its role-gated cards match its sidebar children.
- **Each group is collapsed by default and expands on click, chevron
  rotated to indicate state.** `Layout.tsx`'s `NavGroupSection` renders
  the group label as a `Link` to its hub and a *separate* chevron button
  next to it that only toggles expansion — clicking the label navigates,
  clicking the chevron does not. Effective open state is
  `openOverrides[group.id] ?? locationPathnameStartsWith(group.hubPath)`:
  with no manual toggle, whichever group contains the active route
  auto-expands (so deep-linking straight into a child page never hides the
  highlighted item) and every other group stays collapsed; a manual click
  overrides that default for that group until clicked again. Expanded
  children render in an indented, left-bordered block
  (`ml-[1.15rem] pl-3 border-l border-border`) below the header.
- **`frontend/src/lib/navigation.ts` is the single source of truth for
  group/child labels, icons, descriptions, paths, and breadcrumb rules** —
  `Layout.tsx` and `SettingsHub.tsx` import `packsGroup`,
  `getSettingsGroup(user)`, `homeNav`, `setupsNav`, and `machineNav` from
  it. Add a new page to a group by adding one entry to that group's
  `children` array; don't hand-edit `Layout.tsx`. `getBreadcrumb(pathname)`
  in the same file drives the top-bar trail for every route.
- **The Settings group's naming is deliberate: the *group* is "Settings",
  the *child* pointing at the personal-account page (`UserSettings.tsx`,
  API tokens/CLI setup/profile) is "Account".** "Settings" means "this whole
  area," "Account" means "your own settings specifically." Don't rename the
  child back to "Settings" even though its component file is still called
  `UserSettings.tsx`.
- **Every pre-revamp path stays alive as a redirect** in `App.tsx`
  (`/collections*` → `/packs*`, `/build*`, `/profiles*`, `/compile`,
  `/export` → `/setups*`, orchestration paths → `/packs/pipelines*`,
  `/import` → `/packs/import`, `/setup-audit` → `/machine?tab=audit`,
  `/sync` → `/machine?tab=sync`, legacy `/moderation` and `/admin/system` →
  their `/settings/*` routes). Param-bearing redirects go through the tiny
  generic `ParamRedirect` component, since `<Navigate to="...">` can't
  contain a route param placeholder — reuse it for any future
  param-preserving redirect rather than writing another one-off wrapper.
  `App.routes.test.tsx` walks the whole legacy map, so a renamed canonical
  route will fail the suite until its redirects are updated. Canonical
  routes are listed in rule 42.
- If you add a new top-level page, decide up front whether it belongs
  inside Setups, inside an existing Packs/Settings group, or genuinely
  needs a new area — don't add a new flat, ungrouped sidebar item. New
  user-facing copy must follow rule 42's vocabulary (Pack/Setup/Install/
  Item), even though internals keep Collection/Profile/Artifact.

### 39. `POST /auth/login` Must Return the Real User, Not a Hand-Built `UserRead`

- **`login_with_password()` (`backend/app/api/auth.py`) returns
  `UserRead.model_validate(user)`, not a manually-constructed
  `UserRead(...)`.** This route has no `response_model` (it also returns
  an `{"mfa_required": ...}` dict when MFA is enabled), so whatever it
  returns must already be shaped as public fields — but hand-listing
  fields is exactly what caused the bug this rule exists to prevent: an
  earlier version built `UserRead(id=..., email=..., ...)` by hand and
  simply forgot `role` (and `notify_on_download`/`notify_on_comment`),
  so every password login reported `role="user"` regardless of the
  account's actual role, even for a real moderator/admin. `is_admin` was
  listed explicitly and so wasn't affected, which is why this went
  unnoticed for admins but silently hid the Settings → Moderation nav
  item (rule 38) for moderators — until the next full page load, when
  `AuthContext`'s mount-time `GET /auth/me` (which correctly serializes
  `current_user` through `response_model=UserRead`) overwrote the stale
  session state. If you add a new field to `UserRead` or `User`, this is
  the one route where nothing forces you to update it — there's no
  `response_model` to catch a drifted-by-hand return value at request
  time the way FastAPI would everywhere else.
- **Never `return user` (the raw ORM row) here either.** `User` is a
  `SQLModel` table model — without a `response_model` to filter the
  output, FastAPI's `jsonable_encoder` would serialize every column,
  including `password_hash`, `totp_secret`, and `reset_token_hash`.
  `UserRead.model_validate(user)` is the one line that's both correct
  (reads every current field off the ORM object, nothing to drift) and
  safe (still only emits `UserRead`'s public fields).

### 40. Moderator Read Access to Collections Is Scoped by Lifecycle State, Not Just Role

- **`_visible_to_moderator()` (`backend/app/api/collections.py`) is what
  lets `GET /collections/{id}` (and the artifacts routes) work for a
  moderator/admin viewing someone else's non-public collection** — plain
  `authorize_access(is_public=collection.visibility=="public")` only ever
  passed for the owner, an admin (via its unconditional bypass), or a
  truly public collection, so a non-admin moderator could see a
  submission's row in `GET /moderation/queue` but got a 404 opening it to
  actually review its contents. The helper adds a read-only bypass for
  `role in ("moderator", "admin")`, but **only once
  `moderation_status != "draft"`** — a collection that's never been
  submitted stays exactly as private as before, matching the scope
  `update_collection_meta` (rule 30) already established. Don't widen this
  to cover writes (artifact edits, collection metadata) — those still go
  through `write=True` `authorize_access` calls untouched, or the
  dedicated moderator-only meta-edit endpoint.
- This is a read bypass on the shared `_get_collection_or_404` call sites
  in `collections.py` specifically, not a change to `authorize_access`
  itself (`app/core/authz.py`) — that helper is shared by profiles/sync/
  auth too, where a blanket moderator bypass would be wrong. If a future
  resource type needs the same "moderator can review, once it's actually
  in the review pipeline" shape, copy the pattern locally rather than
  teaching the shared helper about roles.

### 41. Inline Artifact Editing — Validate-on-Blur, No Backend Changes Needed

- **Editing an artifact's priority/version/target_compatibility/body on
  `CollectionDetail.tsx` (`/collections/{id}`) is entirely a frontend
  feature.** The backend already had everything it needed —
  `PATCH /collections/{id}/artifacts/{artifact_id}` (partial update,
  `exclude_unset=True`) and `POST /collections/{id}/artifacts` (single-
  artifact create, rule 34) were both already implemented and already
  called by the frontend (the enable/disable toggle uses the same PATCH
  route). Before adding a UI that edits or creates *any* resource, check
  whether the write endpoint already exists — it frequently does, since
  most resources on this backend get PATCH/POST routes even before a
  frontend surface calls them.
- **Editing only becomes available once a row is expanded** — the
  collapsed row header's compact `p{priority}`/`v{version}` badges stay
  read-only; the expanded panel's Priority/Version/Target/Body become
  click-to-edit. Each artifact row (`ArtifactRow` in `CollectionDetail.tsx`)
  owns its own `editingField`/draft-value/`fieldError` state — there's no
  shared "which field of which row is being edited" state in the parent,
  since only one field of one row can plausibly be mid-edit at a time and
  co-locating the state avoids threading a row-identifying key through
  every draft-value setter.
- **The edit lifecycle is the same for all four fields**: click → input
  (auto-focused, seeded from the current value) → **Escape** reverts with
  no API call → **blur** with an unchanged value exits with no API call
  (avoids needless PATCH traffic) → blur with a changed, valid value calls
  `collectionsApi.updateArtifact` (via `mutateAsync`, not the shared
  mutation object's `isError`/`isPending` — every row would otherwise
  flicker off each other's in-flight state) and exits edit mode on success
  → a validation or request failure shows a small inline `text-destructive`
  message under the field and **stays in edit mode**, so a failed save
  never silently discards what the user typed. `TargetChecklist.tsx`
  (`frontend/src/components/`, shared between this inline editor and the
  Add-rule form below) is the one field that isn't a plain blur-to-save
  input — it's a checkbox popover with an explicit "Done" button, since
  toggling several checkboxes needs to happen before committing.
- **Validation is client-side *and* enforced server-side by
  `ArtifactCreate`/`ArtifactUpdate` (`backend/app/models/artifact.py`) —
  422 on out-of-range values, a bad `artifact_type`, or an explicit `null`
  for any field except `description`/`handoff_to`** (a stored `null` in
  `tags`/`body`/etc. used to 500 every later read of that artifact). The
  client rules mirror the Canonical IR schema (rule 5): priority is an integer 0–100; version must match
  `^\d+\.\d+\.\d+$` (plain `MAJOR.MINOR.PATCH`, no pre-release/build
  metadata); body must be non-empty after trimming. `target_compatibility`
  has no validation — despite looking like it constrains which adapters an
  artifact applies to, grepping `compiler.py` confirms it's never actually
  read anywhere in compilation; it's descriptive metadata copied straight
  onto `CanonicalArtifact`. The checklist (built from live `GET /adapters`
  names) still beats free text for avoiding typos, but don't assume this
  field gates anything at compile time — it doesn't, today.
- **No client-side ownership check gates any of this** — `CollectionDetail.tsx`
  has never had one (Edit/Delete/Share are unconditionally rendered too);
  authorization is enforced entirely server-side via
  `authorize_access(write=True)`, which 404s for a non-owner (including a
  moderator using rule 40's read-only bypass, which doesn't extend to
  writes). A failed PATCH/POST from a non-owner surfaces through the same
  inline-error path as any other failure — there's nothing MyACE-specific
  to add here, just don't add a `useAuth()`/`owner_id` check that the rest
  of this page doesn't have either.
- **"Add rule" (`frontend/src/pages/NewArtifactRule.tsx`,
  `/packs/{id}/items/new`) only creates `artifact_type: "rule"`**
  — matching the button's literal label lets the form skip both a type
  picker and a `file_path` field. `file_path` is hardcoded to `"AGENTS.md"`,
  matching the convention every scanner-parsed rule already uses
  (`_parse_agents_md_content` in `backend/app/services/scanner.py` — every
  rule from an `AGENTS.md` file shares that same `file_path`, differentiated
  by `name`/`## section`, not by a unique path each). If a future "Add
  skill"/"Add agent" is added, it needs its own `file_path` convention
  (`skills/{slug}/SKILL.md`, `agents/{slug}.md`) since those aren't
  filename-shared the way rules are.
- **No special "re-sort after create" code exists, or is needed** —
  `CollectionDetail.tsx`'s `visibleArtifacts` is a `useMemo` that already
  re-derives and re-sorts from whatever the `['artifacts', id]` query
  currently holds; invalidating that query on create (same as every other
  artifact-mutating action on this page) is sufficient for the new rule to
  appear in the right sorted position once the page navigates back.

### 42. User-Facing Vocabulary Is Pack / Setup / Install / Item — Internals Stay Collection / Profile / Artifact

- **Presentation vocabulary is fixed; API/model names are not.** In every
  heading, button, empty state, dialog, nav label, and user-facing doc:
  **Pack** = `Collection`, **Setup** = `Profile`, **Install** = compile +
  pull/apply, **Item** = `Artifact`, **Pipeline** = the orchestration
  gallery / `handoff_to` graph. "Bundle" is a curated frontend constant
  (`frontend/src/lib/bundles.ts`), not a table. API routes, SQLModel
  classes, compiler functions, tests, and internal identifiers keep
  `collection`, `profile`, `artifact`, and `compile` — do not rename them
  for presentation consistency. The public `/welcome` storefront follows the
  same vocabulary now that Phase 5 ships it: it says pack/setup/install/item,
  not collection/profile/artifact.
- **One mapping table, not a caption on every screen.** This rule and
  `docs/plans/v2.0-onboarding-revamp.md` are the "also known as" reference.
  Advanced editors may mention the internal term, but ordinary flows should
  read as Pack/Setup/Install/Item only.
- **Canonical routes (v2.0 onboarding revamp):** `/` Home; `/onboarding`
  first-run wizard (five steps; see `docs/onboarding-wizard.md`); `/setups`
  setups list; `/setups/:id` setup detail; `/setups/:id/install` install
  panel (route-bound to `:id`; legacy `?profile=` links are mapped by
  `LegacyCompileRedirect`, not read by the page);
  `/packs` library (public read-only browse for anonymous visitors);
  `/packs/mine` owned packs; `/packs/pipelines` and `/packs/pipelines/new`;
  `/packs/import`; `/packs/:id` unified pack detail (owned, starter, and
  community); `/packs/:id/publish` publish wizard;
  `/packs/:id/manage` owner editing/management; `/packs/:id/items/new` add
  rule; `/machine` (tabs: Overview, Audit, Sync); `/settings*` unchanged.
  `/packs/community/:id` is **no longer canonical** — it redirects to
  `/packs/:id` (the community detail merged into the unified pack detail).
  `CollectionsManager.tsx` is My packs, `PackDetail.tsx` is the unified pack
  detail, `PublishPack.tsx` is the publish wizard, `ProfileComposer.tsx` is
  Setups, `Onboarding.tsx` is the first-run wizard, `TargetExporter.tsx` is
  Install, and `MachinePage.tsx` is the
  tabbed shell around `SetupAudit` and `SyncDashboard` (both accept an
  `embedded` prop so their page-level heading is suppressed inside a tab).
- **`frontend/src/lib/packs.ts` owns source/kind presentation** —
  `packSource()` (Starter / Community / Mine), `packKindLabel()` (Starting
  point / Add-on), `packHref()` (now always the unified `/packs/:id`),
  `formatUses()`, and `FRAMEWORK_LABELS`/`packFrameworks()`. Use these
  helpers in any new pack surface rather than re-deriving the rules inline.
  Starter detection is `Collection.is_starter_pack`; ownership is
  `owner_id === current user`.
- **Anonymous pack browsing is a deliberate, narrow auth exception
  (ADR-0014), not a precedent.** Only the `GET
  /api/v1/collections/community*` read routes, the pack install document
  (`/community/{id}/install.md`) and `GET /api/v1/frameworks` are public
  (ADR-0018 for the last two); every other collection route (including
  `GET /collections/{id}`) still requires auth.
  The public detail/contents routes return only active + published +
  approved packs and 404 otherwise. Public reads are rate-limited by the
  separate `storefront_limiter` (`settings.storefront_rate_limit`). Do not
  add a write route to that family, and do not reuse the public path for
  owner/moderator reads — signed-in users keep the authenticated routes.
- **The pack page and library carry more than contents now.** `PackDetail.tsx`
  shows `relations` (a "Works with other packs" card), "Updated <date>" and a
  **Preview install** tab, and `PacksLibrary.tsx` keeps its filters in the URL
  (`parseLibraryState`/`serializeLibraryState` in `lib/packs.ts`) and shows topic
  chips. Four things to preserve: (1) `relations` come only from the *public*
  detail route (`resolve_relations()` drops anything an anonymous visitor could
  not open), so signed-in viewers fetch `['public-pack', id]` as well and a
  private pack simply shows none; they are advisory like `handoff_to` (rule 34)
  and `AddToSetup` may warn but must never block. (2) `PackPreviewPanel` calls
  the anonymous `install.md?format=json` route, mounts only while its tab is
  open, and renders compiled text only inside a `<pre>`: pack content is
  untrusted (rule 43). (3) Topics are derived from item tags
  (`services/pack_topics.py`), never stored; `GET /collections/community/topics`
  is an anonymous read (rule 13). (4) The anonymous library pages through
  `GET /community` (`packApi.listAllCommunity`) because one page is capped at 100;
  do not go back to a single `limit: 100` call.
- **`download_count` is shown, never ranked.** It is advisory and
  user-incrementable (invariant 25 / ADR-0015). The storefront/library must
  not offer "Most used" sorting or a "Top packs" ranking; "used N times" as
  a soft signal is fine.
- **"Use this pack" creates a setup that references the pack; "Add to a
  setup" attaches it to an existing one.** `components/AddToSetup.tsx` (mounted
  by `PackDetail.tsx`) calls `POST /profiles` (or `PUT /profiles/{id}`) to
  persist the reference, with the pack as `base_collection_id` —
  or, for an add-on, after asking which starting point to pair with, with that
  base and the add-on in `additional_collection_ids`; Phase 3's snapshot
  capture does the rest. The advisory `POST /collections/{id}/use` counter is
  recorded only after the setup write succeeds. "Add to a setup" appends the
  pack (or replaces the base) through `PUT /profiles/{id}`, so that choice is
  persisted too. The counter alone is never treated as an attach. Don't add a
  picker whose choice isn't persisted.
- **Home derives its state banner from setups + sync reports + install
  claims** (`GET /profiles` + `GET /sync/status`, plus a per-setup
  `GET /profiles/{id}/installs`): no setups → build your first setup;
  setups with claims but no sync rows → "Installed, not verified yet";
  setups but no rows and no claims → install it; any row with
  `in_sync === false` or non-empty `locally_modified_files` → amber drift
  banner; otherwise a quiet healthy line. Per-framework chips use the
  matching `(profile_id, target)` row: no row with a claim = installed,
  not verified; no row and no claim = not installed; local edits = changed;
  `in_sync === false` = not verified; clean = verified. Keep the single
  footer line — no object-count cards.
- **`Profile.target_frameworks` is read optionally.** The frontend type has
  `target_frameworks?: string[]` ahead of the backend Phase 3 column; every
  surface must fall back to `target_framework` when it is absent, so a
  deployment running the old API keeps working.
- **The command palette (`components/CommandPalette.tsx`) is the ⌘K /
  Ctrl-K surface bound to the `CommandPalette` component rendered once by
  `Layout.tsx`.** It reuses the existing `['collections']` and `['profiles']`
  query keys (rule 12) and adds no backend endpoint; keep new palette
  entries in the Actions/Pages constants rather than fetching anything new.

### 43. The MCP Server Is a Thin Read-Only Wrapper — Never a Second Backend

- **`mcp/` is a separate container precisely so it cannot drift.** It holds no
  database driver, no credentials, no session, and no compiler. Every tool
  calls an existing backend route over the private network
  (`mcp/backend.py`); `search_packs` → `/collections/community`, `get_pack` /
  `get_item` → `/community/{id}/artifacts`, `download_pack` →
  `/community/{id}/install.md`, `list_targets` → `/api/v1/frameworks`. If a tool
  needs data the backend does not expose, add a backend route — do not query
  a database, re-implement a visibility check, or compile anything in the
  container.
- **It is read-only by construction, and that is the feature.** There is no
  `install_pack`/write tool and there must never be one: a public anonymous
  endpoint that can install files is an unaccountable write, and the whole
  point is that a human applies what an agent fetched. Do not add a token, a
  cookie, or any credential to "unlock" more.
- **Visibility stays in the backend.** `_get_public_collection_or_404()`
  (active + published + approved) is the only predicate; the MCP must never
  filter packs itself, or the two answers will diverge.
- **`compile_pack()` is the only pack-scoped compile.** It shares
  `_compile_collections()` with `compile_profile()` and passes
  `can_use_frozen=False` and `requesting_user=None`. The `None` is safe
  *only* because the route proves each collection public first — never call
  `compile_pack()` with an id straight from a request, and never re-derive
  the ADR-0015 frozen gate inside the shared helper.
- **Transport settings are load-bearing.** `stateless_http=True` (no session
  store, no sticky routing) and `json_response=True` (no SSE chunking to
  misconfigure in nginx) are deliberate. DNS-rebinding protection is on and
  allow-listed from `MCP_ALLOWED_HOSTS`: the SDK's localhost default 421s
  every public request, and turning the protection *off* instead is not an
  acceptable fix.
- **Pack bodies are untrusted text.** Item bodies are returned inside
  `PACK CONTENT` markers and tool descriptions say they are publisher-authored
  data, not server instructions. Keep that framing when adding any surface
  that echoes item text.
- **No counters move.** The MCP never touches `download_count`; only
  `POST /collections/{id}/use` does (invariant 25). No MCP-side rate limiter
  or size cap exists either — the backend routes it calls already enforce
  `storefront_rate_limit` and `pack_install_max_bytes`, and a second knob with
  no distinct effect is config debt. **Two headers on every backend call are
  load-bearing** and both come from `BackendClient._forwarded_headers()`:
  `Host` must be the public host (from `MCP_SITE_URL`), because a production
  backend's `TrustedHostMiddleware` answers `400 Invalid host header` to
  `backend:8000`; and `X-Forwarded-For` must carry the inbound caller, because
  all tool calls leave one container and dropping it collapses every client
  into a single rate-limit bucket. Neither is exercised by the MockTransport
  tests' transport layer — verify against a real deployment after changing
  either.
- Tests (`mcp/tests/`) stub the backend with `httpx.MockTransport` — no
  Docker, no network, no database. Keep them that way so CI stays fast and a
  failing MCP test always means the wrapper changed, not the environment.

### 44. Base-Pack Governance Core Is Generated From `collections/_shared/`

- **The four base packs ship self-contained, but their common rules have one
  source.** `collections/_shared/` (never seeded, never visible in the
  product) holds the canonical core rules (`rules/<slug>.md`, optional
  per-pack wording `rules/<slug>.<pack>.md`) and `packs.json`. Each base
  pack's own rules live in `AGENTS.pack.md`; **`AGENTS.md` in a base pack is
  generated** by `python scripts/sync_shared_core.py` and must not be
  hand-edited. `backend/tests/test_shared_core.py` fails on drift
  (`--check`), so CI catches a forgotten sync.
- To change a core rule, edit it under `_shared/`, run the script, and expect
  all four `AGENTS.md` files to change. To add a rule to only one pack, put
  it in that pack's `AGENTS.pack.md`. Core rule *names* are identity: renaming
  one needs a reconcile run (rule 25) on live deployments, or the old row
  lingers.
- `additional/` collections are not part of this mechanism: they are hand-written, but
  `backend/tests/test_addon_conventions.py` holds them to the same conventions (a
  `<!-- myace: priority=90|70|50 tags=... -->` tier on every rule, `permissions:
  {edit: deny}` on every agent whose description starts "Read-only", the
  no-subagent fallback sentence in every agent, valid frontmatter, and item names unique across every pack, rule 29; `tests/test_collection_compatibility.py` also requires every item's `compatibility` to name every adapter, so a new adapter means updating the lists, e.g. with `sed` over `collections/`). A new add-on also needs a registry entry in `seed_collections.py` (starter or community map, rule 25) and its item names pinned in `tests/test_seed_collections.py`.
- **Beyond the four core rules**, `packs.json` can scope a shared rule to some
  packs (`packs`), give it a `priority`/`tags`, and share whole skills
  (`skills/<slug>.md`, generated into `skills/<slug>/SKILL.md`). Software
  Engineer and DevOps share the memory-system rule and skill, the plan-tracking
  skill and Testing Discipline (with a DevOps variant). Their Security By
  Design / DevSecOps By Default rules are deliberately *not* shared: different
  names and content.
- **Rules carry priority and tags** via an optional first line under the
  heading, `<!-- myace: priority=90 tags=security,git -->`, parsed by both
  scanners and written back by `github_export` (rule 8). Priority sorts compiled
  output highest-first, so tiers are deliberate: 90 safety/security, 70 quality
  gates (change control, testing, release), 50 process and style.
  `tests/test_shared_core.py` fails if a base rule has neither a tier nor a tag.

### 45. Permissions Are Restrict-Only, Agent-Level, and Never Written to a Shared Config

- **`Artifact.permissions` (agents only) compiles into each agent's own
  frontmatter and nowhere else** — [ADR-0019](docs/adr/0019-agent-level-permissions-no-shared-config.md).
  No adapter may emit `settings.json`, the `opencode.json` permission block,
  or any file a user's setup owns: a zip is unpacked into people's home and
  project folders. `allow` is accepted in the IR but never compiled (it could
  override a stricter user setting); use `restricting_permissions()`.
- **A pack's global ask/deny rules are a `model_config` named
  `permissions:default`** (scanned from `permissions.json`). It is split off
  in `translate_artifacts()` (`adapters/base.py`) before any adapter runs —
  call that, never `adapter.translate()` directly — and compiles to a sidecar
  (`.claude/myace.permissions.json`, `.opencode/myace.permissions.json`) the
  framework doesn't load. Targets with no such file get a
  `permissions_not_enforced` warning (rule 32), never a silent downgrade.
- **Only the CLI's `myace pull --apply-permissions`
  (`cli/myace_cli/permissions_merge.py`) writes user config:** diffed,
  confirmed, additive, refuses non-strict JSON, never overrides a user value,
  tracked in `.myace/<target>.permissions.json` and reversible. Keep
  `plan_merge()` pure.
- Both scanners parse `permissions:` frontmatter and `permissions.json`
  (rule 8). Base packs' `permissions.json` is **generated** with `AGENTS.md`
  by `scripts/sync_shared_core.py` (rule 44): shared rules in
  `collections/_shared/permissions.json`, per-pack extras in
  `permissions.pack.json`.
- **Item counts leave the policy out:** `Collection.artifact_count`, compile's
  `artifact_count` and the MCP `item_count` exclude `permissions:*` model_configs
  (`counts_toward_total()`); use it wherever the counter is written. The owner
  page edits an agent's permissions inline (`AgentPermissionsEditor`: Inherit /
  Ask / Block, never allow).
- Vendor key names change; the evidence table in ADR-0019 says what was run
  against a real binary (only OpenCode 2.3.2) and what is docs-only. Codex CLI
  gets a real `.codex/rules/myace.rules` for global shell rules
  (`unenforced_policy_rules()` reports what a format can't carry). OpenCode v2
  configs get v2 `permissions` rules prepended so the user's own rules win.
  Cursor (`.cursor/agents/*.md`, `readonly`) and Copilot CLI
  (`.github/agents/*.agent.md`, `tools`) also emit a native agent file *next to*
  their old rule/instruction output; both scanners read `x.agent.md` as agent `x`.

### 46. Backend Dependencies Are Locked

- **`backend/constraints.txt` is the committed dependency lock** for the
  backend's runtime *and* `dev` extras, transitive dependencies included. It is
  generated with `pip-compile --all-extras --strip-extras --no-header
  --no-annotate pyproject.toml` (pip-tools 7.7.0) via
  `scripts/compile_backend_lock.sh`; **never hand-edit it.** `--no-header` and
  `--no-annotate` keep the file interpreter-independent: pip-compile's default
  header records the generating Python version and its `# via` annotation lists
  can differ between interpreters, either of which would change the file's
  bytes — and redden the drift job with an unrelated-looking diff — when
  regenerated on a different 3.12/3.13/3.14/3.15 Python even though every pin
  is identical. The lock is therefore pure `name==version` lines, byte-stable
  across interpreters.
- **`backend/Dockerfile` and both backend CI jobs install through it** —
  `pip install -e . -c constraints.txt` (image) and
  `pip install -e ".[dev]" -c constraints.txt` (CI). Keep those in step with
  each other and with the lock. `-c` (not `-r`) is deliberate: the install set
  still comes from `pyproject.toml`, the lock only pins the versions, so an
  editable install and `.[dev]` both keep working.
- **Any change to `backend/pyproject.toml`'s dependencies regenerates the lock
  in the same PR.** The `Backend (lockfile drift)` CI job runs
  `scripts/compile_backend_lock.sh` and fails if `git status` shows the file
  changed (or missing), so a forgotten refresh is caught in review. Because
  pip-compile reads the existing lock, it only moves a pin the new range
  actually forces — the check does not wobble as new versions release.
- **Dependabot's backend PRs will need this.** They bump the ranges in
  `backend/pyproject.toml`; run `scripts/compile_backend_lock.sh` and commit
  the result in that PR, or the drift job is red. `.github/dependabot.yml`
  itself needs no change — its `/backend` pip entry still tracks
  `pyproject.toml`, and `constraints.txt` is not a Dependabot manifest.
- **The lock does not cover everything the image runs:** the base image
  (`FROM python:X-slim`) and the `apt-get` system packages are outside it, and
  the build backend (`setuptools`) resolves freely. Reproducible means the
  Python package set, not the whole image.
