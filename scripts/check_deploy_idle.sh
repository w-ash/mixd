#!/usr/bin/env bash
# Deploy gate: wait until a deploy cannot cut off a running import.
#
# A Fly deploy replaces the machine, and imports run inside the app's process.
# Exits 0 when no machine is running, or when the app answers `busy: false`.
# Anything else (busy, no answer, an error page, a failed flyctl call) is tried
# again every 30 seconds. After 30 minutes it exits 1, which refuses the deploy.
#
# Usage: FLY_API_TOKEN=... scripts/check_deploy_idle.sh
set -euo pipefail
cd "$(dirname "$0")/.." # flyctl reads the app's name from fly.toml

deadline=$(($(date +%s) + 1800))
while :; do
  # Before the health request, because that request starts a stopped machine.
  if [ "$(flyctl machine list --json | jq 'all(.[]; .state | IN("stopped", "failed", "destroyed"))')" = true ]; then
    echo "No machine is running, so no import is either. Deploying."
    exit 0
  fi

  answer=$(curl -fsS --max-time 10 "https://mixd.fly.dev/api/v1/health?busy=true") || true
  echo "Health answer: ${answer:-none}"
  if [ "$(jq .busy <<<"$answer")" = false ]; then
    # `busy` leaves out runs older than the reaper's 12-hour bound (REAP_AGE_BOUND).
    stale=$(jq '.stale_running_operation_runs // 0' <<<"$answer")
    if [ "$stale" -gt 0 ]; then
      echo "::warning::$stale run(s) older than 12 hours were counted as dead. If one is a real import, cancel this deploy now."
    fi
    echo "No import is running. Deploying."
    exit 0
  fi

  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "::error::Deploy refused: for 30 minutes the app was busy or did not say that it was idle. See 'When a deploy is refused' in docs/deployment.md."
    exit 1
  fi
  sleep 30
done
