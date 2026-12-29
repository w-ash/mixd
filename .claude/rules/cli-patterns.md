---
paths:
  - "src/interface/cli/**"
---
# CLI Command Rules

- One file per command group, registered in `app.py`. `cli_helpers.py` has the shared resolvers, validators, tables, and summaries: use them, so that commands take the same input and give the same messages.
- An argument that names a track or playlist is a `str` for `resolve_track_ref` or `resolve_playlist_ref`. Take a raw `UUID` only where the exact id matters (merge, admin).
- A bad argument raises `typer.BadParameter` (exit 2). A `NotFoundError` prints one red line and exits 1. A database error goes to `handle_cli_error`. The user never sees a traceback.
- Results go to `get_console()` and errors to `get_error_console()` (stderr), so that piped output stays clean. In a batch, print each failure first and the summary last.
