#!/usr/bin/env bash
# spark-capture-batch.sh — the worker spark replay's bounded batch: `open` chooses the k oldest goals
# of spark_capture and writes the provenance record, `drain` subtracts them and checks the verdict. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/spark-capture-batch.py" "$@"
