# API Contracts

> Endpoint reference for the Mixd REST API.
> Each endpoint notes which existing use case backs it and its implementation status.
> Implemented endpoints have concrete schemas; future endpoints have stub schemas.

---

## Conventions

### Base URL

All endpoints prefixed with `/api/v1`.

### Response Envelope

All list endpoints return a consistent envelope:

```json
{
  "data": [...],
  "total": 1234,
  "limit": 50,
  "offset": 0
}
```

Single-resource endpoints return the object directly (no `data` wrapper).

### Error Response

All errors follow a consistent format:

```json
{
  "error": {
    "code": "NOT_FOUND",
    "message": "Playlist 42 not found",
    "details": null
  }
}
```

Exception-to-HTTP mapping is handled by `src/interface/api/middleware.py`:

| Exception | HTTP Status | Error Code | Notes |
|-----------|-------------|------------|-------|
| `NotFoundError` | `404` | `NOT_FOUND` | Domain exception from `src/domain/exceptions.py` |
| `ValueError` | `400` | `VALIDATION_ERROR` | Input validation failures |
| `RequestValidationError` | `422` | (FastAPI default) | Pydantic schema violations (automatic) |
| `WorkflowAlreadyRunningError` | `409` | `CONFLICT` | Workflow is already executing (v0.4.1) |
| `ConnectorNotAvailableError` | `503` | `SERVICE_UNAVAILABLE` | Required connector not connected (v0.4.1) |
| Unhandled `Exception` | `500` | `INTERNAL_ERROR` | Generic message, details logged server-side |

Implemented status codes:

| HTTP Status | Meaning | Since |
|-------------|---------|-------|
| `413` | Payload too large (file upload exceeds 100 MB limit) | v0.3.1 |
| `429` | Too many concurrent operations (max 3 simultaneous imports) | v0.3.1 |

| `409` | Conflict (workflow already running) | v0.4.1 |
| `503` | Service unavailable (connector not connected) | v0.4.1 |

### Pagination

All list endpoints support `limit` (default 50, max 200) and `offset` pagination.

### IDs

All entity IDs are **integers** (matching the codebase -- `Track.id: int`, `Playlist.id: int`). Not UUIDs.

Operation IDs are **UUID strings** (from `ProgressOperation.operation_id`).

### HTTP Caching

Every GET is treated as per-user and write-invalidated, so responses default to
`Cache-Control: private, no-cache`: the browser revalidates each time, and the
weak ETag turns an unchanged body into a `304`. Two runtime-static catalogs
(`GET /workflows/nodes`, `GET /workflows/templates`) carry
`max-age=86400, stale-while-revalidate=604800`. Secret-bearing responses (the
MusicKit developer token) use `private, no-store`. Non-200 responses get no
ETag and no `Cache-Control` at all — an error is not a representation of the
resource. A new endpoint needs no change; an exception is one entry in
`_CACHE_POLICIES` in `src/interface/api/caching.py`, with a comment saying why
the response is neither user-scoped nor mutable.

---

## Shared Architecture

> CLI and Web UI call the **same use cases** through the **same runner**. No business logic lives in either interface layer.

### Code Path Convergence

Every API endpoint is a thin FastAPI route handler that calls `execute_use_case()` from `application/runner.py` — the same function the CLI invokes via `run_async()`. FastAPI calls it directly (already async); the CLI bridges sync Typer to async through `run_async()`. Route handlers contain zero business logic: parse request → build Command → `execute_use_case()` → serialize Result.

```
CLI (Typer)                          Web UI (FastAPI)
    │                                      │
    ▼                                      ▼
run_async()                          async route handler
    │                                      │
    ▼                                      ▼
execute_use_case(λ uow →             execute_use_case(λ uow →
  UseCase(uow).execute(cmd))           UseCase(uow).execute(cmd))
    │                                      │
    └──────────────┬───────────────────────┘
                   ▼
         Application Layer
         (Use Cases, Services)
                   │
                   ▼
         Domain Layer (pure logic)
                   │
                   ▼
         Infrastructure Layer
         (repos, connectors)
```

### Progress Tracking

Both interfaces share the same progress infrastructure:

- **Domain protocols** (`domain/entities/progress.py`): `ProgressEmitter` and `ProgressSubscriber` define the interface
- **Application hub** (`application/services/progress_broker.py`): `ProgressBroker` implements `ProgressEmitter` and fans out to N subscribers
- **CLI subscriber**: `RichProgressSubscriber` → Rich progress bars in terminal
- **Web subscriber**: `SSEProgressSubscriber` (new, v0.3.1) → Server-Sent Events to browser

Same use case code emits the same `ProgressEvent` objects — each interface just renders them differently.

### What This Means for Implementation

- Route handlers are ~5-10 lines each
- No new "web-specific" business logic — if the CLI can do it, the API can do it
- Each endpoint table below shows its backing use case — that's the actual code that runs

---

## 0. Health

```
GET    /health
       → { status: "ok", version: "0.3.0" }
```
- **Use case**: None (static response)
- **Status**: ✅ Implemented (v0.3.0)

---

## 0.1 Account

Both exist only on a mixd with Neon Auth, and answer `404` elsewhere. The user comes from the token.

```
POST   /account/address/check
       { new_address: str }
       → 204
```
- **Use case**: None. Refuses an address that the account can't have, before the browser asks the auth service for a code. It doesn't tell whether the address has an account. `429 RATE_LIMIT_EXCEEDED` after ten tries in a minute, so nobody can read the allowlist out.

```
POST   /account/address
       { new_address: str, code: str, password?: str, current_code?: str }
       → 204
```
- **Use case**: None (credential surface: `services/address_change.py`). `code` is the auth service's `sign-in` code for the new address. The user also proves who they are, with `password` or with `current_code`, the `email-verification` code for the current address.
- **Errors**: `422` with `INVALID_EMAIL`, `ADDRESS_UNCHANGED`, `ADDRESS_NOT_ALLOWED`, `INVALID_OTP`, `OTP_EXPIRED`, `TOO_MANY_ATTEMPTS`, `ADDRESS_TAKEN`, `INVALID_CURRENT_OTP`, `INVALID_PASSWORD` or `ADDRESS_CHANGED` (another change came first). `429 RATE_LIMIT_EXCEEDED` after five tries in a minute. `503 SERVICE_UNAVAILABLE` when the auth service gives no answer that mixd knows. The address is the old one after each of them.

---

## 1. Tracks

The Track API object is an **assembled view** composed from:
- `Track` entity (title, artists, album, duration_ms, release_date, isrc)
- `track_mappings` (connector linkage with confidence)
- `track_metrics` (collected metrics like play counts)

