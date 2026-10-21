#!/usr/bin/env bash
# Read a session binding by SID. Thin shell wrapper around _session_binding.py.
#
# Usage:
#   bash core/scripts/session-binding-read.sh <SID> [--field <field>] [--json]
#
# Fields: agent | mode | session_id | started_at | started_by | source
# Default (no --field): prints the agent name (legacy-compatible output).
# --json: prints the full record as JSON.
#
# Exit codes:
#   0  resolved successfully (output on stdout)
#   1  unresolvable (no output)
#   2  bad usage
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
# The _into form: hooks call this on every tool call, so skip the subshell ().
source "$SCRIPT_DIR/_python_launcher.sh"
rt_python_launcher_into PYLAUNCH || PYLAUNCH=python3

if [ "$#" -lt 1 ]; then
    echo "usage: session-binding-read.sh <SID> [--field <field>] [--json]" >&2
    exit 2
fi

SID="$1"
shift

FIELD=""
EMIT_JSON=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --field)
            FIELD="$2"
            shift $(( $# >= 2 ? 2 : 1 ))
            ;;
        --json)
            EMIT_JSON=1
            shift
            ;;
        *)
            echo "unknown arg: $1" >&2
            exit 2
            ;;
    esac
done

# FAST PATH (). Twelve hooks call this on every tool call, and the two python launches below are 53 ms of the
# 80 ms the pulse hook costs (plan section 15). The default form answers here, with no interpreter, when the resolver
# would answer the same way without having to decide anything: a UUID sid, exactly one binding.yaml for it under a name
# the resolver counts, a flat file in the shape session-binding-write.py writes whose session_id and agent lines agree
# with where it lies, and an agent dir that has a local-paths.conf. Anything else (two bindings, another file shape, a
# name YAML reads as a boolean, no binding at all) falls through, and the resolver below stays the authority.
# _APD and _SDN mirror AGENTS_PARENT_DIR and SESSIONS_DIRNAME by hand (check-agents-parent-dir-sync.py).
_APD="agents"
_SDN="sessions"
if [ -z "$FIELD" ] && [ "$EMIT_JSON" -eq 0 ] && [[ $SID =~ ^[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$ ]]; then
    _root="$SCRIPT_DIR/../.."
    [ -z "$_APD" ] || _root="$_root/$_APD"
    _n=0
    _name=""
    _file=""
    for _f in "$_root"/*/"$_SDN/$SID/binding.yaml"; do
        [ -f "$_f" ] || continue
        _a="${_f#"$_root"/}"
        _a="${_a%%/*}"
        # _valid_agent_name: the resolver does not count a dir with a name like these
        case "$_a" in world|meta|core|node_modules|scripts) continue ;; esac
        case "$_a" in *[\\\ .]*|*$'\t'*|*$'\n'*|*$'\r'*) continue ;; esac
        _n=$((_n + 1))
        _name="$_a"
        _file="$_f"
    done
    # YAML reads these as a boolean or null, not as the text the agent line holds
    case "$_name" in y|n|yes|no|true|false|on|off|null) _n=0 ;; esac
    if [ "$_n" -eq 1 ] && [[ $_name =~ ^[a-z][a-z0-9_-]*$ ]] && [ -f "$_root/$_name/local-paths.conf" ]; then
        _lines=0
        _flat=1
        _sid_ok=0
        _agent_ok=0
        while IFS= read -r _line || [ -n "$_line" ]; do
            _lines=$((_lines + 1))
            if [ "$_lines" -gt 16 ]; then _flat=0; break; fi
            [ -n "$_line" ] || continue
            if [[ $_line =~ ^([a-z_]+):$ ]]; then
                _key="${BASH_REMATCH[1]}"; _val=""
            elif [[ $_line =~ ^([a-z_]+):\ ([A-Za-z0-9][A-Za-z0-9._/@+-]*)$ ]]; then
                _key="${BASH_REMATCH[1]}"; _val="${BASH_REMATCH[2]}"
            elif [[ $_line =~ ^([a-z_]+):\ \'([^\']*)\'$ ]]; then
                _key="${BASH_REMATCH[1]}"; _val="${BASH_REMATCH[2]}"
            else
                _flat=0; break
            fi
            case "$_key" in
                session_id)
                    if [ "$_sid_ok" -eq 0 ] && [ "$_val" = "$SID" ]; then _sid_ok=1; else _flat=0; fi ;;
                agent)
                    if [ "$_agent_ok" -eq 0 ] && [ "$_val" = "$_name" ]; then _agent_ok=1; else _flat=0; fi ;;
            esac
            [ "$_flat" -eq 1 ] || break
        done < "$_file"
        if [ "$_flat" -eq 1 ] && [ "$_sid_ok" -eq 1 ] && [ "$_agent_ok" -eq 1 ]; then
            printf '%s\n' "$_name"
            exit 0
        fi
    fi
fi

OUT=$($PYLAUNCH "$SCRIPT_DIR/_session_binding.py" "$SID" 2>/dev/null || true)
if [ -z "$OUT" ]; then
    exit 1
fi

if [ "$EMIT_JSON" -eq 1 ]; then
    printf '%s\n' "$OUT"
    exit 0
fi

# Field selector. Use py -3 to extract from the JSON line for robustness.
if [ -n "$FIELD" ]; then
    $PYLAUNCH -c "
import json, sys
data = json.loads('''$OUT''')
v = data.get('$FIELD')
if v is None or data.get('resolved') is False:
    sys.exit(1)
print(v)
"
    exit $?
fi

# Default: print agent name (legacy-compatible).
$PYLAUNCH -c "
import json, sys
data = json.loads('''$OUT''')
if data.get('resolved') is False:
    sys.exit(1)
print(data.get('agent', ''))
"
