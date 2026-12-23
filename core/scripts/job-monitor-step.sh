#!/usr/bin/env bash
# job-monitor-step.sh — one tick of a recurring goal that watches a background job.
# Usage: job-monitor-step.sh route <goal-id> [--source world|agent] [--origin-prefix P] [--title-prefix T]
#        job-monitor-step.sh retire <goal-id> [--source S] [--job-id J] [--deregister]
#            [--note-marker M --note TEXT] [--investigate ASP --fail-kind K --fail-detail D --elapsed H --label L]
# See job-monitor-step.py for the routes and what retire writes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/job-monitor-step.py" "$@"
