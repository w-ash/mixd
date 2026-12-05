# Gate and pre-commit

Steps 6–7 of `/release` for mixd.

## Step 6: Code health gate

**Zero tolerance. No exceptions. No "pre-existing" passes.**

Run ALL health checks before committing. If any check produces errors, warnings, or test failures — STOP. Do not proceed to Step 7.

### Checks to run

Run backend and frontend checks in parallel where possible (use parallel Bash calls):

This gate mirrors `.github/workflows/ci.yml`. If you change one, change both — a `/release` gate weaker than CI means green here and red on the PR.

**Backend (run in parallel):**
- `uv run pytest -m "" --cov --cov-report=term-missing --cov-fail-under=80` — the **full** suite including slow (~3.5min), with the coverage floor CI enforces. `/release` is a release; the fast subset is for iteration, not for shipping.
- `uv run ruff check . --fix` — lint + autofix
- `uv run ruff format .` — autoformat
- `uv run vulture` — dead code. CI runs it and a red step here shipped unnoticed for a month pre-v0.8.17; never skip it.
- `scripts/check_ratchet.sh` — bounds the sanctioned `# pyright: ignore` count so suppressions can't proliferate
- `uv run python scripts/check_test_vacuity.py --base-ref origin/main` — fails when a flagged test is not in `tests/.vacuity_baseline.json`, or when it gains an id in a test file changed since main; ids in unchanged files are printed as notes (`.claude/rules/test-value.md`). CI passes `HEAD~1`, which is the base branch tip on a PR merge commit
- `uvx deptry .` — undeclared and unused dependencies
- `uv run lint-imports --no-cache` — layer contracts. `--no-cache` is load-bearing: a cached run under-reports
- `uv run python scripts/check_backlog.py` — backlog hygiene (links, archive index, matrix ↔ files, changelog entry for the new version)

**Frontend (run in parallel with backend):**
- `pnpm --prefix web test` — Vitest component tests
- `pnpm --prefix web check` — Biome lint + `tsc`
- `pnpm --prefix web lint:dead` — knip dead-code check (CI runs it)
- `pnpm --prefix web build` — production build (catches TS type errors in bundled output)

**After the above complete:**
- `uv run basedpyright src/` — strict type checking (slowest check, runs last)
- **Playwright visual gate** — must run in the CI-pinned Docker image; native macOS runs false-fail. Procedure and current image tag live in `web/e2e/README.md`:
  `docker run --rm -e CI=true -v "$PWD":/work -w /work/web mcr.microsoft.com/playwright:v1.63.0-noble bash -c "corepack enable && corepack prepare pnpm@12.4.2 --activate && pnpm install --frozen-lockfile && pnpm test:e2e"`
  Then rerun `CI=true pnpm --prefix web install` on the host to restore native binaries. `CI=true` is required on both: pnpm 11 prompts before purging a `node_modules` built for another platform and aborts without a TTY.

### Test-value checks (`/release`-only, not in CI)

These checks are too slow for every push, so CI does not run them. They cover the release diff: every change since the merge base with `main`, committed or not. Rules are in `.claude/rules/test-value.md`.

```bash
base=$(git merge-base main HEAD)
changed() { { git diff --name-only --diff-filter=d "$base" -- "$@"; git ls-files --others --exclude-standard -- "$@"; } | sort -u; }
```

- **Red check:** run `bash scripts/check_tests_red.sh main`. It covers new pytest tests only; web tests are not red-checked. It lists new tests that already pass on the base branch. It only reports and always exits 0. A listed test does not guard this release's change: make it fail without the change, or say in the PR why it passes on base.
- **Domain mutation**, when the diff touches `src/domain/**`. Use the `scripts/mutmut_run.py` wrapper, never bare `mutmut` (see its docstring). Each changed file becomes a mutant-name glob such as `src.domain.matching.algorithms.*`:
  ```bash
  mods=$(changed 'src/domain/*.py' | sed -E 's#\.py$##; s#/__init__$##; s#/#.#g')
  [ -n "$mods" ] && uv run python scripts/mutmut_run.py run $(sed 's/$/.*/' <<<"$mods")
  uv run python scripts/mutmut_run.py results | grep -F "$(sed 's/$/./' <<<"$mods")"
  ```
  `uv run python scripts/mutmut_run.py show <name>` prints one mutant's diff.