```
GET    /tracks
       ?q=<search>                    free-text search on title + artist + album (min 2 chars)
       ?connector=<name>              filter by connector mapping
       ?sort=<field_dir>              title_asc, title_desc, added_asc, added_desc, duration_asc, duration_desc, plays_asc, plays_desc, last_played_asc, last_played_desc (default: last_played_desc; no artist sort until artists are first-class — v0.12.1)
       ?min_plays=<int>               at least N plays (v0.10.4)
       ?never_played=<true>           zero plays (v0.10.4)
       ?library=<in|out|all>          the library's tracks, the ones outside it, or both (default: in)
       ?played_within=<days>          played in the last N days (v0.10.4)
       ?not_played_within=<days>      has plays, none in the last N days (v0.10.4)
       ?artist_id=<uuid>              credits resolved to one canonical artist (v0.12.1)
       ?album_id=<uuid>               tracks on one canonical album (v0.12.2)
       ?limit=&offset=
       → { data: LibraryTrackSchema[], total, limit, offset }
```
- **Use case**: `ListTracksUseCase` (merged search+list — `q` param triggers search)
- **Status**: ✅ Implemented (v0.3.2; play sorts/filters v0.10.4)
- **Note**: Search uses `ilike` on title, album, and `cast(artists, String)` for JSON column. Sort defaults to `last_played_desc` (NULLS LAST — never-played tracks sort last). `LibraryTrackSchema` carries `total_plays` and `last_played` from denormalized aggregate columns.
- **The library rule**: a track is in the library when it has a counted play, a like, a playlist entry, a preference or a tag, all of them the user's own. `outside_library` on `LibraryTrackSchema` and `TrackDetailSchema` is true for a track without any. The rule is one query condition (`repositories/track/library.py`) and nothing is stored, so it follows each write at once. `total` and the facets count the same tracks as the page.

```
GET    /tracks/{id}
       → TrackDetailSchema (assembled view with mappings, play summary, playlists)
```
- **Use case**: `GetTrackDetailsUseCase` (assembles from 4 repositories in single UoW scope). It answers for every track, also one with `outside_library`.
- **Status**: ✅ Implemented (v0.3.2)

```
GET    /tracks/{id}/mappings
       → { data: ConnectorTrackMapping[] }
```
- **Use case**: `GetTrackConnectorMappingsUseCase`
- **Status**: Needs implementation

```
PATCH  /tracks/{id}/mappings/{mapping_id}
       body: { connector_track_id: str }
       → ConnectorTrackMapping
```
- **Use case**: Manual mapping correction (new)
- **Status**: Needs implementation

```
PATCH  /tracks/{id}/mappings/{mapping_id}/confirm
       → TrackDetailSchema
```
- **Use case**: `ConfirmMappingUseCase`. The user checked the match and it is right: its `origin` becomes `manual_override`, so no import changes it. It has a new `mapping_id` then, and keeps its confidence and `is_primary`. An open review of the same pair is accepted.
- **Status**: ✅ Implemented (v0.13.4)

```
DELETE /tracks/{id}/mappings/{mapping_id}
       → 204
```
- **Use case**: Remove mapping (new)
- **Status**: Needs implementation

```
POST   /tracks/rematch
       body: { track_ids: int[], connector: str }
       → { operation_id: str }
```
- **Use case**: `MatchAndIdentifyTracksUseCase`
- **Status**: Exists (needs API wrapper)

### Track Object Schemas

Defined in `src/interface/api/schemas/tracks.py`.

```json
// LibraryTrackSchema (list view — lightweight)
{
  "id": 42,
  "title": "string",
  "artists": [{ "name": "string", "artist_id": "uuid | null" }],
  "album": "string | null",
  "duration_ms": 180000,
  "isrc": "string | null",
  "connector_names": ["spotify", "lastfm"],
  "preference": "star | yah | hmm | skip | nah | null",
  "tags": ["string"]
}

// TrackDetailSchema (full detail view)
{
  "id": 42,
  "title": "string",
  "artists": [{ "name": "string", "artist_id": "uuid | null" }],
  "album": "string | null",
  "cover_url": "string | null",
  "duration_ms": 180000,
  "release_date": "YYYY-MM-DD | null",
  "isrc": "string | null",
  "connector_mappings": [
    { "connector_name": "spotify", "connector_track_id": "string", "external_url": "string | null" }
  ],
  "play_summary": {
    "total_plays": 42,
    "first_played": "ISO8601 | null",
    "last_played": "ISO8601 | null"
  },
  "playlists": [
    { "id": 1, "name": "string", "description": "string | null" }
  ]
}
```

### Plays (v0.10.4)

Play-event reads. One filter model serves the feed, its chart, and Track Detail (`track_id` narrows to one track — there is no per-track route). Both endpoints demand-pull play freshness (same trigger as track detail).

```
GET    /plays
       ?limit=<1..200, default 50>
       ?cursor=<opaque>               timestamp-keyset cursor — stable while polling inserts new plays
       ?since=<ISO8601>&until=<ISO8601>
       ?service=<name>
       ?track_id=<uuid>
       → { data: PlayEventSchema[], limit, next_cursor }
```
- **Use case**: `ListPlaysUseCase`
- **Status**: ✅ Implemented (v0.10.4)
- **Note**: newest-first; `PlayEventSchema` = `{ id, track_id, title, artists, played_at, ms_played, service, source_services }`. Cursor pagination only — no offset, no total.

```
GET    /plays/histogram
       ?since=&until=&service=&track_id=
       ?tz=<IANA name, default UTC>   bin boundaries in the user's timezone
       → { bins: [{ bucket_start: ISO8601, count: int }], bucket: "day" | "week" | "month" }
```
- **Use case**: `GetPlaysHistogramUseCase`
- **Status**: ✅ Implemented (v0.10.4)
- **Note**: bin size chosen server-side from the span (≤90d day, ≤2y week, else month — starting point, revisit). Every bin from the first with a play to today (or to `until`) is there, also with a count of 0.

---

## 2. Playlists

```
GET    /playlists
       ?q=<substring of the name, any case>
       ?sort=name_asc|name_desc|track_count_asc|track_count_desc|updated_at_desc|updated_at_asc
             (default: updated_at_desc)
       ?limit=&offset=
       → { data: PlaylistSummary[], total, limit, offset }
```
- **Use case**: `ListPlaylistsUseCase`
- **Status**: ✅ Implemented (v0.3.0; `q` and `sort` v0.12.1.5)
- **Note**: search and sort run before paging, and `total` counts the matches.

```
POST   /playlists
       body: { name: str, description?: str }
       → PlaylistDetail (status 201)
```
- **Use case**: `CreateCanonicalPlaylistUseCase`
- **Status**: ✅ Implemented (v0.3.0)

```
GET    /playlists/{id}
       → PlaylistDetail (with entries)
```
- **Use case**: `ReadCanonicalPlaylistUseCase`
- **Status**: ✅ Implemented (v0.3.0)

```
PATCH  /playlists/{id}
       body: { name?: str, description?: str }
       → PlaylistDetail
```
- **Use case**: `UpdateCanonicalPlaylistUseCase`
- **Status**: ✅ Implemented (v0.3.0)
- **Note**: `null` fields are ignored (preserve existing); empty string `""` clears the field

```
DELETE /playlists/{id}
       → 204
```
- **Use case**: `DeleteCanonicalPlaylistUseCase`
- **Status**: ✅ Implemented (v0.3.0)

```
GET    /playlists/{id}/tracks
       ?limit=&offset=
       → { data: PlaylistEntry[], total, limit, offset }
```
- **Use case**: `ReadCanonicalPlaylistUseCase`
- **Status**: ✅ Implemented (v0.3.0)

