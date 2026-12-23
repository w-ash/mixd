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
3. Never `git push` a tag here: a pushed tag deploys. Pushing stays with `deploy` (Step 9c), so the user keeps the final go/no-go.

### 9b: Tag the deployable commit

Now that the release commit is on `main`, tag it:

- Run `git tag v{VERSION}` (e.g., `git tag v0.6.6`). Because the fast-forward preserved the SHA, the tag lands on the exact commit that will deploy.

### 9c: Hand off to deploy

Let the user know what's ready and how to deploy when they choose to:

> Version is committed, landed on `main`, and tagged locally. When you're ready to deploy, run `deploy` in your terminal.

`deploy` runs `scripts/deploy.sh`. What it does, and what to do when it stops: `docs/deployment.md`, "Automated deploys". One deploy of the newest tag carries every release that waits on `main`, so never push an older tag, or `--tags`.

## Step 10: Close out (user-driven, separate from /release)

`/release` never promotes a feature from `🚀 Shipped` to `✅ Completed`. That happens only when the user explicitly confirms the feature is stable in prod after testing.

When the user says something like *"v0.7.6 is good, move on"* or *"close out v0.7.6"*:

1. In `docs/backlog/README.md`, transition that feature row from `🚀 Shipped` → `✅ Completed`.
2. If that closes the whole minor series, run the **cycle-close ritual** from the `backlog-format` rule: `git mv` **all** the series' files (a series may span several — e.g. `v0.7.0-1.md` + `v0.7.6.md` + …) to `docs/backlog/completed/`, update the `completed/README.md` index, re-point README matrix links, sweep `Complete`/`Superseded` one-off records into `completed/`, and trim the README "Shipped" narrative to current + previous cycle.
3. Run `uv run python scripts/check_backlog.py` — it flags anything the ritual missed (stale index, broken links, all-✅ series left in root).
4. No version bump, no commit required on its own — the closeout typically rides along with the next feature's first ship.

Do not initiate closeout inside `/release`; leave it as an explicit request the user makes when they're ready.
