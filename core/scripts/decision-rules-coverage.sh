#!/usr/bin/env bash
# decision-rules-coverage.sh - liveness census + verdict for reflect-maintain Step 2.55 ().
# Prints ONE JSON line; "verdict": "GO" is the only value that lets Step 2.55 retire a rule.
#
# Usage: bash core/scripts/decision-rules-coverage.sh [--tree DIR] [--floor PCT] [--retire-days N]

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/decision-rules-coverage.py" "$@"
