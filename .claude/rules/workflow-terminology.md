---
paths:
  - "src/application/workflows/**"
  - "src/domain/entities/shared.py"
---
# Workflow Identifier Terminology

Three identifiers with one meaning each, in code, config keys, JSON, logs, and error messages:

- **`playlist_id`**: mixd's own row, `playlists.id` (UUID).
- **`connector_playlist_id`**: the cached row, `connector_playlists.id` (UUID).
- **`connector_playlist_identifier`**: the service's own id (`ConnectorPlaylistIdentifier`). Never call it a "playlist ID".

One exception: the config key `playlist_id` of the `source.playlist` and `destination.update_playlist` nodes holds the service's id when `connector` is set. Saved workflows, the seed JSON, and the web editor all have this shape, so split it only in all of them at once (`KNOWN TERMINOLOGY EXCEPTION` in `nodes/config_fields.py`).
