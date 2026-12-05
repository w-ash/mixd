---
name: release
description: Ship a completed backlog version — reconcile against stories, run all health checks with zero tolerance, bump version, commit, and land the release commit on main so it's ready to deploy. Use after all implementation for a version is done.
user-invocable: true
disable-model-invocation: true
allowed-tools: Bash Read Edit Grep Glob
---

# Release

Post-implementation release workflow for a completed backlog version.

Recent commit conventions:
!`git log --oneline -5`

## Versioning scheme

Mixd uses `major.minor.feature.revision` — see the `version-management` rule. Summary for this skill:

- First ship of a new feature (e.g., `0.7.6`) → bump **feature**, no revision segment.
- Any ship after that on the same feature, while it's still `🚀 Shipped` in the roadmap (post-deploy fixes, additions discovered during prod testing) → bump **revision** (`0.7.6.1`, `0.7.6.2`, ...).
- The README row transitions `🔜 Not Started` → `🔨 In Progress` → `🚀 Shipped` via `/release`. **Promotion to `✅ Completed` is always user-driven**, never something `/release` decides on its own.

## Step 0: Pre-flight checks

- Run `git status` to see the current state. If there are unexpected untracked or modified files beyond implementation work, warn the user before proceeding. Note the current branch — ship work usually lives on a `feat/…` branch, and Step 9 lands it on `main` (the deploy source) as part of getting the release ready to deploy.
- If the current branch has an open pull request (`gh pr view --json state -q .state` prints `OPEN`), stop. Tell the user to merge the PR, then run `/release` on `main`. A local merge bypasses the PR, and a squash merge gives the commit a new hash, so a tag made before the merge marks the wrong commit.
- Read `docs/backlog/README.md` to identify the current feature row and what comes next.
- Read `pyproject.toml` to check the current version.

Classify the ship into one of three shapes before proceeding:

| Shape | Detection | Version action | Backlog-row action |
|---|---|---|---|
| **First ship of a new feature** | The first `🔨 In Progress` or `🔜 Not Started` row matches the work in `git status` | Bump **feature** (e.g., `0.7.5` → `0.7.6`) | `🔜 Not Started` / `🔨 In Progress` → `🚀 Shipped` |
| **Revision of the `🚀 Shipped` feature** | The current row is `🚀 Shipped` and the working-tree changes are fixes/additions on that feature | Bump **revision** (e.g., `0.7.6` → `0.7.6.1`, or `0.7.6.1` → `0.7.6.2`) | No row change; stays `🚀 Shipped` |
| **Already shipped this exact feature + revision** | Matching version is already tagged and the row is `🚀 Shipped` or `✅ Completed` with no new changes | Stop — "This version is already shipped." | none |

If the shape is ambiguous (e.g., `git status` shows work that straddles both the current `🚀 Shipped` feature and an unstarted one), stop and ask the user which to ship.

## Step 1: Reconcile implementation against backlog

Behavior depends on the shape classified in Step 0.

### First ship of a new feature

- From the README version matrix, find the feature row being shipped.
- Read the corresponding `docs/backlog/v0.X.x.md` file.
- Review `git log` since the last shipped version and `git status` to understand what was actually implemented.
- Compare the actual changes against each unchecked `- [ ]` story in the backlog:
  - **Clearly done**: The implementation fully satisfies the story's "What" — check it off.
  - **Partially done or done differently**: Update the story's Notes field to describe what was actually delivered and how it differs from the plan. Check it off only if the intent was met, even if the approach changed.
  - **Not touched**: Leave unchecked.
- If implementation substantially deviates from the plan (new scope, skipped stories, different architecture), stop and report the discrepancies to the user before making any backlog changes. Wait for instructions.
- Leave the **Post-Deploy Revisions** epic alone — it belongs to the `🚀 Shipped` phase, not to the first ship.

### Revision of the `🚀 Shipped` feature

- A revision doesn't necessarily correspond to a pre-planned backlog story. It often ships work discovered during prod testing.
- Append an entry to the feature's **Post-Deploy Revisions** epic in `docs/backlog/v0.X.x.md`. One bullet per revision, ordered by revision number:
  - `- [x] **v0.7.6.1** (YYYY-MM-DD) — one-line description of what shipped and why` + a short Notes sentence on what triggered it.
