---
paths:
  - "tests/**"
---
# Python Test Rules

What to test and what to mock is in `test-value.md`.

- Tests mirror `src/`: domain, use cases, services, connectors, and CLI under `tests/unit/`, repositories and API routes under `tests/integration/`. A new directory needs an `__init__.py`. The `unit` and `integration` markers come from the directory; add `slow` (over 1s) or `performance` (over 5s) by hand, and the default run skips those.
- A database test uses the `db_session` fixture, never `get_session()`, which escapes the rollback. It has the app role's rights as `TEST_USER_ID`, so the row-level security policies apply. Seed another user's rows with `as_owner` or `acting_as` (`tests.fixtures.tenants`). `@pytest.mark.owner_role(reason)` keeps the owner's rights, for a test of a `WHERE user_id` that a policy would hide.
- Use the factories in `tests.fixtures` (`make_track`, `make_playlist`, `make_connector_track`, `make_mock_uow`).
- On a class with slots, patch the class: `patch.object(ClassName, "method", mock)`.
- CLI: run `app` from `src.interface.cli.app` with `CliRunner`, and patch `resolve_*_ref` and `run_async` where the command module imports them. Assert the exit code, the output, and on an error path `"Traceback" not in result.output`.
