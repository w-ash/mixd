# Running & Deploying Mixd

> **Never `pip install mixd`.** The name is taken on PyPI by an unrelated project
> (a Cloudflared tunnel dev-server, last published 2025-08) — installing it gets you
> someone else's package, not this one. Mixd is never published to PyPI; it is a
> uv-workspace-local package, installed only by `uv sync` from this repo. The
> `mixd` and `mixd-api` commands come from that local install.

## Local Development

### Quick start

```bash
pnpm dev
```

This single command:
1. Starts PostgreSQL via Docker Compose
2. Runs Alembic migrations (`alembic upgrade head`)
3. Starts the FastAPI server on port 8000 (with hot-reload)
4. Starts the Vite dev server on port 5173 (with HMR)
5. Opens the browser once the API health check passes

### Individual commands

When you need finer control:

```bash
docker compose up -d                    # Start PostgreSQL only
uv run alembic upgrade head             # Run migrations
uv run mixd-api                       # API server (hot-reload on src/)
pnpm --prefix web dev                   # Vite dev server (HMR)
```

### Docker Compose profiles

```bash
docker compose up -d                        # Default: PostgreSQL only (for pnpm dev)
docker compose --profile full up --build    # Full stack: PostgreSQL + app container
```

The `full` profile builds the production Dockerfile and runs the app in a container — useful for testing the production build locally before deploying. It connects as `mixd_app`, the role that the row-level security policies apply to; `pnpm dev` connects as the `mixd` superuser, which bypasses them.

PostgreSQL creates `mixd_app` with a new data volume. For a volume that already exists, run once:

```bash
docker compose exec -T postgres psql -U mixd -d mixd < docker/init-app-role.sql
```

### Environment configuration

Copy `.env.example` to `.env` and fill in credentials:

```bash
cp .env.example .env
```