- If the revision closes a pre-existing unchecked story in the backlog (rare but possible), check it off per the "first ship" rules.
- Never promote the feature row to `✅ Completed` from this step; revisions never close the feature out.

## Step 2: Update backlog stories

In `docs/backlog/v0.X.x.md`, for each story confirmed as done (first-ship shape only; revisions use the Post-Deploy Revisions epic instead — see Step 1):
- Check the box: `- [ ]` → `- [x]`
- Set `Status: Completed (YYYY-MM-DD)` with today's date
- Update Notes if the implementation differed from the original plan — the backlog should reflect what actually shipped, not just what was planned

## Step 3: Update the roadmap (transition to 🚀 Shipped, never ✅ Completed)

In `docs/backlog/README.md`:

**First-ship shape:**
- Transition the feature row from `🔜 Not Started` / `🔨 In Progress` → `🚀 Shipped`.
- Update the `**Current Version**:` header to the newly shipped version number.
- Update the `**Next**:` header to the next `🔜 Not Started` feature from the matrix.
- Add a one-line entry at the top of the "Shipped — current cycle" list: `**vX.Y.Z** (YYYY-MM-DD) — one-sentence user benefit.` Max 1–3 lines — the full entry lives in `CHANGELOG.md` (Step 3c), never a paragraph here.
- **Do not** write `✅ Completed`. That transition is user-driven and happens later, separately, when the user confirms the feature is stable in prod.

**Revision shape:**
- No row-status change. The feature stays `🚀 Shipped`.
- Update the `**Current Version**:` header to the new revision (e.g., `0.7.6.1`).
- Add the same one-line "Shipped" entry for the revision.
- The `**Next**:` header is unchanged.

## Step 3b: Archive completed version file

File archival happens **only when the user explicitly closes out the last feature in a minor series** (see Step 10) — never inside `/release`'s automatic flow. Skip this step.

## Step 3c: Changelog entry

Add a dated section at the top of `CHANGELOG.md` (repo root, newest first):

```
## [X.Y.Z(.R)] — YYYY-MM-DD
```

- **Lead sentence = user benefit** — what the user can do now, not what changed internally. Technical bullets after.
- End with a link to the version file section: `→ [details](docs/backlog/vX.Y.x.md#anchor)`.
- Revisions get short entries mirroring their Post-Deploy Revisions bullet.

The release workflow publishes this exact section as the GitHub Release notes and **fails the release if the entry is missing** — this step is not optional.

## Step 4: Bump the version

Bump according to the shape classified in Step 0:

- **First ship of a new feature**: bump the **feature** segment (e.g., `0.7.5` → `0.7.6`). No revision segment.
- **Revision of the `🚀 Shipped` feature**:
  - If the current version has no revision segment (e.g., `0.7.6`), bump to `0.7.6.1`.
  - If the current version already has a revision segment (e.g., `0.7.6.2`), increment it (`0.7.6.3`).
  - If the current version is a historical `.postN` form (e.g., `0.7.5.post2`), the next revision starts the new scheme — continue the count: `0.7.5.post2` → `0.7.5.3` (continues from the `.post2` count). Don't reset or re-tag history.
- Never use `.postN`; it's reserved for metadata-only fixes and mixd doesn't ship those.

Write the new version into `pyproject.toml`.

## Step 5: Sync toolchain

Only if Step 4 changed `pyproject.toml`:
1. `uv sync` — updates installed package metadata so `importlib.metadata.version()` returns the new version
2. `pnpm --prefix web sync-api` — exports OpenAPI schema (picks up new version) + runs Orval codegen
3. Verify: `uv run python -c "from src import __version__; print(__version__)"` — should print the new version

If the version was not bumped, skip this entire step.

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

## Step 8: Commit

Create a git commit following the conventions from the git log above. The first line should carry the full version in the form `<type>: v<version> — <summary>`, e.g.:

- First feature ship: `feat: v0.7.6 — Spotify flow polish`
- Revision (fix): `fix: v0.7.6.1 — tag rename atomicity`
- Revision (new work found in prod): `feat: v0.7.6.2 — preview cache warmup`
- Revision (internal cleanup): `refactor: v0.7.6.3 — extract resolve helper`

The conventional-commit prefix (`fix:` / `feat:` / `refactor:` / `chore:`) carries the nature of the work; the version number just counts. Do **not** append a `Co-Authored-By` trailer.

