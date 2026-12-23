#!/usr/bin/env bash
# sprint-closure-guard.sh — the closure guards of /sprint-planning Phase 4 step 2 in one
# read: refuse a skip or expire whose target is in-progress, terminal, absent, ambiguous,
# recurring (retire it instead) or named in a live goal's blocked_by. Reads only; --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/sprint-closure-guard.py" "$@"
