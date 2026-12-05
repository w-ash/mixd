# Versions, backlog, and changelog

Steps 0–5 of `/release` for mixd. `SKILL.md` says when to read this file.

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
