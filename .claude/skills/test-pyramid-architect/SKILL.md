---
name: test-pyramid-architect
description: Use this skill when you need pytest strategy design, async test debugging, fixture patterns, test-tier choice, or test-value checks (mutation testing, vacuity) for mixd backend.
---

# Backend Test Strategy — mixd

> Edit-time mechanics (fixtures, markers, directory placement, factories, structure) auto-load from `.claude/rules/test-patterns.md` when touching `tests/**` — this skill adds the strategy layer; don't restate the rule. Note: `unit`/`integration` markers are **auto-applied by directory** — never hand-add them.

## Tiers

What earns a test, mocks, and banned patterns → `.claude/rules/test-value.md`. Tier follows the layer that owns the contract, not a ratio.

- **Unit** — `tests/unit/`, <100ms. Domain = pure functions (no mocks); use cases = `make_mock_uow()`; connectors = `AsyncMock` HTTP clients.
- **Integration** — `tests/integration/`, real PostgreSQL via `db_session`, <1s. Repositories and API routes are *always* this tier (real SQL / real request cycle).
- **E2E** — complete CLI/user workflows, minimal mocking, critical paths only (import, sync, workflow execution).

## Before you write a test

Apply `.claude/rules/test-value.md` (kill criterion, expected values, mock boundaries, red first). For new behavior, also see the test fail with the behavior broken.

## Designing tests for a change

1. Which layer owns the behavior? Test there; don't retest it from the caller (trust the transform from the use case, the use case from the route).
2. Edge cases that earn their keep here: empty batches (batch-first code), duplicate keys against the real unique constraints, cross-user isolation (RLS + `WHERE user_id`).
3. Async-specific cases: transaction boundaries (does it commit inside `async with uow`?), concurrent claims (the schedules/workflow-runs partial-unique guards), cancellation paths.
4. Anything slow (>1s) gets `@pytest.mark.slow`; >5s `performance`; investigation scripts `diagnostic` — all three are skipped by default, so don't hide correctness assertions in them.

## Checking test value

- **Mutation testing** — mutates `src/domain/`. Run it through the wrapper, never bare `mutmut`; usage is in the `scripts/mutmut_run.py` docstring. Survivors: `test-value.md` (Mutation survivors).
  ```bash
  uv run python scripts/mutmut_run.py run "src.domain.<pkg>.<module>*"
  uv run python scripts/mutmut_run.py results      # survivors
  uv run python scripts/mutmut_run.py show <name>  # one mutant's diff
  ```
- **Vacuity check** — `scripts/check_test_vacuity.py` is an AST checker for the V-codes in `test-value.md`. It ratchets against `tests/.vacuity_baseline.json`: it fails when a flagged test is not in the baseline. With `--base-ref REF` it also fails when the baseline gains an id in a test file changed since REF, so fix a new offender in your change; do not add it with `--update-baseline`. An id in an unchanged file (a sharper checker) may enter the baseline.
- **Red check** — `scripts/check_tests_red.sh` reports new tests that pass on the base branch. For a bug fix or new behavior, such a test does not catch the change.

## Audit verdicts

For a sweep of existing tests, with the codes of `test-value.md`:

- DELETE: V5, V10, DUP.
- REWRITE: V1, V2, V3, V6, V7, V8, V9, when no other test covers the contract. When another test covers it, DELETE and name that test.
- V4: DELETE, unless the behavior that uses the attributes is untested. Then REWRITE to test that behavior.
- A V3/V9 line in a test with other real assertions: fix the line, keep the test.
- Protected tests: REWRITE only, never DELETE.
- Every DELETE names the surviving test that still catches the bug, or states the test was vacuous (V1/V7 with nothing to catch).

## Test-environment gotchas (source of most false confidence)

- Test DBs are built by the real migrations (`alembic upgrade head`, in `tests/conftest.py`), so migration-only DDL (pg_trgm GIN, BRIN, CHECK constraints, RLS policies) exists and can be tested.
- One testcontainer per pytest-xdist worker; per-test isolation is savepoint rollback via `db_session`. Never create sessions directly (`get_session()`) — it escapes the savepoint and pollutes the worker's DB.
- The `empty_database` fixture (`tests/integration/conftest.py`) truncates every table in the metadata — new tables join automatically.
- Characterization-first for risky refactors: pin current behavior with tests *before* moving code, so the change lands as an assertion flip, not a silent difference (the v0.8.16 executor-flatten and v0.8.18 identity nets are the house precedents).

## Debugging async tests

- **Hang on relationship access** → unloaded relationship without `selectinload()`; fix the repository query (or read via `loaded_list`/`loaded_one`).
- **Pass alone, fail together** → data pollution; something bypassed `db_session`, or module-level state.
- **Un-awaited coroutine warnings at teardown** → use the `fake_run_async` helper pattern (v0.7.8.19) to close them.
- **CI-only rendering flakes** in CLI tests → terminal width is not pinned for you; pass `env={"COLUMNS": "200"}` to `runner.invoke`, and don't assert on wrapped output.

## Useful commands

```bash
uv run pytest --durations=20         # find the slow tail
uv run pytest --cov=src/domain --cov-report=term
uv run pytest --co -q | wc -l        # census
```
