# CLAUDE.md

## What Mixd Does

**Music metadata hub** — reclaims listening data from Spotify, Last.fm, and MusicBrainz, unifies it across services, and lets users build smart playlists via declarative workflow pipelines. Users own their data, not platforms.

## Core Principles

- **Clean breaks** over backward compatibility
- **Batch-first** — design for collections, single items are degenerate cases
- **User goal-focused** — design around "what is the user trying to accomplish?" not "what can our APIs do?"
- **Multi-user** — design for concurrency, multi-tenancy (RLS), and shared-cache thundering-herd; `DEFAULT_USER_ID = "default"` is local-dev only
- **Public repo** — everything committed here is public: no home address, account details, or details from the maintainer's private notes, other projects, or private repos, in code, docs, backlog notes, or commit messages

## Architecture

**Layer invariants**:
- `domain/`: entities `@define(frozen=True, slots=True)`, pure (no I/O), imports only domain + stdlib
- each layer imports inward only (Interface → Application → Domain ← Infrastructure); never reach sideways/outward
- `interface/` data access only via `execute_use_case()`; API route handlers stay 5–10 lines
- `application/` owns transactions (`async with uow:`); Commands/Results are frozen attrs

Exceptions to the import and data-access lines are the `ignored_imports` in `pyproject.toml`, each with its reason; CI fails on any other. `ChatUseCase` is the one use case that owns no transaction.

The rules in `.claude/rules/` load when you read, edit, or write a matching file, and not when a shell command such as `sed -i` changes one, so read a file of that kind first.

## Essential Commands

Docker must be running — tests use testcontainers PostgreSQL.

**`.env.local`'s DATABASE_URL points at production and loads for every command**: `mixd`, ad-hoc scripts, `alembic`, and `pnpm dev`, which migrates that database and then runs the API and its scheduler on it. Put the local URL on the same command line each time, because an `export` doesn't last to an agent's next Bash call. `pytest` is safe (testcontainers). `mixd whoami` shows which database and user a command resolves to.

```bash
uv run pytest                    # Fast tests (<1min); -m "" adds the slow ones (~3.5min)
uv run ruff check . --fix && uv run ruff format .
uv run basedpyright              # Type check (src/ and scripts/)

DATABASE_URL='postgresql+psycopg://mixd:mixd@localhost:5432/mixd' uv run alembic upgrade head
DATABASE_URL='postgresql+psycopg://mixd:mixd@localhost:5432/mixd' uv run alembic revision --autogenerate -m "description"
DATABASE_URL='postgresql+psycopg://mixd:mixd@localhost:5432/mixd' pnpm dev   # PostgreSQL + API + Vite

pnpm --prefix web dev            # Vite only (when the API is already running)
pnpm --prefix web test           # Vitest
pnpm --prefix web check          # Biome + tsc
pnpm --prefix web sync-api       # Export the OpenAPI schema + Orval codegen
```

## Planning a Feature

Every feature serves a persona ([docs/personas.md](docs/personas.md)) and a user story ([docs/web-ui/01-user-flows.md](docs/web-ui/01-user-flows.md)) backed by a backlog spec ([docs/backlog/](docs/backlog/)). Propose updates to 01-user-flows.md if development reveals gaps.

## Testing

Every behavior change ships with a test that fails without it. No behavior change, no new test → `.claude/rules/test-value.md`.
While you work, run the tests for what you changed. Run `uv run pytest` and `pnpm --prefix web test` once before committing. A risky change, such as a migration, gets as many checks as it needs.

**The full release gate** is in `.claude/skills/release/gate.md` (`/release` step 6), which mirrors `.github/workflows/ci.yml`. Run that rather than reconstructing the list by hand.

## Documentation

`docs/README.md` is the index. `docs/decisions/` holds slow decisions that are still open, each with an evidence ledger: append a row when your research finds something relevant.
