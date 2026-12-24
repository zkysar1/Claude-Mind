#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Restore all WM slots from compact checkpoint.
# Called by Phase -0.5c of the aspirations loop.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
# Argument guard (): the .py reads no arguments, so EVERY argument
# forwarded to it was silently ignored and the invocation became a real restore
# or stale-skip — a usage probe (`--help`) consumed the compaction checkpoint.
# Refuse here, before the python call, so no path reaches the restore with an
# argument. -h/--help print usage and exit 0; anything else exits 2 naming the
# accepted forms. The bare call is unchanged.
if [ "$#" -gt 0 ]; then
    case "$1" in
        -h|--help)
            printf 'Usage: compact-restore-slots.sh\n'
            printf 'Restores all WM slots from compact-checkpoint.yaml. Takes no arguments.\n'
            printf 'Called by Phase -0.5c of the aspirations loop (bare invocation).\n'
            exit 0
            ;;
        *)
            printf 'compact-restore-slots.sh: error: unknown argument: %s\n' "$1" >&2
            printf 'This script takes NO arguments. Accepted form: compact-restore-slots.sh (bare).\n' >&2
            exit 2
            ;;
    esac
fi
_rc=0
python3 "$CORE_ROOT/scripts/compact-restore-slots.py" "$@" || _rc=$?
# Post-autocompact resume is where the "run the always-run calls from memory,
# skip Skill(aspirations-precheck)" shape is born (measured 2026-08-17:
# 4 compactions in 100 min, precheck dark for 4 iterations). Print the
# precheck-gap verdict as the LAST lines so a `| tail -N` reader still sees it.
# Fail-open; the restore's own rc is preserved.
bash "$CORE_ROOT/scripts/precheck-gap-check.sh" 2>/dev/null || true
exit "$_rc"
