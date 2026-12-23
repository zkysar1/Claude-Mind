#!/usr/bin/env bash
# precheck-residue-battery.sh — the aspirations-precheck skill's fixed probe
# lanes in one call per block (--block early at Phase 0-pre.0, --block late at
# Phase 0.5.0-pre2). Runs each lane's own script unchanged, passes its output
# through and adds a status line per lane. Dispatches to
# precheck-residue-battery.py; see its docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/precheck-residue-battery.py" "$@"
