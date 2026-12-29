---
paths:
  - "alembic/**"
  - "src/infrastructure/persistence/database/**"
---
# Database Migration Rules

- **Run `uv run alembic heads` before you set `down_revision`**: there must be exactly one head. Prefix the revision id with the next number (`016_playlist_metadata_mappings`).
- **A new table with a `user_id` gets its policy in the same migration** (`ENABLE`, `FORCE`, `user_isolation`), or joins the exceptions in `docs/architecture/database.md`.
- **Test each migration on a throwaway database**: `docker run -d postgres:17-alpine`, then `alembic upgrade head`, `downgrade <prior>`, and `upgrade head` with that database's URL on each command line. The test suite starts from an empty database, so it misses a broken downgrade, and a migration that fails on existing rows.
- **Keep identifiers to 63 characters.** `op.f()` silently shortens a longer one with a hash, and a later rename of the declared name fails. Rename such a constraint through a `pg_constraint` lookup.
- **A renamed enum string needs an `UPDATE` of the stored rows** in the migration.
- A migration file is one transaction and rolls back whole, so it needs no recovery logic. Slow data work doesn't belong in one: the deploy stops it after 5 minutes.
