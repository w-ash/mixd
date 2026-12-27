---
paths:
  - "src/application/**"
---
# Application Layer Rules

## Boundaries
- Access infrastructure through `UnitOfWorkProtocol` and repository protocols only.
- All database operations go through UnitOfWork: `async with uow:` per transaction.
- The use case owns transaction boundaries: explicit `await uow.commit()`.
- All use cases run through `application/runner.py` → `execute_use_case()`. Work that spans every user runs through `application/system_runner.py` → `execute_system_use_case()`, which connects as the table owner. An import-linter contract allows three callers: the run reaper, the deploy busy gate, and the admin reset.
- **Approved infrastructure bridges**: `runner.py` is the DI wiring entry point that intentionally imports infrastructure for session/UoW creation (`workflows/context.py` no longer imports infrastructure — it delegates to `runner.py` and the bridges below). `system_runner.py` is its owner-role twin. Beyond them there are exactly two, both function-scoped inside `use_cases/_shared/`: `metric_config.py::default_metric_config()` (the `metric_config` protocol's concrete provider) and `connector_catalog.py::default_connector_catalog()` (the connector registry's, which also enters `user_context` so that a connector loads its user's tokens). Every consumer goes through those functions — as a call-site construction (`sync_playlist_link.py`, `preview_playlist_sync.py`) or as an attrs `factory=` default (`create_canonical_playlist.py`, `update_canonical_playlist.py`) — so no use case names a concrete provider itself and `interface/` never has to either. No function-scoped `MetricConfigProviderImpl` imports remain outside that one home. Never at module top: the edge stays narrow.
- **This list is exhaustive and enforced.** Every entry above has a matching `ignored_imports` line under `[tool.importlinter]` in `pyproject.toml`, and CI fails on any application → infrastructure edge not listed there. Anything else reaches infrastructure through a domain protocol plus a `UnitOfWorkProtocol` accessor — `get_play_import_provider()` and `get_connection_provider()` are the pattern to copy, both of which replaced exactly this kind of self-declared bridge. A docstring asserting a sanction is not one.

## Connector resolution
Use the typed resolvers in `_shared/connector_resolver.py` — `resolve_playlist_reader()`, `resolve_playlist_writer()`, `resolve_playlist_editor()`, `resolve_likes_reader()`, `resolve_likes_writer()` — which all take `(service, uow)` and return a capability protocol from `connector_protocols.py`. Each is a one-line wrapper over `resolve_capability()`, which binds the UoW provider to `connector_protocols.resolve_connector_capability()` — the single gate shared with `NodeContext.get_connector()` in workflows — which takes the port only, gets its capability from `CAPABILITY_BACKING`, and gates on `ConnectorDescriptor.capabilities` before narrowing: a service that does not declare the capability raises `ValueError` (caller error), one that declares it but does not implement the protocol raises `TypeError` (adapter bug). There is no untyped raw resolver — a new capability gets an entry in `CAPABILITY_BACKING` and a wrapper naming its protocol.
Workflow nodes take the same gate through `NodeContext.get_connector(name, port)`, which checks `ConnectorRegistry.describe(name).capabilities` before narrowing — there is no untyped `get_connector` on the node side either.

- **The application and the domain name no service.** Ask for a capability with `descriptors_with(...)`, or let the connector declare the fact in `ConnectorConfig`. `scripts/check_service_names.py` counts what is left, and a count never rises.
- **A sync is a capability that a connector declares.** `_shared/sync_targets.py` derives the targets; nothing lists them.
- **Likes are only added.** A like that is stored keeps its date, and a service that gives no answer is not a no. A like that the user takes back at a service goes when a workflow checks it, except at a service that declares `likes_export`: there it stays on record, so that no export sends it again.
- **A write to a service's playlist goes through `services/connector_push.py`**, inside `tell_what_is_there` (`services/playlist_write.py`), because an add can't always be taken back: whatever ends the write, the user reads what is at the service. Nothing between `hold_and_read` and the last write may commit, or the playlist's lock is gone.

Two resolvers keep a fixed service name (`resolve_discogs_collection_connector`, `resolve_tidal_favorites_connector`): their raw read seams have no registry capability, so there is nothing for another connector to declare.

## Command/Result shape
- Every `execute()` takes `(command, uow) -> Result`. Even parameterless queries use an empty Command for API uniformity — the signature stays stable when params are added later.
- Command/Result objects: `@define(frozen=True)`.
- Each use case owns its own Command/Result types, transaction boundaries, and error handling. Pattern repetition across use cases is intentional — keep them co-located even when similar.
- Envelope helpers in `use_cases/_shared/` (`persist_entry_change`, `mutate_owned_link`, `apply_with_event_log`, `require_owned_mapping`, `timed_query`) are the sanctioned way to share the transaction/guard skeleton — the Command/Result surface stays per use case; only the envelope plumbing is shared.
- **Streaming-agentic-loop exemption**: `ChatUseCase` breaks the `(command, uow) -> Result` shape by design — it takes `(command) -> AsyncGenerator[ChatEvent]`, is invoked directly by its route (not via `execute_use_case()`), and holds no UoW. All persistence inside the loop goes through per-tool-call `execute_use_case()` instead. Threading a single UoW across an LLM round-trip (seconds to minutes of model latency, holding a DB transaction open the whole time) is strictly worse, so the loop owns no transaction and each tool call is its own short transaction.

## Workflows
- Pipelines are declarative: Source → Enricher → Filter → Sorter → Selector → Destination (see `docs/guides/workflows.md`).
- Each node task creates its own session from the PostgreSQL pool; level-based `asyncio.TaskGroup` for parallel DAG execution (see `compute_parallel_levels` in `validation.py`).
- All workflow operations work on database tracks (`track.id is not None`), never on raw connector data. A source node that fetches from a service saves the tracks before returning (`upsert_canonical_playlist` in `nodes/source.py`).

## Preview use cases
Two distinct shapes — don't apply one's rule to the other:
- **Diff previews** (e.g., `PreviewPlaylistSyncUseCase`): fetch external state, compute diffs, skip `uow.commit()`.
- **Workflow preview** (`PreviewWorkflowUseCase`): `dry_run=True` skips **destination writes only**; source nodes commit canonical rows (idempotent) because downstream nodes re-query them by id from their own sessions. Don't "fix" this to skip-commit without redesigning the engine's session model — rationale in `workflow_preview.py`.