Required for full functionality:
- `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` — [Spotify Developer Dashboard](https://developer.spotify.com/dashboard)
- `LASTFM_KEY` / `LASTFM_SECRET` — [Last.fm API](https://www.last.fm/api/account/create)
- `DATABASE_URL` — defaults to local Docker Postgres (`postgresql+psycopg://mixd:mixd@localhost:5432/mixd`)

## Deploying to Fly.io

### First-time setup

1. Install the [Fly CLI](https://fly.io/docs/flyctl/install/)

2. Create the app (already done — `fly.toml` exists):
   ```bash
   fly launch  # Only needed once; app name: mixd, region: sjc
   ```

3. Create a [Neon](https://neon.tech) PostgreSQL project and copy the **pooler** connection string from the dashboard.

4. Set required secrets:
   ```bash
   fly secrets set \
     DATABASE_URL=postgresql://user:pass@ep-xxx-pooler.region.aws.neon.tech/neondb?sslmode=require \
     SPOTIFY_CLIENT_ID=... \
     SPOTIFY_CLIENT_SECRET=... \
     SPOTIFY_REDIRECT_URI=https://your-app.fly.dev/auth/spotify/callback \
     LASTFM_KEY=... \
     LASTFM_SECRET=...
   ```

   Optional — restrict access to specific accounts. `ALLOWED_EMAILS` is a
   comma-separated list; when unset, anyone with valid auth can sign in.
   ```bash
   fly secrets set ALLOWED_EMAILS=alice@example.com,bob@example.com
   ```

   A user changes the address of their account themselves, under Settings →
   Account. With a list, you change it twice. Each time the app restarts, so
   check that no import is running.
   1. **Before**: add the new address and keep the old one. Until then mixd
      refuses the change, because it would lock the user out.
   2. **After the user has changed it**: take the old address off. Give it 15
      minutes, because a sign-in token names the old address until it ends. A
      connected MCP client gets a new token by itself.

   Do both in one go, with the user at hand. The list lets in whoever has the
   address, and between the two steps somebody else could make an account with it
   first.

   A user who can't read mail at the old address and has no password, or forgot
   it, can't prove who they are. mixd has no way around that.

   Optional — Sign in with Apple. Set Apple up in Neon first
   ([guide](https://neon.com/docs/auth/guides/setup-oauth#apple-setup)). While
   this is unset, the web app shows no Apple button.
   ```bash
   fly secrets set APPLE_SIGN_IN=true
   ```

   Optional — the chat assistant (v0.9.0). Sets one deployment-wide key; when
   unset the assistant is simply unavailable and the rest of the app is
   unaffected. (Per-user keys are planned in v0.9.0.1 — see the backlog.)
   ```bash
   fly secrets set ANTHROPIC_API_KEY=sk-ant-...
   ```

   Optional — Remote MCP (v0.9.5). Exposes the tool registry to external MCP
   clients over authenticated HTTPS at `https://mixd.me/mcp` (OAuth 2.1). When
   `MCP_OAUTH_SIGNING_KEY` is unset the whole remote-MCP surface (`/mcp`,
   `/authorize`, `/token`, the `.well-known` documents) is simply absent — the
   rest of the app, and the local stdio MCP server, are unaffected. Generate the
   Ed25519 signing key once and store it base64-wrapped (Fly-secret friendly):
   ```bash
   # Generate an Ed25519 PKCS8 PEM, base64-encoded for the secret store:
   python -c "from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey; from cryptography.hazmat.primitives import serialization; import base64; print(base64.b64encode(Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())).decode())"

   fly secrets set \
     MCP_OAUTH_SIGNING_KEY="<base64 output above>" \
     MCP_RESOURCE_URI=https://mixd.me/mcp
   ```
   `MCP_RESOURCE_URI` is the **canonical** audience every token is bound to — set
   it to your public custom domain, not the `*.fly.dev` alias. The app answers on
   both hosts, but tokens always carry `aud=https://mixd.me/mcp`. The OAuth issuer
   defaults to that URI's origin (`https://mixd.me`); only the owner's accounts on
   `ALLOWED_EMAILS` can complete consent. Rotating the signing key invalidates all
   outstanding access tokens (clients transparently re-run consent). See the
   [MCP guide's security model](guides/mcp.md#remote-production-connection).

5. Deploy:
   ```bash
   fly deploy
   ```

### Database roles

Row-level security filters rows only when the app's role cannot bypass it, so production uses two roles:

| Secret | Role | Used by |
|---|---|---|
| `DATABASE_URL` | `mixd_app`, no `BYPASSRLS`, pooled host | The app |
| `MIGRATION_DATABASE_URL` | The owner, direct host (no `-pooler`) | `alembic`, which the release command runs, and the work that must see every user's rows: the startup run reaper, the deploy busy gate, `mixd admin reset`, the change of an account's address (it writes Neon's `neon_auth."user"` and `neon_auth.verification`, and two tables of mixd), and the cross-user scripts |

Without `MIGRATION_DATABASE_URL`, everything uses `DATABASE_URL`. If that is the owner, the app works but the policies filter nothing, and startup logs `Row-level security is NOT enforcing`.

If `DATABASE_URL` is `mixd_app` and `MIGRATION_DATABASE_URL` is missing, nothing deploys until you set it: `alembic` refuses to run as a role that does not own the schema, and the busy gate reports `busy: true` with a `busy_probe_error`, because it cannot see the runs. A change of address answers 503 and changes nothing.

Migration 063 grants table access to the `mixd_readwrite` group role, for current tables and for every table that the same owner creates later. The login role gets its access by joining the group.

On Neon, `mixd_app` also holds grants of its own, because `--access read_write` makes them. Leaving the group, or downgrading 063, therefore does not remove its access. To remove it, run as the owner: †

```sql
REVOKE mixd_readwrite FROM mixd_app;
GRANT mixd_app TO CURRENT_USER;  -- DROP OWNED needs the role's own rights
DROP OWNED BY mixd_app;          -- it owns no table; this drops its grants
```

**Turn enforcement on**, once, after v0.12.1.6 or later is live. The SQL is tested on PostgreSQL 17; the steps marked † have not been run on Neon or Fly.

1. Create the login role. Without `--access`, or in the Neon Console, the role [bypasses row-level security](https://neon.com/docs/manage/roles#the-neonsuperuser-role). †
   ```bash
   npx neon@latest roles create --name mixd_app --access read_write
   ```
2. In Neon's SQL Editor, as the owner, add it to the group. The query must return `f`. Then run `scripts/sql/cross-tenant-track-references.sql`: every count must be 0, because a track that another user's rows point at can no longer be merged. †
   ```sql
   GRANT mixd_readwrite TO mixd_app;
   SELECT rolbypassrls FROM pg_roles WHERE rolname = 'mixd_app';
   ```
3. Stage both secrets. This restarts nothing. †
   ```bash
   fly secrets import --stage   # type both lines, then Ctrl+D
   MIGRATION_DATABASE_URL=<owner URL, direct host>
   DATABASE_URL=<mixd_app URL, pooled host>
   ```
4. Ship the next release, which applies them. Without one, run `fly secrets deploy` while no import is running. `fly logs` must then show `Row-level security is enforcing`. Sign in, open the library, and run an import. †

**Roll back** by setting `DATABASE_URL` to the owner's pooled URL again. Do this first if you go back to a release before v0.12.1.6, whose deploy gate can't see running imports as `mixd_app`. The role and its grants can stay. †

On another PostgreSQL host, the migrating role needs `CREATEROLE`. If it does not have it, an administrator runs `CREATE ROLE mixd_readwrite NOLOGIN;` before the deploy, and does the `GRANT` in step 2.

### Automated deploys (CI/CD)

`/release` puts a tagged version on `main`. Then:

```bash
scripts/deploy.sh
```

It stops at the first failure and names the run. Fix the cause and run it again.

1. It pushes `main` and waits for CI: lint, types, tests, and the migrations on a Neon branch.
2. It pushes the tag, which starts `release.yml`:
   - **Release job** — publishes the tag's `CHANGELOG.md` section as the GitHub Release notes (fails if the entry is missing)
   - **Deploy job** — waits until no import is running (`scripts/check_deploy_idle.sh`), then runs `flyctl deploy`
3. Fly.io runs `alembic upgrade head` as the release command. If it fails, the old version keeps serving.
4. Fly replaces the machine, and the job then checks the live version and its database. There is one machine, so a version that cannot start is an outage: [go back to an earlier release](#go-back-to-an-earlier-release).

**Every pushed `v*` tag deploys its own version.** Several releases can wait on `main`: the newest tag carries them all, so never push an older one, or `--tags`.

**Slow data work** does not belong in a migration, because Fly stops the release command after 5 minutes. Make it work in the app that can continue where it stopped, as `mixd albums enrich` does.

The build hash is baked into the frontend at build time (`__BUILD_HASH__` in `vite.config.ts`). It appears on the login page for deploy verification.

**Prerequisite:** A `FLY_API_TOKEN` secret must exist in GitHub (Settings → Secrets → Actions). Generate one with:
```bash
fly tokens create deploy -x 999999h
```

#### When a deploy is refused

A deploy replaces the machine, which kills a running import. The deploy job therefore asks every 30 seconds, and goes ahead only when `/api/v1/health?busy=true` answers `busy: false` or Fly shows no running machine. A timeout or an error page counts as "not idle". After 30 minutes it refuses.

The job's log shows each answer:

- **`busy: true`**: wait for the import, or cancel it in the UI. With a `busy_probe_error`, the app cannot count its runs; see [Database roles](#database-roles).
- **No answer**: the app hangs. While the job waits, run `fly machine list`, then `fly machine stop <id>`; the job goes ahead at its next check. This ends any import that is still running.

To start a refused job again, choose **Re-run failed jobs** on the run in GitHub. "Re-run all jobs" fails, because the GitHub Release exists already.

### Manual deploy

Deploy from your local machine without tagging. Nothing checks for a running import:

```bash
fly deploy --build-arg BUILD_HASH=$(git rev-parse --short HEAD)
```

This builds the Dockerfile on Fly's remote builders, runs migrations, and switches traffic.

### Go back to an earlier release

An earlier release does not know the migrations that came after it, so its release command fails and Fly keeps the current release:

```
FAILED: Can't locate revision identified by '068_backfill_albums'
```

Skip that command and deploy the earlier image. The newer tables and columns stay, and the app does not read them: †

```bash
fly releases --image                                    # find the image
fly deploy --image <earlier image> --skip-release-command
```

First check each newer migration. This works when it only adds tables, columns or indexes, as 067 and 068 do. For one that changes or drops what the earlier release uses, run `alembic downgrade <the earlier release's last revision>` from the current release before you deploy. A downgrade deletes the data of the tables it drops, and 067's deletes every album. `alembic heads` in the earlier release prints that revision.

When you deploy the newer release again, its release command finds nothing to do. Tracks that the earlier release imported are on no album; the next play or likes import puts them on theirs.

### Secrets management

```bash
fly secrets list                    # View configured secrets
fly secrets set KEY=value           # Set or update a secret
fly secrets unset KEY               # Remove a secret
```

#### Encrypt the stored sign-ins

`TOKEN_ENCRYPTION_KEY` encrypts the sign-ins of the music services and the assistant's API keys in the database. Without it they are stored as plain text, and startup logs a warning.

1. Make a key and keep it in a password manager first. **If the key is lost, every service has to be connected again.**
   ```bash
   uv run python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
   ```
2. Give it to the server. `--stage` waits for the next deploy. `fly secrets deploy` applies it now and restarts the app, so check that no import is running.
   ```bash
   fly secrets import --stage   # type TOKEN_ENCRYPTION_KEY=<key>, then Ctrl+D
   ```
3. mixd encrypts a sign-in when it next writes it. Encrypt the ones that are stored already once the key is live. The first command only counts. Both need the key and the database URL of the server in their environment, and `MIGRATION_DATABASE_URL` too if you set one.
   ```bash
   uv run python scripts/encrypt_stored_tokens.py
   uv run python scripts/encrypt_stored_tokens.py --apply
   ```
4. Set the same key wherever you run `mixd` against this database. Without it, a command there can't read the sign-ins, and one that it saves is plain text again.

Backups and Neon's history keep the old plain text until they expire. To make it worthless, disconnect the services and connect them again.

### Monitoring

```bash
fly logs                            # Tail production logs (buffer ≈ 100 lines — sample fast after incidents, evidence rots in minutes)
fly status                          # Machine state and health
fly ssh console                     # SSH into the running machine
```

The health check (`GET /api/v1/health`) runs every 30s with a 30s grace period on startup.

## Infrastructure Details

| Setting | Value |
|---------|-------|
| Hosting | [Fly.io](https://fly.io) |
| Region | `sjc` (San Jose) |
| VM | `shared-cpu-2x`, 1GB, 2 CPUs |
| Scaling | Always-on (a stop would cut off a running import; see `fly.toml`) |
| HTTPS | Forced (Fly proxy terminates TLS) |
| Internal port | 8000 |
| Concurrency | Soft limit 20, hard limit 25 connections |
| Custom domain | `mixd.me` (TLS cert managed by Fly) |
| Auth | [Neon Auth](https://neon.com/docs/auth/overview) (Better Auth, EdDSA JWTs) |
| Sign in with Apple | Set up at Apple and in Neon ([guide](https://neon.com/docs/auth/guides/setup-oauth#apple-setup)), then switched on in mixd with `APPLE_SIGN_IN=true` |
| Database | PostgreSQL 17 via [Neon](https://neon.tech) (pooler endpoint, scale-to-zero) |
| CI Database | Neon branch per PR (replaces postgres container) |
| Container | Multi-stage Dockerfile (Python 3.15 + Node 26) |

## Neon Integration

### CI: Branch-per-PR

CI creates a Neon branch for each pull request, runs Alembic migrations against it, executes tests, and posts a schema diff comment if migrations changed. Branches are deleted when PRs close.

**Required GitHub config:**
- **Secret** `NEON_API_KEY` — generate from Neon Console → Account Settings → API Keys
- **Variable** `NEON_PROJECT_ID` — from Neon Console → Project Settings (currently `delicate-hill-47205215`)
