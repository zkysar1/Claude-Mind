#!/usr/bin/env bash
# Spark-question review plan (retire list, open slots, candidates) for
# /aspirations-spark's periodic review. See spark-review-plan.py. Read-only.
# Usage: spark-review-plan.sh [--active-file F --candidates-file F] [--rules-file F]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/spark-review-plan.py" "$@"
