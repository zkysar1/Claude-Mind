#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# meta-set.sh — Set a field in a meta-strategy file (bounds-validated, auto-logged)
# Daemon path: rt_call POST /v1/meta/yaml/set. The CLI printed nothing on success;
# the daemon returns a JSON ack, which this wrapper prints to stdout ().
# Usage: meta-set.sh <file> <dotpath> <value> [--string] [--repair] [--reason "..."]
#        meta-set.sh <file> <dotpath> --remove --expect <json> [--reason "..."]
# --remove undoes an APPEND (): it takes the LAST element out of a list, and
# only when it is still the one --expect names, so a rollback never deletes a peer's
# newer element. It registers no backpressure monitor.
# --repair declares the write a REPAIR of a corrupt value (): it registers no
# backpressure monitor, because that monitor's rollback target would be the corrupt value
# itself. The daemon refuses a repair without --reason, and marks its meta-log record.
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
FILE=""; DOTPATH=""; VALUE=""; STRING=0; REASON=""
REMOVE=0; EXPECT=""; HAVE_EXPECT=0; REPAIR=0
POS=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --string) STRING=1; shift;;
        --reason) REASON="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --remove) REMOVE=1; shift;;
        --repair) REPAIR=1; shift;;
        --expect) EXPECT="${2-}"; HAVE_EXPECT=1; shift $(( $# >= 2 ? 2 : 1 ));;
        *)
            case $POS in
                0) FILE="$1";;
                1) DOTPATH="$1";;
                2) VALUE="$1";;
            esac
            POS=$((POS + 1))
            shift;;
    esac
done

if [ "$REMOVE" = "1" ]; then
    # An undo of an append carries no value, and the element it expects is mandatory.
    if [ -z "$FILE" ] || [ -z "$DOTPATH" ] || [ "$POS" -ne 2 ] || [ "$HAVE_EXPECT" != "1" ]; then
        echo "Usage: meta-set.sh <file> <dotpath> --remove --expect <json> [--reason \"...\"]" >&2
        exit 1
    fi
elif [ -z "$FILE" ] || [ -z "$DOTPATH" ] || [ "$POS" -lt 3 ] || [ "$HAVE_EXPECT" = "1" ]; then
    echo "Usage: meta-set.sh <file> <dotpath> <value> [--string] [--reason \"...\"]" >&2
    exit 1
fi

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

# Build JSON body. Use python to ensure correct JSON encoding of the value.
BODY="$($(rt_python_launcher) -c "
import json, sys
body = {'file': sys.argv[1], 'dotpath': sys.argv[2], 'value': sys.argv[3]}
if sys.argv[4] == '1':
    body['string'] = True
if sys.argv[5]:
    body['reason'] = sys.argv[5]
if sys.argv[6] == '1':
    # Undo of an append (): no value, and expect is typed JSON, never a string.
    del body['value']
    body['remove'] = True
    body['expect'] = json.loads(sys.argv[7])
if sys.argv[8] == '1':
    # A declared repair of a corrupt value (): no monitor with a corrupt rollback target.
    body['repair'] = True
print(json.dumps(body, ensure_ascii=False))
" "$FILE" "$DOTPATH" "$VALUE" "$STRING" "$REASON" "$REMOVE" "$EXPECT" "$REPAIR")"

# SURFACE THE DAEMON'S ACK (). This call used to end in `> /dev/null`, so a
# caller got rc=0 and ZERO bytes for a landed write and for a swallowed one alike
# (the shape  fixed in meta-log-append.sh). The ack is
# {"status":"set","meta_change_id":...}; it goes to STDOUT on success.
rc=0
RESP="$(rt_call POST /v1/meta/yaml/set --body-string "$BODY")" || rc=$?

case $rc in
    0) printf '%s\n' "$RESP"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESP="$(rt_call POST /v1/meta/yaml/set --body-string "$BODY")" || rc=$?
            if [ "$rc" = "0" ]; then printf '%s\n' "$RESP"; exit 0; fi
        fi
        rt_no_daemon_error "meta-set.sh";;
    *) exit $rc;;
esac
