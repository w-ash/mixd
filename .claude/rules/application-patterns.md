---
paths:
  - "src/application/**"
---
# Application Layer Rules

## Boundaries
- A use case runs through `execute_use_case()` (`runner.py`) and commits explicitly with `await uow.commit()`.
- `execute_system_use_case()` runs as the table owner, which bypasses row-level security. A new caller needs a reason to see every user's rows, and a line in the import contract.
- **Approved infrastructure bridges** are the `ignored_imports` in `pyproject.toml`. Anything else reaches infrastructure through a domain protocol and a `UnitOfWorkProtocol` accessor; copy `get_connection_provider()`.
- The application and the domain name no service (`scripts/check_service_names.py` counts them). Ask for a capability with `descriptors_with(...)`, or let the connector declare the fact in `ConnectorConfig`.
- Get a connector from the typed resolvers in `_shared/connector_resolver.py`, or in a workflow node from `NodeContext.get_connector(name, port)`. A new capability gets an entry in `CAPABILITY_BACKING` and a wrapper that names its protocol.
- A check that comes round every few seconds asks `recent_connection`, which answers from memory. `connection` reads the database each time and keeps it awake, which costs money.

## Use cases
- `execute(command, uow) -> Result`, with its own frozen Command and Result, also for a query without parameters. Repetition between use cases is intended. Share only the transaction and guard envelope, through the helpers in `use_cases/_shared/`.
- `ChatUseCase` streams and holds no UoW, because a transaction would stay open while the model answers. Each of its tool calls is an `execute_use_case()` of its own.

## Likes and playlists at a service
- **Only a rating that the user lowers by hand takes a like back** (`_shared/like_means.py`); every doubt keeps it. A service that gives no answer is not a no. A like that mixd took back keeps its row with `taken_back_at`: every read but `get_records` leaves it out. A like that the user takes back at a service goes when a workflow checks it, except at a service that declares `likes_export`: there it stays on record, so that no export sends it again.
- **A playlist rule handles a song once and never takes anything away** (`apply_playlist_assignments.py`). It keeps the row of each song that it handled, also of one that left.
- **A write to a service's playlist goes through `services/connector_push.py`**, inside `tell_what_is_there`, because an add can't always be taken back: whatever ends the write, the user reads what is at the service. Nothing between `hold_and_read` and the last write may commit, or the playlist's lock is gone.

## Workflows
- Each node opens its own session, so nodes share only what is committed. A source node saves its tracks before it returns, and every later node works on tracks that have an `id`.

## Preview use cases
- A diff preview (`PreviewPlaylistSyncUseCase`) computes and never commits.
- The workflow preview skips only the destination writes. Its source nodes commit, because later nodes read those rows from their own sessions, so don't "fix" it to skip the commit.
