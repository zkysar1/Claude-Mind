#!/usr/bin/env bash
# work-discovery-file.sh — file one sq-013 discovery in one call: add status, priority,
# discovered_by, discovery_type and origin_signal to the judged goal JSON on stdin (from the
# handler's step 5 tables), file it through aspirations-add-goal.sh (its refusals and exit
# code passed through as they are), then write the evolution-log spark row once the reply
# names the new goal. Caller: the sq-013 spark handler (core/config/spark-handlers/sq-013.md).
# Usage, exit codes and what stays with the model: work-discovery-file.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/work-discovery-file.py" "$@"