```
POST   /playlists/{id}/tracks
       body: { track_ids: int[], position?: int }
       → { data: PlaylistEntry[] }
```
- **Use case**: `UpdateCanonicalPlaylistUseCase`
- **Status**: Needs API route (use case exists)

```
DELETE /playlists/{id}/tracks/{entry_id}
       → 204
```
- **Use case**: `UpdateCanonicalPlaylistUseCase`
- **Status**: Needs API route (use case exists)

```
DELETE /playlists/{id}/tracks
       body: { entry_ids: int[] }
       → 204
```
- **Use case**: `UpdateCanonicalPlaylistUseCase` (batch variant)
- **Status**: Needs implementation

```
PATCH  /playlists/{id}/tracks/reorder
       body: { entry_ids: int[] }
       → 204
```
- **Use case**: `UpdateCanonicalPlaylistUseCase`
- **Status**: Needs API route (use case exists)

```
PATCH  /playlists/{id}/tracks/move
       body: { entry_id: int, new_position: int }
       → 204
```
- **Use case**: `UpdateCanonicalPlaylistUseCase`
- **Status**: Needs implementation

### Connector Links

```
GET    /playlists/{id}/links
       → { data: PlaylistMapping[] }
```
- **Use case**: `ListPlaylistLinksUseCase`
- **Status**: ✅ Implemented (v0.4.4)

```
POST   /playlists/{id}/links
       body: { connector: str, connector_playlist_id: str, sync_direction: "mixd" | "connector" | "manual" }
       → PlaylistMapping
```
- **Use case**: `CreatePlaylistLinkUseCase`
- **Status**: ✅ Implemented (v0.4.4)

```
PATCH  /playlists/{id}/links/{link_id}
       body: { sync_direction?: str }
       → PlaylistMapping
```
- **Use case**: `UpdateConnectorPlaylistUseCase`
- **Status**: Needs API route (use case exists)

```
DELETE /playlists/{id}/links/{link_id}
       → 204
```
- **Use case**: `DeletePlaylistLinkUseCase`
- **Status**: ✅ Implemented (v0.4.4)

```
POST   /playlists/{id}/links/{link_id}/sync
       body: { direction: "push" | "pull" }
       → { operation_id: str }
```
- **Use case**: `SyncPlaylistLinkUseCase`
- **Status**: ✅ Implemented (v0.4.4)

### Playlist Rules (v0.13.4)

A rule gives each song that is added to a service's playlist a rating or a tag, once. The code calls it a `PlaylistAssignment`.

```
GET    /playlist-assignments
       → { data: Assignment[] }     by service and playlist name

POST   /playlist-assignments
       body: { connector_playlist_ids: uuid[], action_type: "set_preference" | "add_tag",
               action_value: str, replaced_ratings?: "change" | "keep" }
       → 202 { assignments: Assignment[], sync: "started" | "running" | "not_started",
               operation: { operation_id, run_id } | null, changed_count: int }

POST   /playlist-assignments/preview
       body: { connector_playlist_ids: uuid[], action_value: str }     a rating
       → { replaces: { connector_playlist_id, playlist_name, action_value }[],
           song_count: int }

DELETE /playlist-assignments/{id}   → 204
POST   /playlist-assignments/{id}/restore   → 200 Assignment
```
- **All or none**: `404` where the user's account has not shown one of the playlists, `422` where they are on several services, `409` where the user has to sign in first.
- A rule that is there already stays as it is. A playlist has one rating rule, so a new rating takes the place of the old rule, and takes over the songs that it handled: none of them counts as new.
- **A replacement needs `replaced_ratings`** while songs still have the old rule's rating, else `422`. `change` gives the new rating, also a lower one, to the songs that still have the old rule's rating. A song that the user rated by hand is none of them, and neither is one that another rule has handled and gives the same rating. `song_count` of the preview counts these songs, and `changed_count` says how many changed. It is no rating by hand, so no like is taken back. Where `song_count` is 0, there is nothing to ask.
- The answer names the run of `<service>:playlist_rules`, which applies the rules. It reads each playlist, stores the songs that mixd lacks, and handles only those that are new to the rule. An entry is also new if the service says that it was added again since. A song that leaves the playlist keeps what it got. A playlist that gives no answer changes nothing, and the run says so. Each playlist is stored when it is read, and a scheduled run that gets too long leaves the rest for the next one.
- `unreadable_since`: since when the service gives no songs for the playlist, because it is deleted or empty. That is no run and no error.
- `sync` says what became of that run, and `operation` is null unless it is `started`. The rules are saved in each case. `running`: one runs already, and the next one applies them. `not_started`: none could start, such as when the server runs as many operations as it allows, so the user has to start one.
- Removing a rule keeps what it gave. **Restore** brings it back with the songs that it handled, also where the account no longer shows the playlist, and starts no sync. `404` for an unknown rule, `409` if the playlist has another rating since. A rule that is there already, or that was made again, is given as it is.

### Links to a Service (v0.13.4)

A playlist's link, its row in `GET /connectors/{service}/playlists`, and `playlist_changes` of a run have `open_url`, which opens the playlist for others too. Where the playlist has no link, `open_hint` says in the service's words where the user finds it. Both are null where mixd can't complete the link, because it doesn't know the country of the user's account.

### Playlist Object Schemas

Defined in `src/interface/api/schemas/playlists.py`.

```json
// PlaylistSummary (list view)
{
  "id": 1,
  "name": "string",
  "description": "string | null",
  "track_count": 42,
  "connector_links": ["spotify"],
  "updated_at": "2026-03-01T12:00:00"
}

// PlaylistDetail (extends PlaylistSummary)
{
  "id": 1,
  "name": "string",
  "description": "string | null",
  "track_count": 42,
  "connector_links": ["spotify"],
  "updated_at": "2026-03-01T12:00:00",
  "entries": [PlaylistEntry]
}

// PlaylistEntry
{
  "position": 0,
  "track": {
    "id": 42,
    "title": "string",
    "artists": [{ "name": "string", "artist_id": "uuid | null" }],
    "album": "string | null",
    "duration_ms": 180000
  },
  "added_at": "2026-03-01T12:00:00 | null"
}

// PlaylistLinkSchema (implemented v0.4.4)
{
  "id": 1,
  "connector_name": "spotify",
  "connector_playlist_id": "string",
  "connector_playlist_name": "string | null",
  "sync_direction": "push | pull",
  "sync_status": "never_synced | syncing | synced | error",
  "last_synced": "ISO8601 | null",
  "last_sync_error": "string | null",
  "last_sync_tracks_added": "int | null",
  "last_sync_tracks_removed": "int | null"
}
```

---

## 3. Workflows

### Workflow CRUD (v0.4.0)

```
GET    /workflows
       ?limit=&offset=
       -> { data: WorkflowSummary[], total, limit, offset }
```
- **Use case**: `ListWorkflowsUseCase`
- **Status**: ✅ Implemented (v0.4.0)
- **Notes**: Returns the caller's own workflows only. Every row is user-owned and editable — built-in templates are a separate file-backed gallery (see below), not rows in this list.

