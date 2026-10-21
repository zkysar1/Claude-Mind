#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# meta-log-append — daemon-aware wrapper. Appends a JSON record from stdin
# to meta/meta-log.jsonl.
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Read stdin body (JSON record)
#   3. POST /v1/meta/yaml/log
#   4. On 200, print the daemon's confirmation
#      ({"status":"logged","path":...,"offset":...,"bytes":...})
#
# The confirmation is the contract meta-strategies.md documents, and it is what
# makes a dropped or misrouted append self-detecting: `path` exposes a daemon
# bound to an unexpected meta root, `offset` proves the store actually grew.
# This wrapper used to discard the response with `> /dev/null` and exit 0
# silently, so a caller could not distinguish "written" from "swallowed"
# (; the /dev/null-on-a-governed-store shape guard-989 warns about).
#
# Usage: echo '{"event":"..."}' | meta-log-append.sh
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
# This wrapper takes NO flags: the record is JSON on stdin. A bare `--help` fell
# straight through to the stdin read and blocked (~4 h in a background task, then
# again in the foreground: ) and any other flag was silently ignored.
# Same two arms as the sibling store-writers (, guard-3145); refusing
# BEFORE the read means a flag can never wedge on stdin.
while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h)
            echo "Usage: bash $0 < record.json   — the record is JSON on STDIN; there are NO field flags." >&2
            echo "Canonical form: core/config/conventions/stdin-json-inputs.md" >&2
            exit 0;;
        *)
            echo "Error: '$1' is not a CLI flag for this script — the record goes in the JSON body via stdin." >&2
            echo "Run: bash $0 --help" >&2
            exit 2;;
    esac
done

# Read stdin (the JSON record) BEFORE invoking the daemon. Bounded: an open-but-idle
# stdin exits 2 with a usage error instead of wedging ().
source "$CORE_ROOT/scripts/_stdin_body.sh"
stdin_body_read "meta-log-append.sh"
BODY="$STDIN_BODY"

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

rc=0
RESP="$(rt_call POST /v1/meta/yaml/log --body-string "$BODY")" || rc=$?

case $rc in
    0) printf '%s\n' "$RESP"; exit 0;;
    # Surface the daemon's error body rather than exiting 1 mute — a refused
    # append must be distinguishable from a landed one at the call site, which
    # is the whole point of this wrapper emitting anything at all (guard-989).
    2) [ -n "$RESP" ] && printf '%s\n' "$RESP" >&2; exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESP="$(rt_call POST /v1/meta/yaml/log --body-string "$BODY")" || rc=$?
            if [ "$rc" = "0" ]; then printf '%s\n' "$RESP"; exit 0; fi
        fi
        rt_no_daemon_error "meta-log-append.sh";;
    *) exit $rc;;
esac