If the commit fails (it shouldn't after Step 7c, but just in case):
- Read the hook output to understand what failed
- If hooks auto-fixed files: re-stage and retry once
- If it fails again: STOP and report. Do NOT use `--no-verify`.

## Step 9: Land on main, tag, and deploy

The whole point of `/release` is to leave the release **ready to deploy**, and `deploy` sources from `main` — so a release commit stranded on a feature branch is not shipped. Land it on `main`, tag the deployable commit, then hand off to `deploy`.

### 9a: Land the release commit on `main`

Ship work usually happens on a `feat/…` branch, so the commit from Step 8 must be brought onto `main` before it's deployable. Do this **before** tagging, so the tag marks the commit that actually deploys.

1. If already on `main`, skip to 9b.
2. Otherwise, check whether `main` can fast-forward to the release commit:
   `git merge-base --is-ancestor main HEAD` (exit 0 = yes).
   - **Fast-forward possible** (`main` is an ancestor of the release commit — the common case, since the feature branch was cut from `main`): land it with a linear, no-merge-commit fast-forward:
     ```
     git checkout main
     git merge --ff-only <feature-branch>
     ```
     End on `main` — `deploy` pushes the current branch, and you want that to be `main`.
   - **`main` has diverged** (not fast-forwardable — someone pushed to `main` since the branch was cut): **STOP. Do not force, rebase, or pick a merge strategy on your own.** Show the user both sides (`git log --oneline main..HEAD` and `HEAD..main`) and ask how they want to reconcile (rebase the feature branch onto `main`, or a merge commit). Resume only after they choose.
3. Never `git push` here — pushing stays with `deploy` (Step 9c), so the user keeps the final go/no-go.

### 9b: Tag the deployable commit

Now that the release commit is on `main`, tag it:

- Run `git tag v{VERSION}` (e.g., `git tag v0.6.6`). Because the fast-forward preserved the SHA, the tag lands on the exact commit that will deploy.

### 9c: Hand off to deploy

Let the user know what's ready and how to deploy when they choose to:

> Version is committed, landed on `main`, and tagged locally. When you're ready to deploy, run `deploy` in your terminal.

### What `deploy` does

`deploy` is a shell function (defined in `~/.zshrc`) that:

1. Guards against missing tags (must run `/release` first)
2. Pushes the commit and tag to origin together
3. The `v*` tag triggers `.github/workflows/release.yml`, which runs two jobs:
   - **GitHub Release**: publishes the tag's `CHANGELOG.md` section as the release notes (fails if the entry from Step 3c is missing)
   - **Deploy to Fly.io**: first **waits for in-flight imports** — the job polls `/api/v1/health?busy=true` every 30s (up to 30 min) and holds the deploy while an import run or a queued export file is in flight, because a deploy replaces the machine and would kill the run; after 30 min it fails with a clear message (wait for the import or cancel it, then re-run the workflow). Once idle: `flyctl deploy --remote-only` with `BUILD_HASH=$GITHUB_SHA`
4. Polls for the exact workflow run matching the pushed commit (up to 60s), then streams it via `gh run watch`
5. Fly.io runs `alembic upgrade head` as the release command (before switching traffic)
6. Health check at `/api/v1/health` gates the traffic cutover

## Step 10: Close out (user-driven, separate from /release)

`/release` never promotes a feature from `🚀 Shipped` to `✅ Completed`. That happens only when the user explicitly confirms the feature is stable in prod after testing.

When the user says something like *"v0.7.6 is good, move on"* or *"close out v0.7.6"*:

1. In `docs/backlog/README.md`, transition that feature row from `🚀 Shipped` → `✅ Completed`.
2. If that closes the whole minor series, run the **cycle-close ritual** from the `backlog-format` rule: `git mv` **all** the series' files (a series may span several — e.g. `v0.7.0-1.md` + `v0.7.6.md` + …) to `docs/backlog/completed/`, update the `completed/README.md` index, re-point README matrix links, sweep `Complete`/`Superseded` one-off records into `completed/`, and trim the README "Shipped" narrative to current + previous cycle.
3. Run `uv run python scripts/check_backlog.py` — it flags anything the ritual missed (stale index, broken links, all-✅ series left in root).
4. No version bump, no commit required on its own — the closeout typically rides along with the next feature's first ship.

Do not initiate closeout inside `/release`; leave it as an explicit request the user makes when they're ready.