```
POST   /workflows
       body: { name: str, description?: str, definition: object }
       -> WorkflowDetail (201)
```
- **Use case**: `CreateWorkflowUseCase`
- **Status**: ✅ Implemented (v0.4.0)
- **Notes**: Validates definition via `validate_workflow_def()` before persisting. Returns `422` with structured `ValidationError[]` on invalid definition.

```
GET    /workflows/{id}
       -> WorkflowDetail
```
- **Use case**: `GetWorkflowUseCase`
- **Status**: ✅ Implemented (v0.4.0)

```
PATCH  /workflows/{id}
       body: { name?: str, description?: str, definition?: object }
       -> WorkflowDetail
```
- **Use case**: `UpdateWorkflowUseCase`
- **Status**: ✅ Implemented (v0.4.0)
- **Notes**: Validates definition if provided.

### Template gallery & cloning (v0.8.x)

Built-in templates are a file-backed gallery (`definitions/*.json`), not persisted `workflows` rows. Using one *instantiates* a fresh, fully-editable user-owned workflow with a newly-minted slug.

```
GET    /workflows/templates
       -> WorkflowTemplate[]   # { id, name, description, task_count, node_types }
```
- **Use case**: `list_workflow_defs()` (file loader, not a persisted query)
- **Status**: ✅ Implemented (v0.8.x)
- **Notes**: Public, unauthenticated — the gallery is static app-bundled content.

```
POST   /workflows/templates/{template_id}/use
       -> WorkflowDetail (201)
```
- **Use case**: `InstantiateWorkflowUseCase`
- **Status**: ✅ Implemented (v0.8.x)
- **Notes**: Clones the template definition into a new editable workflow owned by the caller. `404` if `template_id` is unknown.

```
POST   /workflows/{id}/duplicate
       -> WorkflowDetail (201)
```
- **Use case**: `DuplicateWorkflowUseCase`
- **Status**: ✅ Implemented (v0.8.x)
- **Notes**: Copies an existing workflow into an independent `"… (copy)"`. Each clone gets a fresh unique `definition.id` slug, so duplicates never collide on the slug the CLI/seeder key on.

```
POST   /workflows/validate
       body: { definition: object }
       -> { valid: bool, errors: ValidationError[] }
```
- **Use case**: Validate workflow definition (structural only, no execution)
- **Status**: ✅ Implemented (v0.4.0)
- **Notes**: Checks: valid JSON, known node types, valid DAG (no cycles), required config fields present, config value types correct.

```
GET    /workflows/nodes
       -> { data: NodeTypeInfo[] }
```
- **Use case**: Node registry introspection (for editor node palette and reference)
- **Status**: ✅ Implemented (v0.4.0)
- **Notes**: Returns all registered node types with category, description, and config schema. Sourced from `list_nodes()` in `node_registry.py`.

### Workflow Execution (v0.4.1)

```
POST   /workflows/{id}/run
       -> { operation_id: str, run_id: int }
```
- **Use case**: `RunWorkflowUseCase` (delegates to `run_workflow()` in `prefect.py`)
- **Status**: ✅ Implemented (v0.4.1)
- **Notes**: Pre-flight validation checks required connectors. Returns `503` with `{ required_connectors: ["spotify"] }` if unmet. Returns `409 Conflict` if workflow is already running. Emits `node_status` SSE events during execution.

```
GET    /workflows/{id}/runs
       ?limit=&offset=
       -> { data: WorkflowRunSummary[], total, limit, offset }
```
- **Use case**: `GetWorkflowRunsUseCase`
- **Status**: ✅ Implemented (v0.4.1)

```
GET    /workflows/{id}/runs/{run_id}
       -> WorkflowRunDetail
```
- **Use case**: `GetWorkflowRunsUseCase`
- **Status**: ✅ Implemented (v0.4.1)
- **Notes**: Includes `definition_snapshot` (the exact workflow definition at execution time) and per-node execution details.

### Workflow Version & Run Output (v0.4.2)

No new endpoints — existing endpoints gain new fields for version tracking and run output persistence.

**Schema additions to existing types**:

| Schema | New Field | Type | Description |
|--------|-----------|------|-------------|
| `WorkflowSummarySchema` | `definition_version` | `int` | Current definition version counter (auto-incremented on definition changes) |
| `WorkflowSummarySchema` | `successful_run_count` | `int` | Completed runs only — failed/cancelled/crashed excluded (v0.10.1). Computed per request via a batched `GROUP BY`, not a stored counter. Inherited by `WorkflowDetailSchema`: `GET`/`PATCH /workflows/{id}` and the version-revert endpoint all return a real count, because the web client writes those responses straight into its detail cache |
| `WorkflowRunSummarySchema` | `definition_version` | `int` | Version at execution time (enables "changed since this run" indicator) |
| `WorkflowRunDetailSchema` | `output_tracks` | `OutputTrackSchema[]` | Denormalized snapshot of final output tracks |
| `WorkflowRunNodeSchema` | `node_details` | `object \| null` | Per-node structured output (filter removal reasons, sort rankings, destination diff) |

**New types**:

```json
// OutputTrackSchema (run output)
{
  "track_id": 42,
  "title": "Midnight City",
  "artists": ["M83"],
  "metrics": {"play_count": 15, "lastfm_play_count": 23},
  "rank": 1
}

// TrackDecision (within node_details JSON)
{
  "track_id": 42,
  "title": "Midnight City",
  "artists": ["M83"],
  "decision": "kept | removed | added",
  "reason": "play_count=15 >= threshold=5",
  "metric_name": "play_count",
  "metric_value": 15.0,
  "threshold": 5.0
}
```

**`node_details` structure by node category**:

- **Filter nodes**: `{ removed: [TrackDecision], summary: "Removed 15 tracks with play_count < 5" }`
- **Sorter nodes**: `{ sort_key: str, direction: str, top_tracks: [{ track_id, title, sort_value, rank }] }`
- **Destination nodes**: `{ playlist_name: str, tracks_added: [{ track_id, title, artists }], tracks_removed: [{ track_id, title, artists, reason }] }`

### Workflow Preview (v0.4.3)

```
POST   /workflows/{id}/preview
       -> { operation_id: str } (status 202)
```
- **Use case**: `PreviewWorkflowUseCase` (dry-run: destination nodes become no-ops)
- **Status**: ✅ Implemented (v0.4.3)
- **Notes**: Enricher nodes still call external APIs for realistic output. Only destination writes are skipped. Streams SSE `node_status` + `preview_complete` events via the operation's SSE stream.

```
POST   /workflows/preview
       body: { definition: object }
       -> { operation_id: str } (status 202)
```
- **Use case**: `PreviewWorkflowUseCase` (for unsaved workflows)
- **Status**: ✅ Implemented (v0.4.3)

### Workflow SSE Events (v0.4.1)

In addition to the standard `progress` events from `GET /operations/{id}/progress`, workflow execution emits `node_status` events:

```
event: node_status
data: {
  "node_id": "filter_step",
  "node_type": "filter.by_metric",
  "status": "RUNNING",
  "input_track_count": 120
}

event: node_status
data: {
  "node_id": "filter_step",
  "node_type": "filter.by_metric",
  "status": "COMPLETED",
  "output_track_count": 42,
  "duration_ms": 1200
}
```

