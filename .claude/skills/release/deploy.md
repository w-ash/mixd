# Land, tag, deploy, close out

Steps 9–10 of `/release` for mixd.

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
