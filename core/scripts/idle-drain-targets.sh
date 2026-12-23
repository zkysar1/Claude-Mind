#!/usr/bin/env bash
# idle-drain-targets.sh — the one item each aspirations-all-blocked idle drain
# target would work on (B6.7 Targets 2-4, B6.8 Targets 1-3): the freshest
# reflectable unreflected hypothesis, the newest unclaimed finding and the
# largest tree decompose candidate, read with the quiescence gate's own
# readers. Read-only; a target whose read fails is null.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/idle-drain-targets.py" "$@"