`node_status` fields:
- `node_id` (str): Task ID from definition (e.g., "filter_step")
- `node_type` (str): Node type key (e.g., "filter.by_metric")
- `status` (str): PENDING | RUNNING | COMPLETED | FAILED | SKIPPED
- `input_track_count` (int | null): Track count entering this node
- `output_track_count` (int | null): Track count after this node
- `duration_ms` (int | null): Execution time in milliseconds
- `error_message` (str | null): Error details for FAILED status

### Workflow Object Schemas

```json
// WorkflowSummary (list view)
{
  "id": 1,
  "name": "Current Obsessions",
  "description": "Heavy rotation tracks from the last 30 days",
  "definition_version": 3,
  "task_count": 6,
  "node_types": ["source", "enricher", "filter", "sorter", "selector", "destination"],
  "last_run": {
    "id": 3,
    "status": "COMPLETED",
    "completed_at": "2026-03-01T10:00:45Z",
    "output_track_count": 42
  },
  "created_at": "2026-02-15T09:00:00Z",
  "updated_at": "2026-03-01T10:00:00Z"
}

// WorkflowDetail (extends WorkflowSummary)
{
  ...WorkflowSummary,
  "definition": {
    "id": "current_obsessions",
    "name": "Current Obsessions",
    "version": "1.0",
    "tasks": [
      { "id": "src", "type": "source.playlist", "config": {"playlist_id": "spotify:liked"}, "upstream": [] },
      { "id": "enrich", "type": "enricher.play_history", "config": {"days_back": 30}, "upstream": ["src"] }
    ]
  }
}

// WorkflowRunSummary (list view)
{
  "id": 3,
  "status": "COMPLETED",
  "definition_version": 2,
  "started_at": "2026-03-01T10:00:00Z",
  "completed_at": "2026-03-01T10:00:45Z",
  "duration_ms": 45000,
  "output_track_count": 42,
  "error_message": null
}

// WorkflowRunDetail (extends WorkflowRunSummary)
{
  ...WorkflowRunSummary,
  "definition_snapshot": { /* full WorkflowDef JSON as it was at execution time */ },
  "output_playlist_id": 5,
  "output_tracks": [
    { "track_id": 42, "title": "Midnight City", "artists": ["M83"], "metrics": {"play_count": 15}, "rank": 1 },
    { "track_id": 87, "title": "Sprawl II", "artists": ["Arcade Fire"], "metrics": {"play_count": 12}, "rank": 2 }
  ],
  "nodes": [
    {
      "node_id": "src",
      "node_type": "source.playlist",
      "status": "COMPLETED",
      "started_at": "2026-03-01T10:00:00Z",
      "completed_at": "2026-03-01T10:00:03Z",
      "duration_ms": 3400,
      "input_track_count": null,
      "output_track_count": 120,
      "error_message": null,
      "execution_order": 1,
      "node_details": null
    },
    {
      "node_id": "filter_step",
      "node_type": "filter.by_metric",
      "status": "COMPLETED",
      "started_at": "2026-03-01T10:00:03Z",
      "completed_at": "2026-03-01T10:00:05Z",
      "duration_ms": 1200,
      "input_track_count": 120,
      "output_track_count": 42,
      "error_message": null,
      "execution_order": 3,
      "node_details": {
        "removed": [
          { "track_id": 99, "title": "Faded", "artists": ["Alan Walker"], "decision": "removed", "reason": "play_count=2 < threshold=5", "metric_value": 2.0 }
        ],
        "summary": "Removed 78 tracks with play_count < 5"
      }
    }
  ]
}

// NodeTypeInfo (for editor node palette)
{
  "type": "filter.by_metric",
  "category": "filter",
  "description": "Filter tracks by metric value range",
  "required_config": ["metric_name"],
  "optional_config": ["min_value", "max_value", "include_missing"]
}

// ValidationError
{
  "task_id": "filter_step",
  "field": "config.metric_name",
  "message": "Required config key 'metric_name' is missing"
}

// NodePreviewSummary (preview/dry-run results)
{
  "node_id": "filter_step",
  "node_type": "filter.by_metric",
  "output_track_count": 42,
  "sample_tracks": [
    { "title": "Song A", "artists": ["Artist 1"], "album": "Album X" },
    { "title": "Song B", "artists": ["Artist 2"], "album": "Album Y" }
  ]
}
```

---

## 4. Syncs and Imports

```
GET    /sync/targets
       → { data: SyncTarget[] }

SyncTarget { id, label, service, kind, modes, note?, self_managed, connection }
kind: "plays" | "likes" | "likes_export" | "playlist_rules"

POST   /sync/targets/{target}/run
       body: { mode?: "incremental" | "full", since?: str, until?: str, limit?: int, force?: bool }
       → { operation_id: str, run_id: str }
```
- **Targets**: `<service>:<kind>`, one for each capability to sync that a connector declares (`history_import_api`, `likes_import`, `likes_export`, `playlist_import`). Nothing lists them by hand.
- **Use cases**: `ImportTracksUseCase`, `ImportLikesUseCase`, `ExportLikesUseCase`, `ApplyPlaylistAssignmentsUseCase`
- **An export of likes** first takes back the likes of songs that the user rated lower by hand, then sends what is missing. `limit` counts only what it sends, and `0` sends nothing. The run reports `exported` and `taken_back`.
- **Errors**: `404` for an unknown target, `400` for an option that the target doesn't take, `409` where the user's sign-in can't do it, and `409 SYNC_RUNNING` where mixd syncs the target already, by itself or by hand. Nothing starts.
- **Background**: returns at once; progress comes over SSE. The run is listed as `sync:<target>`, like a scheduled one.
- **Status**: ✅ Implemented (v0.13.0)

```
POST   /imports/spotify/history
       body: multipart/form-data, files: UploadFile[] (whole GDPR export in one request)
       → ImportQueueResponse { queue_id, operation_id, started_at, entries }

GET    /imports/spotify/history/queue
       → ImportQueueResponse   (404 when no queue exists)

DELETE /imports/spotify/history/queue
       → ImportQueueResponse   (cancels not-yet-started entries only)

ImportQueueEntry { filename, position, status, operation_id?, run_id?,
                   size_bytes, started_at?, settled_at?, counts? }
status: "queued" | "running" | "complete" | "partial" | "error" | "cancelled"
```
- **Use case**: server-side queue sequencer (`interface/api/services/import_queue.py`) → `ImportTracksUseCase` (file variant via `run_import()`) once per entry
- **Status**: ✅ Implemented (v0.10.2.6) — clean break from the v0.3.1 single-file form; a single file is a one-entry queue
- **Queue semantics**: entries drain strictly in upload order, one at a time; a failed entry never stops the rest. `operation_id`/`run_id` are `null` until an entry starts (a queued file has no `operation_runs` row yet), and the running entry's `operation_id` is what the SSE progress stream attaches to. Each entry is its own run in Activity. A reloaded tab re-attaches via the `GET`.
- **Caps**: 100 MB per file, 500 MB and 25 files per queue — enforced on real bytes while streaming, so an oversize request rejects (`413`/`422`) before any entry starts. A second `POST` while a queue is draining returns `409`.

