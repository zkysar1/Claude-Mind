#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# wm-clear — daemon-aware wrapper. Clears a working-memory slot
# (null for scalars, [] for arrays).
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Parse slot arg
#   3. POST /v1/wm/clear?slot=<slot>
#   4. On 200, print nothing (CLI byte-compat: cmd_clear prints nothing on success)
#
# Usage: bash core/scripts/wm-clear.sh <slot>
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
source "$CORE_ROOT/scripts/_argv_strict.sh"

# ONE literal, shared by the help text and the refusal message. A slot name never
# starts with '-', so every dash token is a flag or a typo, never a slot.
_ACCEPTED_FLAGS="-h | --help"

SLOT=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            # BEFORE the -*) arm, for the reason given in wm-prune.sh. Help exits 0 and
            # clears NOTHING — the old catch-all arm took `--help` as a SLOT NAME and
            # cleared it ().
            argv_strict_help "$(basename "$0")" "<slot>" \
                "$_ACCEPTED_FLAGS" \
"  This command MUTATES working memory: it clears <slot> (null for a scalar, []
  for an array). There is no --dry-run, so --help is the only probe that clears
  nothing."
            ;;
        -*)
            argv_strict_refuse_unknown "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS";;
        *) SLOT="$1"; shift;;
    esac
done

if [ -z "$SLOT" ]; then
    echo "Error: slot name required." >&2
    exit 1
fi

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

QUERY="slot=$(rt_url_encode "$SLOT")"

rc=0
rt_call POST /v1/wm/clear --query "$QUERY" > /dev/null || rc=$?

case $rc in
    0) exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            rt_call POST /v1/wm/clear --query "$QUERY" > /dev/null || rc=$?
            if [ "$rc" = "0" ]; then exit 0; fi
        fi
        rt_no_daemon_error "wm-clear.sh";;
    *) exit $rc;;
esac
