---
name: release
description: Cuts a mixd release. Reconciles the backlog, runs the full gate with zero tolerance, bumps the version, commits, lands the release on main, and tags it ready for `scripts/deploy.sh`.
disable-model-invocation: true
allowed-tools: Bash Read Edit Grep Glob
---

# Release

Follow the release procedure of the `ops:changelog-standard` skill. Load it first. mixd differs
from it as follows, and where they differ this skill wins.

Recent commits:
!`git log --oneline -5`

- Mode: release-per-ship. Version: `major.minor.feature.revision` in `pyproject.toml` (the
  `version-management` rule).
- Branch: work may sit on a `feat/…` branch; step 9 lands it on `main`. With an open PR on the
  branch, stop: the user merges it, then runs `/release` on `main`.
- Push: never. The user runs `scripts/deploy.sh`, which waits for CI before it pushes the tag; the
  `v*` tag runs `release.yml`, which publishes the GitHub Release and deploys to Fly.io.

## Steps

0–5. Read `shapes.md` and follow it: classify the release as a first release of a feature or a
     revision, reconcile the backlog, move the README row to `🚀 Shipped` (never `✅ Completed`),
     write the `CHANGELOG.md` entry, bump the version, and sync `uv` and the OpenAPI codegen.
6–7. Read `gate.md` and follow it: the full gate, which mirrors `.github/workflows/ci.yml`, the
     test-value checks that CI does not run, and `pre-commit run` on the staged files. On any
     failure, stop and show the real output.
8.   Commit as `<type>: v<version> — <summary>`, for example `feat: v0.7.6 — Spotify flow polish`
     or `fix: v0.7.6.1 — tag rename atomicity`. The prefix carries the nature of the work. No
     `Co-Authored-By` trailer, never `--no-verify`.
9–10. Read `deploy.md` and follow it: fast-forward `main` to the release commit (stop if `main`
     has diverged), `git tag v<version>`, and tell the user to run `scripts/deploy.sh`. Closing a feature out
     to `✅ Completed` happens only when the user asks, outside `/release`.