- **Streaming (v0.10.2.13)**: `operation_id` is the **drain's** SSE handle — one id for the whole export, valid until the drain settles (plus the read window), after which the stream 404s and this endpoint is the restore source. Files stream as sub-operations of it: `sub_operation_started` → `sub_progress` → `sub_operation_completed` (carrying that file's `counts`), and the drain's own `progress` counts settled **files**. Every sub-event carries `item_operation_id` naming the file it belongs to, so a phase nested inside a file still attributes to that file's row.

```
GET    /imports/checkpoints
       → CheckpointStatus[] (flat array, no envelope)
```
- **Use case**: `GetSyncCheckpointStatusUseCase`, one row per sync target
- **Status**: ✅ Implemented (v0.3.1)

### Import Object Schemas

Defined in `src/interface/api/schemas/imports.py`.

```json
// OperationStartedResponse
{
  "operation_id": "uuid-string"
}

// CheckpointStatus
{
  "target": "spotify:likes",
  "last_sync_timestamp": "ISO8601 | null",
  "has_previous_sync": true,
  // For an export of likes, what it would do now. Null for every other target.
  "unsent_count": 142,
  "to_take_back_count": 3
}
```

### Concurrency Limit

A maximum of 3 concurrent import operations are allowed (configurable via `SSEConstants.MAX_CONCURRENT_OPERATIONS`). The limit is checked against *logically active* operations — operations that have finished their use-case work but are still in the 30-second SSE grace period do not count against the limit. Exceeding the limit returns `429` with `Retry-After: 30`.

---

## 4b. Artists (v0.12.1)

Canonical artists are per-user entities; the credited name on a track carries
`artist_id` once a credit resolves to one. Names are non-unique by design, so
every artist route addresses an id, never a name.

Artists that are the same act can be shown as one, under the artist with the most
library songs. The lists and pages below count such a group as one. Each artist
keeps its own credits, service ids and favorite, so a join can be taken back.

```
GET    /artists
       ?search=<substring>            match on artist name
       ?favorites_only=<true|false>   only favorited artists
       ?same_name=<true|false>        only artists that can be the same act as another one with their name, while nobody said if they are
       ?sort=<field_dir>              play_count_desc, play_count_asc, name_asc, name_desc, track_count_desc, track_count_asc, favorited_at_desc (default: play_count_desc)
       ?limit=&offset=&cursor=
       → { data: ArtistSummarySchema[], total, limit, offset, next_cursor, details_pending }
```
- **Use case**: `ListArtistsUseCase` (merged search+list, keyset cursor like `/tracks`)
- **Status**: ✅ Implemented (v0.12.1)
- **Note**: `ArtistSummarySchema` = `{ id, name, mbid, kind, track_count, play_count, is_favorited, connectors[], same_name }`. `same_name` is `{ disambiguation, example_title }` when another artist in the list has the name, else null. Lists the artists with a library track, and the favorites. `track_count` counts the library tracks that credit the artist, and `play_count` sums their plays. The per-row values are batched over the page. A cursor page skips the count, so `total` is null on it. `details_pending` works as on `GET /albums`: the read starts one lookup on MusicBrainz for the artists on the page that nobody asked about yet, by their Spotify link and then by name, for their kind and other names.

```
GET    /artists/{id}
       → ArtistDetailSchema
```
- **Use case**: `GetArtistDetailUseCase` — 404 when the artist is absent or another tenant's. The id of an artist that is shown as part of another one gives that one, so `id` can differ from the address
- **Status**: ✅ Implemented (v0.12.1)
- **Note**: `ArtistDetailSchema` adds `connector_mappings[]` (`{ connector_name, connector_artist_identifier, name, is_primary, match_method, confidence, external_url }`) and `related[]` (`{ name, relation, connector_name, identifier }`). `external_url` is the service's own artist page, or null for a connector with none. `relation` is `alias` or `member`, read out of the connector payload — this cycle has no relations table. `details_pending` is as on the list. `includes[]` are the artists that are shown as part of this one, each with its own songs, and `others[]` are the other artists in the library with its name, and the ones that the user called different, whatever their name. Both are `{ id, name, disambiguation, track_count, play_count, example_title, decided_by }`. `decided_by` is `user`, `musicbrainz`, or null in `others[]` while nobody said that they are two acts.

```
PUT    /artists/{id}/answers/{other_id}
       { same: bool }
       → { replaced: [{ artist_id, other_id, said: { same, answered_at } | null }] }
PUT    /artists/answers
       { replaced: [...] }
       → 204 No Content
```
- **Use case**: `AnswerSameArtistUseCase`, `UndoSameArtistAnswerUseCase`
- **Note**: `same: true` shows the two as one. `same: false` remembers that they are two acts, and takes `other_id` out when it is shown as part of `id`. An answer is about the whole groups that the two are in: everybody else stays with the one that they are with. So it can replace several older answers, and the response has them. To undo it, send the response back unchanged to `PUT /artists/answers`. 404 when either artist is unknown, 400 when both ids are one artist.

```
POST   /artists/{id}/favorite
       → { artist_id, is_favorited: true, changed: bool }
DELETE /artists/{id}/favorite
       → 204 No Content
```
- **Use case**: `FavoriteArtistUseCase` (both directions)
- **Status**: ✅ Implemented (v0.12.1)
- **Note**: Idempotent. A repeat POST answers 200 with `changed: false`; a DELETE on an unfavorited artist answers 204. Both 404 on an unknown artist. Favorites are Mixd-only curation and never sync to a service.

```
POST   /artists/mint
       { limit?: int, dry_run?: bool = false }
       → { operation_id, run_id, ... }   (long operation → SSE)
```
- **Use case**: `MintArtistsUseCase` via `run_mint_artists`, `operation_type="artist_minting"`
- **Status**: ✅ Implemented (v0.12.1.1)
- **Note**: Mints canonical artists from the service artist ids already stored on the library's connector credits — what a library imported before v0.12.1 needs to have artists at all. No network. Resumable: a minted credit leaves the candidate query, so a repeat run continues where the last stopped. The terminal frame's `touched` carries `artists` + `tracks` + `operation-runs`.

---

## 4c. Albums (v0.12.2)

Canonical albums are per-user entities, and `album_id` on a track names the one
it is on. An album is the work, not an edition: each service's edition is a
connector mapping with its own title.

```
GET    /albums
       ?search=<substring>            match on title or credited artist name
       ?artist_id=<uuid>              albums credited to one canonical artist
       ?sort=<field_dir>              play_count_desc, play_count_asc, title_asc, title_desc, release_date_desc, track_count_desc, track_count_asc (default: play_count_desc)
       ?limit=&offset=&cursor=
       → { data: AlbumSummarySchema[], total, limit, offset, next_cursor, details_pending }
```
- **Use case**: `ListAlbumsUseCase` (merged search+list, keyset cursor like `/tracks`)
- **Status**: ✅ Implemented (v0.12.2)
- **Note**: `AlbumSummarySchema` = `{ id, title, artists[], is_various, album_type, secondary_types[], release_date, release_group_mbid, cover_url, track_count, play_count, connectors[] }`. Lists the albums with a library track. `track_count` counts those, and `play_count` sums their plays. `cover_url` is the smallest image at least 128 px wide, or the largest when none is. A cursor page skips the count, so `total` is null on it.
- **Details on demand**: a read never waits for a service. When an album on the page was never looked up, or MusicBrainz did not know it 90 days ago, the read starts one lookup for all such albums (`interface/api/services/detail_fetch.py`): covers and track order from Spotify, then type and date from MusicBrainz. `details_pending` is true while any album on the page is being looked up, so read again. It writes no `operation_runs` row.

