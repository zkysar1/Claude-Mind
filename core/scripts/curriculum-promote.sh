#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# Promote curriculum stage if all gates pass — daemon-aware wrapper.
# Daemon path: rt_call POST /v1/curriculum/promote. The endpoint prints
# byte-compat-to-CLI stdout, so the response body is emitted verbatim
# (no translation).
# Usage: bash core/scripts/curriculum-promote.sh
set -euo pipefail

_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
source "$CORE_ROOT/scripts/_argv_strict.sh"

# ONE literal, shared by the help text and the refusal message — never two
# copies (see argv_strict_refuse_unknown's header in _argv_strict.sh).
_ACCEPTED_FLAGS="-h | --help"

# This script takes NO arguments, and it used to look at none: `--help`
# moved the agent up a stage when its gates passed.
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            argv_strict_help "$(basename "$0")" "(no arguments)" \
                "$_ACCEPTED_FLAGS" \
"  This command MUTATES: it moves the agent to the next curriculum stage when all
  gates of the present one pass. Never call it by hand: /curriculum-gates runs it
  once the user has confirmed the promotion. To look, use curriculum-status.sh."
            ;;
        -*)
            argv_strict_refuse_unknown "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS";;
        *)
            argv_strict_refuse_extra_positional "$(basename "$0")" "$1" 0 "$_ACCEPTED_FLAGS";;
    esac
done

# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

rc=0
rt_call POST /v1/curriculum/promote || rc=$?
case $rc in
    0) exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            rt_call POST /v1/curriculum/promote || rc=$?
            if [ "$rc" = "0" ]; then exit 0; fi
        fi
        rt_no_daemon_error "curriculum-promote.sh";;
    *) exit $rc;;
esac
