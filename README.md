# Mixd

**Personal music metadata hub — own your data, put it to work on your terms, and share it without exploitation.**

Streaming services lock your listening history, likes, and playlists behind proprietary algorithms you can't customize. Mixd puts you in control: import your data, sync it across services, build smart playlists using criteria *you* define, and share your taste with friends — without your data being scraped, sold, or fed to someone else's algorithm.

## What You Can Do

Everything you can do in the web UI or CLI, the in-app AI assistant can do too — a [parity contract](docs/web-ui/capability-matrix.md) enforced in CI, so the assistant never falls behind the app. The same tools are exposed to external agents over the [Model Context Protocol](docs/guides/mcp.md), so you can drive your library from Claude Desktop, Cursor, or Claude Code.

### Own Your Data

Import your music data into a unified PostgreSQL database that *you* host and control.

- **Listening history** — Last.fm scrobbles (ongoing via API) and Spotify play history (GDPR export)
- **One rating per song** — a like on Spotify or Apple Music rates it, and your rating likes it on each service
- **Playlists** — backup any Spotify playlist locally with full track metadata
- **Track identity** — automatic cross-service matching via Spotify IDs, ISRCs, MusicBrainz, and fuzzy metadata. Manual review for gray-zone matches.

### Sync Across Services

Push and pull data between Spotify, Last.fm, and MusicBrainz — operations no single platform offers.

- **Likes sync** — likes on Spotify and Apple Music rate your songs, and your ratings are likes on Spotify, Apple Music and Last.fm
- **Playlist linking** — link a canonical playlist to Spotify and sync changes in either direction
- **Enrichment** — pull play counts from Last.fm, explicit flags from Spotify, and recording IDs from MusicBrainz
- **Play history dedup** — cross-service deduplication merges Spotify and Last.fm play records for the same listening event

### Build Smart Playlists

Create declarative workflow pipelines from composable building blocks. Source tracks, enrich with cross-service data, filter and sort by your criteria, and push results to Spotify.

| Category | Nodes |
|----------|-------|
| **Source** | Rated tracks, play history, any linked playlist (Spotify or canonical) |
| **Enrich** | Play counts (Last.fm), explicit flags (Spotify), play history from your database |
| **Filter** | By play count, release date, liked status, duration, explicit content, play recency, artists — or exclude tracks in other playlists |
| **Sort** | By any metric, release date, play frequency, date added, first/last played, or weighted shuffle |
| **Select** | Top N, last N, random N, or a percentage |
| **Combine** | Merge, concatenate, interleave, or intersect multiple track sources |
| **Destination** | Create or update playlists (locally and on Spotify) with template naming |

Workflows run via CLI or the web UI's visual editor with live per-node progress.

### Web Interface

A full-featured web UI for browsing and managing your music library.

- **Dashboard** — library stats, connector health, data quality signals
- **Track library** — trigram search, keyset pagination, detailed track info with cross-service mappings
- **Playlist management** — CRUD, connector linking, push/pull sync
- **Visual workflow editor** — drag-and-drop DAG builder with node palette, config panel, undo/redo, dry-run preview
- **Live execution** — watch workflows run node-by-node with real-time SSE progress, then inspect per-track decisions in run history
- **Track operations** — provenance tracking, duplicate merge, manual relink/unlink, match review for gray-zone mappings

### AI Assistant & Agents

Drive your whole library in plain English — from an in-app assistant or your own agent. Every capability is a tool in one shared registry, so the assistant, agentic features, and external clients never drift from the app.

- **In-app assistant** — describe what you want ("build a playlist of upbeat tracks I haven't played in six months", "tag everything in Revival with `context:sunday`") and the assistant does it. Anything you can do in the web UI or CLI, it can do — a [parity contract](docs/web-ui/capability-matrix.md) enforced in CI.
- **Nothing mutates silently** — every write is two-phase: the assistant previews exactly what will change and commits only on your confirmation.
- **Agentic depth** — it composes batch operations in a code sandbox, delegates deep analysis to a research subagent, and manages long sessions with tool search + per-request effort, so multi-step asks stay fast and affordable.
- **Bring your own key, per user** — opt in with your own Anthropic API key; each user's assistant is scoped to their own library via the same row-level security the web UI uses.
- **Model Context Protocol** — the same tools are exposed to external MCP clients (Claude Desktop, Cursor, Claude Code) over stdio, so you can point an existing agent at mixd. See the [MCP guide](docs/guides/mcp.md).

## How It Works

Three surfaces (CLI, Web, and AI agents) over a shared application core, built on Clean Architecture with domain-driven design. The assistant and MCP server are thin transports over one **tool registry** — a parity-classified set of `ToolSpec`s adapting the same use cases the CLI and Web call — which is what keeps agent capabilities in lockstep with the app.

```
CLI (Typer + Rich)       ─┐
Web (React + FastAPI)    ─┼→ Use Cases → Domain Logic ← Connectors (Spotify, Last.fm, MusicBrainz)
AI assistant + MCP agents─┘  (via shared tool registry)  ← PostgreSQL/SQLAlchemy (async)
```

Workflows are declarative pipelines: **Source → Enrich → Filter → Sort → Select → Destination**. Tracks flow through nodes that compose freely. The pipeline engine — a stdlib-`asyncio` executor — runs each DAG level concurrently and tracks progress; retries live in the connector layer.

**Stack**: Python 3.15, PostgreSQL + SQLAlchemy 2.0 async (psycopg3), attrs, httpx, FastAPI, React 19, Vite 8, Biome, Tailwind CSS v4, Tanstack Query, Anthropic Claude + Model Context Protocol (agentic assistant)

## Quick Start

```bash
git clone https://github.com/w-ash/mixd.git && cd mixd
cp .env.example .env          # Add your Spotify and Last.fm API credentials
docker compose up -d           # Start PostgreSQL
uv sync                        # Install Python dependencies
uv run alembic upgrade head    # Run database migrations
mixd connectors              # Verify service connections
```

```bash
# Import your data
mixd sync run spotify:likes       # Liked songs become at least Yah
mixd sync run lastfm:plays        # Import listening history

# Run a workflow
mixd workflow                     # Interactive workflow browser

# Launch the web UI
pnpm dev                            # Starts PostgreSQL + API + Vite dev server

# Drive mixd from an MCP client (Claude Desktop, Cursor, Claude Code)
mixd mcp install                    # Print the config snippet to register mixd
```

Full setup: [docs/development.md](docs/development.md) — CLI reference: [docs/guides/cli.md](docs/guides/cli.md) — MCP setup: [docs/guides/mcp.md](docs/guides/mcp.md)

## Documentation

- **Using mixd?** → [docs/guides/](docs/guides/) — workflows, likes sync, CLI reference, MCP
- **Contributing?** → [docs/development.md](docs/development.md) then [docs/architecture/](docs/architecture/)
- **Roadmap & backlog** → [docs/backlog/](docs/backlog/)
- **Full index** → [docs/README.md](docs/README.md)

## License

AGPL-3.0 — see [LICENSE](LICENSE) for details.