```
GET    /albums/{id}
       → AlbumDetailSchema
```
- **Use case**: `GetAlbumDetailUseCase` — 404 when the album is absent or another tenant's
- **Status**: ✅ Implemented (v0.12.2)
- **Note**: The tracks are the library's. An album with none of them gives its tracks outside the library, each with `outside_library: true`, and a `track_count` of 0. `AlbumDetailSchema` adds `tracks[]` (`{ disc_number, track_number, track: LibraryTrackSchema }`, in disc and track order, tracks with no position last) and `connector_mappings[]` (`{ connector_name, connector_album_identifier, title, is_primary, match_method, confidence, external_url }`). `title` on a mapping is the edition's own. `cover_url` is the largest image. `details_pending` is as on the list. The id of an album that was joined to another answers with that one, so `id` can differ from the path.

---

## 5. Stats (Dashboard)

```
GET    /stats/dashboard
       → {
           total_tracks: int,
           total_plays: int,
           total_playlists: int,
           tracks_by_connector: { "spotify": int, "lastfm": int, ... },
           total_favorite_artists: int
         }
```
- **Use case**: `GetDashboardStatsUseCase` (v0.3.3). `total_tracks` and `tracks_by_connector` count the library's tracks; `total_plays` counts every play.
- **Status**: ✅ Implemented (v0.3.3)

```
GET    /stats/plays
```
- **Status**: Superseded — play-event reads shipped as `GET /plays` (v0.10.4, see § Plays under Tracks); this route will not be built.

```
GET    /stats/top-tracks
       ?period_days=30
       ?limit=50
       → { data: [{ track: TrackSummary, play_count: int, last_played: ISO8601 }] }
```
- **Use case**: Top tracks aggregation
- **Status**: Needs implementation

---

## 6. Operations (Progress & SSE)

```
GET    /operations/{operation_id}/progress
       Accept: text/event-stream
       → SSE stream of ProgressEvent
```
- **Use case**: `OperationBoundEmitter` + `OperationRegistry` (implements `ProgressEmitter` protocol)
- **Status**: ✅ Implemented (v0.3.1)
- **Viewers**: Each connection gets the whole stream, whoever else is connected. One that connects late first gets the frames that describe the present: the start, the running sub-operation and the finished items
- **SSE reconnection**: `Last-Event-ID` resumes after that frame; no frame comes twice
- **Grace period**: The stream stays readable for 30 seconds after the operation ends, so a client that connects then still gets the terminal frame

```
GET    /operations
       → { data: OperationSummary[] } (active operations only)
```
- **Use case**: List currently active operations
- **Status**: ✅ Implemented (v0.3.1)

```
GET    /operations/{operation_id}
       → ProgressEvent (snapshot for polling fallback)
```
- **Use case**: Current operation state
- **Status**: Needs implementation

```
POST   /operations/{operation_id}/cancel
       → 204
```
- **Use case**: Cancel running operation
- **Status**: Needs implementation

```
GET    /operation-runs?type=&status=&operation_id=&limit=20&cursor=
       → { data: OperationRunSummary[], limit, next_cursor }

GET    /operation-runs/{run_id}
       → OperationRunDetail   (counts and per-item issues)
```
- **Use case**: `ListOperationRunsUseCase`, `GetOperationRunUseCase`
- **Status**: ✅ Implemented
- **Note**: Every long-running process, newest first: the `operation_runs` rows and the workflow runs, in one keyset page. A workflow run has `operation_type: "workflow_run"` and `workflow: { workflow_id, name, run_number }`; its detail is at `/workflows/{workflow_id}/runs/{id}`. `type` is one of `plays`, `likes`, `playlists`, `enrichment`, `workflows` (`operation_groups.py`); without it the list holds every type.

### SSE Event Format

```
event: started
data: {"total": 5000, "description": "Importing listening history..."}

event: progress
data: {"current": 150, "total": 5000, "message": "Importing plays...", "completion_percentage": 3.0, "items_per_second": 12.5, "eta_seconds": 388}

event: complete
data: {"final_status": "completed"}

event: error
data: {"message": "Import failed: rate limited"}
```

- `event` types: `started`, `progress`, `complete`, `error`
- `started` provides total count and description for initial display
- `progress` events include optional computed metrics (percentage, throughput, ETA)
- Both `complete` and `error` events trigger query invalidation on the frontend

---

## 7. Connectors (Auth & Search)

```
GET    /connectors
       → ConnectorStatus[]
```
- **Use case**: Reads filesystem/environment state directly (no use case — connector-specific logic)
- **Status**: ✅ Implemented (v0.3.0)
- **Note**: Returns a **flat array**, not the standard `{ data: [...] }` envelope. This endpoint reads credential files and environment variables rather than querying the database, so it doesn't go through a use case. Spotify includes silent token refresh — if the cached token is expired but a refresh_token exists, the endpoint refreshes it before responding.

```
GET    /connectors/spotify/auth-url
       → { url: str }
```
- **Use case**: Generate Spotify OAuth URL
- **Status**: Needs implementation

```
GET    /auth/spotify/callback
       ?code=&state=
       → 302 redirect to /settings
```
- **Use case**: Exchange OAuth code for tokens
- **Status**: Needs implementation

```
GET    /connectors/lastfm/auth-url
       → { url: str }
```
- **Use case**: Generate Last.fm auth URL
- **Status**: Needs implementation

```
GET    /auth/lastfm/callback
       ?token=
       → 302 redirect to /settings
```
- **Use case**: Store Last.fm session key
- **Status**: Needs implementation

```
DELETE /connectors/{connector}/auth
       → 204
```
- **Use case**: Disconnect connector
- **Status**: Needs implementation

```
GET    /connectors/{connector}/search
       ?q=<title artist>
       ?limit=10
       → { data: [{ connector_track_id: str, title: str, artists: [], album: str, duration_ms: int, preview_url: str | null }] }
```
- **Use case**: Connector track search (for mapping correction)
- **Status**: Needs implementation

```
GET    /connectors/{connector}/playlists
       ?q=<search>
       ?limit=50&offset=0
       → { data: [{ connector_playlist_id: str, name: str, track_count: int, owner: str }], total, limit, offset }
```
- **Use case**: Browse/search user's playlists on a connector (for linking)
- **Status**: Needs implementation

---

### Connector Status Schema

Defined in `src/interface/api/schemas/connectors.py`.

```json
// ConnectorStatus
{
  "name": "spotify",
  "status": "connected",
  "account_name": "display_name | null",
  "sign_in_ends_at": "2027-06-23T08:00:00Z"
}
```

Fields:
- `name`: connector identifier (`"spotify"`, `"lastfm"`, `"musicbrainz"`, `"apple"`)
- `status`: `connected`, `disconnected`, `needs_reauth` (the sign-in is dead), `public_api` or `coming_soon`
- `account_name`: display name if available (Spotify: fetched via `/me`, Last.fm: from settings, others: null)
- `sign_in_ends_at`: when the user has to sign in again, where the service says so, else null

