#!/usr/bin/env bash
# Ship main to production: push it, wait for CI, push its tag, wait for the release.
#
# The tag starts .github/workflows/release.yml, so nothing deploys before CI passes.
# Safe to run again: it continues from the step that stopped.
set -euo pipefail
cd "$(dirname "$0")/.."

tag=$(git describe --exact-match --tags main) || { echo "main has no version tag. Run /release first."; exit 1; }
sha=$(git rev-parse main)

wait_for() { # workflow file
  local id=""
  for _ in {1..30}; do
    id=$(gh run list --workflow "$1" --commit "$sha" --event push --limit 1 \
      --json databaseId --jq '.[0].databaseId // empty')
    [ -n "$id" ] && break
    sleep 2
  done
  [ -n "$id" ] || { echo "Stopped: $1 has no run for $tag."; exit 1; }
  gh run watch "$id" --compact --exit-status && return
  echo "Stopped: $1 failed. See: gh run view $id --log-failed"
  echo "To retry it as it is: gh run rerun $id --failed, then deploy again."
  exit 1
}

# An annotated tag must not go out with main, before CI.
git push --no-follow-tags origin main
wait_for ci.yml
git push origin "$tag"
wait_for release.yml
echo "$tag is live."
