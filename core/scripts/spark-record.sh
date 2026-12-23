#!/usr/bin/env bash
# spark-record.sh — record a spark pass: one spark-questions-increment.sh call for the asked and
# fired questions, then spark_answers on this iteration's experience record. Fail-open. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/spark-record.py" "$@"