- **Web mutation**, when the diff touches `web/src/lib/**` or `web/src/hooks/**`. Stryker takes the changed files as a comma-separated list, with paths relative to `web/`:
  ```bash
  files=$(changed web/src/lib web/src/hooks | grep -E '\.ts$' | grep -v '\.test\.ts$' | sed 's#^web/##' | paste -sd, -)
  [ -n "$files" ] && pnpm --prefix web test:mutate --mutate "$files"
  ```
  Survivors print in the clear-text report. The HTML report is `web/reports/mutation/mutation.html`.

**Survivors:** handle each per `.claude/rules/test-value.md` (Mutation survivors).

### Verifying results — read actual output, not wrappers

Before calling any check passed, read its real output. If you run a check with Bash `run_in_background`, do **NOT** trust the harness `(exit code 0)` summary — it has reported success for a `pnpm build` that actually ended `[ELIFECYCLE] Command failed with exit code 2`, and that shipped a `tsc` failure to prod. Tail the last ~10 lines of the output file and look for real failure signals (`error TS`, `[ELIFECYCLE]`, `FAILED`, `npm ERR!`, non-empty stderr) before proceeding. Foreground runs surface the real exit code directly, so this applies mainly to backgrounded checks.

### On failure

If ANY check fails:
1. **STOP** — do not proceed to Step 7, 8, or 9.
2. **Report the exact errors** — show the actual output, not a summary. The user needs to see what failed.
3. **Never assume issues are pre-existing.** If it fails now, it blocks now. This is the quality gate.
4. **Suggest an architectural fix** — propose a solution that addresses the root cause. Do NOT suggest suppressions (`# noqa`, `# type: ignore`, `# pyright: ignore`, `# biome-ignore`). If the check is catching something real, fix the code. If the check is wrong, fix the check's configuration.
5. **Wait for the user** to decide: fix the issues and re-run `/release`, or explicitly waive specific failures.

### On success

All checks pass with zero errors and zero warnings → proceed to Step 7.

## Step 7: Pre-commit hygiene

### 7a: Ensure generated-file exclusions

Check that `.pre-commit-config.yaml` excludes `^web/src/api/generated/` from `trailing-whitespace` and `end-of-file-fixer` hooks. These files are auto-generated by Orval (`pnpm --prefix web sync-api`), regenerated on every version bump, and already excluded from Biome linting. Fixing their whitespace is pointless — it returns on next codegen.

If the exclusions are already present, skip. If not, add them:

```yaml
-   id: trailing-whitespace
    exclude: ^web/src/api/generated/
-   id: end-of-file-fixer
    exclude: ^web/src/api/generated/
```

### 7b: Stage files

List all files to be staged, grouped by category:
- Backlog files (`docs/backlog/`) + `CHANGELOG.md`
- Version files (`pyproject.toml`, `uv.lock`)
- API schema and generated files (`web/openapi.json`, `web/src/api/generated/*`)
- Pre-commit config (if modified)
- Implementation source files
- Test files

Stage files by explicit name — never `git add -A` or `git add .`.

### 7c: Run pre-commit on staged files

Run `pre-commit run` (on staged files only, not `--all-files`) to catch any remaining issues.

- **All hooks pass**: proceed to Step 8.
- **Hooks auto-fix files** (ruff-format, trailing-whitespace): report which files were changed, re-stage them, and re-run `pre-commit run`. The second run should pass cleanly.
- **Hooks fail on non-auto-fixable issues** (invalid YAML, `breakpoint()` left in code, large files): STOP, report the failure, wait for user.
