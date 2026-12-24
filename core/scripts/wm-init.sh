#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# wm-init — daemon-aware wrapper. Initializes working memory from template.
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. POST /v1/wm/init (no query, no body)
#   3. On 200, translate daemon JSON to CLI-compat stdout line
#
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
source "$CORE_ROOT/scripts/_argv_strict.sh"

# ONE literal, shared by the help text and the refusal message — never two
# copies (see argv_strict_refuse_unknown's header in _argv_strict.sh).
_ACCEPTED_FLAGS="-h | --help"

# This script takes NO arguments, and it used to look at none: `--help`
# replaced the working memory of whoever asked.
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            argv_strict_help "$(basename "$0")" "(no arguments)" \
                "$_ACCEPTED_FLAGS" \
"  This command MUTATES: it REPLACES the whole working memory with the blank
  template. Nothing of the old one is kept. wm-reset.sh is the one that keeps the
  session's start time, the cadence trackers and what must survive a reset."
            ;;
        -*)
            argv_strict_refuse_unknown "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS";;
        *)
            argv_strict_refuse_extra_positional "$(basename "$0")" "$1" 0 "$_ACCEPTED_FLAGS";;
    esac
done

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

_translate() {
    # CLI contract: "Working memory initialized with {N} slots."
    # Daemon returns: {"ok": true, "slots": N}
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
print(f\"Working memory initialized with {resp['slots']} slots.\")
"
}

rc=0
RESPONSE="$(rt_call POST /v1/wm/init)" || rc=$?

case $rc in
    0) _translate "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/wm/init)" || rc=$?
            if [ "$rc" = "0" ]; then _translate "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "wm-init.sh";;
    *) exit $rc;;
esac