---

## 8. Now Playing

What the user's streaming service plays, on any of their devices. Schemas: `src/interface/api/schemas/now_playing.py`.

```
GET    /now-playing
       → NowPlayingSchema
```
- **Use case**: `GetNowPlayingUseCase`
- **Status**: ✅ Implemented (v0.13.3)
- **Note**: Every state is a 200, also `not_connected`, `reconnect` and `scope_missing`. Ask every 10 seconds at most and only while someone looks. After `retry_after_seconds` it is worth asking again, not before. A read runs no SQL while the server holds the user's sign-in.

```
POST   /now-playing/{action}
       action: pause | resume | next | previous | seek
       body: { position_ms: int }     for seek, which needs it
       → SteerResultSchema
```
- **Use case**: `SteerPlaybackUseCase`
- **Status**: ✅ Implemented (v0.13.3)
- **Note**: Every outcome is a 200. The action is sent to the service once, within 10 seconds or not at all. `no_answer` can mean that it worked, so read again instead of sending it again. `unavailable` means that it did nothing.

```
GET    /now-playing/track
       ?service=&song_id=
       → { track: PlayingTrackSchema | null }
```
- **Use case**: `FindPlayingTrackUseCase`
- **Status**: ✅ Implemented (v0.13.3)
- **Note**: The track that a mark would go to. Stores nothing. Null says that the library doesn't have the song; a service that gives no answer is a 503.

```
POST   /now-playing/track
       body: { service: str, song_id: str, tag: str }  or  { …, preference: str }
       → { track: PlayingTrackSchema, before: { preference: str | null, tags: [str] } }
```
- **Use case**: `MarkPlayingSongUseCase`
- **Status**: ✅ Implemented (v0.13.3)
- **Note**: The first mark on a song brings it into the library, in one transaction with the mark. `before` is what the user had on the song until then, also when the client didn't know of it; an Undo restores that. 503: the service gave no answer about a new song. 404: it doesn't know the song. Nothing is stored then.

---

## Use Case Mapping Summary

### Implemented API Routes

| Use Case | API Endpoints | Route File | Since |
|----------|--------------|------------|-------|
| `ListPlaylistsUseCase` | `GET /playlists` | `routes/playlists.py` | v0.3.0 |
| `CreateCanonicalPlaylistUseCase` | `POST /playlists` | `routes/playlists.py` | v0.3.0 |
| `ReadCanonicalPlaylistUseCase` | `GET /playlists/{id}`, `GET /playlists/{id}/tracks` | `routes/playlists.py` | v0.3.0 |
| `UpdateCanonicalPlaylistUseCase` | `PATCH /playlists/{id}` | `routes/playlists.py` | v0.3.0 |
| `DeleteCanonicalPlaylistUseCase` | `DELETE /playlists/{id}` | `routes/playlists.py` | v0.3.0 |
| *(no use case)* | `GET /connectors` | `routes/connectors.py` | v0.3.0 |
| *(no use case)* | `GET /health` | `routes/health.py` | v0.3.0 |
| *(no use case)* | `POST /account/address/check`, `POST /account/address` | `routes/account.py` | v0.13.1.1 |
| `ImportTracksUseCase` (files) | `POST /imports/spotify/history` | `routes/imports.py` | v0.3.1 |
| `ImportTracksUseCase`, `ImportLikesUseCase`, `ExportLikesUseCase` | `POST /sync/targets/{target}/run` | `routes/sync.py` | v0.13.0 |
| `ApplyPlaylistAssignmentsUseCase` | `POST /sync/targets/{service}:playlist_rules/run` | `routes/sync.py` | v0.13.4 |
| `ListPlaylistAssignmentsUseCase`, `PreviewPlaylistAssignmentsUseCase`, `CreatePlaylistAssignmentsUseCase`, `DeletePlaylistAssignmentUseCase`, `RestorePlaylistAssignmentUseCase` | `/playlist-assignments` | `routes/playlist_assignments.py` | v0.13.4 |
| Checkpoint query | `GET /imports/checkpoints` | `routes/imports.py` | v0.3.1 |
| SSE progress streaming | `GET /operations/{id}/progress` | `routes/operations.py` | v0.3.1 |
| `ListTracksUseCase` | `GET /tracks` | `routes/tracks.py` | v0.3.2 |
| `GetTrackDetailsUseCase` | `GET /tracks/{id}` | `routes/tracks.py` | v0.3.2 |
| `RunWorkflowUseCase` | `POST /workflows/{id}/run` | `routes/workflows.py` | v0.4.1 |
| `GetWorkflowRunsUseCase` | `GET /workflows/{id}/runs`, `GET /workflows/{id}/runs/{run_id}` | `routes/workflows.py` | v0.4.1 |
| `PreviewWorkflowUseCase` | `POST /workflows/{id}/preview`, `POST /workflows/preview` | `routes/workflows.py` | v0.4.3 |
| `GetDashboardStatsUseCase` | `GET /stats/dashboard` | `routes/stats.py` | v0.3.3 |
| `ListPlaylistLinksUseCase` | `GET /playlists/{id}/links` | `routes/playlists.py` | v0.4.4 |
| `CreatePlaylistLinkUseCase` | `POST /playlists/{id}/links` | `routes/playlists.py` | v0.4.4 |
| `DeletePlaylistLinkUseCase` | `DELETE /playlists/{id}/links/{link_id}` | `routes/playlists.py` | v0.4.4 |
| `SyncPlaylistLinkUseCase` | `POST /playlists/{id}/links/{link_id}/sync` | `routes/playlists.py` | v0.4.4 |
| `GetNowPlayingUseCase`, `SteerPlaybackUseCase` | `GET /now-playing`, `POST /now-playing/{action}` | `routes/now_playing.py` | v0.13.3 |
| `FindPlayingTrackUseCase`, `MarkPlayingSongUseCase` | `GET /now-playing/track`, `POST /now-playing/track` | `routes/now_playing.py` | v0.13.3 |

### Use Cases With Existing Logic (Need API Routes)

| Use Case | API Endpoints | Milestone |
|----------|--------------|-----------|
| `UpdateCanonicalPlaylistUseCase` | `POST /playlists/{id}/tracks`, `DELETE .../tracks`, `PATCH .../reorder` | v0.3.2+ |
| `MatchAndIdentifyTracksUseCase` | `POST /tracks/rematch` | v0.3.2 |
| `EnrichTracksUseCase` | Internal (used by workflows) | — |

### Use Cases Needing Implementation

| Use Case | Milestone | API Endpoints |
|----------|-----------|--------------|
| Operation cancellation | v0.3.2+ | `POST /operations/{id}/cancel` |
| `GetTrackConnectorMappingsUseCase` | v0.3.2+ | `GET /tracks/{id}/mappings` |
| Connector playlist browse | v0.4.5+ | `GET /connectors/{connector}/playlists` |
| Connector OAuth flows | v0.5.0 | `/auth/*`, `/connectors/*/auth-url` |
| `GetUnmappedTracksUseCase` | v0.7.0 | `GET /tracks?unmapped_for=...` |
