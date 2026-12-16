#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# evolution-log-append — daemon-aware wrapper. Appends an evolution event
# from stdin JSON.
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Read stdin body (JSON evolution event)
#   3. POST /v1/aspirations/evolution-append
#   4. On 200, print the event to stdout (indent=2, ensure_ascii=False)
#
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
# This wrapper takes NO flags: the record is JSON on stdin. A bare `--help` fell
# straight through to the stdin read and blocked (three agents on three dates,
# ) and any other flag was silently ignored. Same two arms as the sibling
# store-writers (, guard-3145); refusing BEFORE the read means a flag can
# never wedge on stdin.
while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h)
            echo "Usage: bash $0 < record.json   — the record is JSON on STDIN; there are NO field flags." >&2
            echo "Fields: event and details are required; date is optional (defaults to today, UTC, YYYY-MM-DD)." >&2
            echo "Canonical form: core/config/conventions/stdin-json-inputs.md" >&2
            exit 0;;
        *)
            echo "Error: '$1' is not a CLI flag for this script — the record goes in the JSON body via stdin." >&2
            echo "Run: bash $0 --help" >&2
            exit 2;;
    esac
done

# Read stdin (the JSON evolution event) BEFORE invoking the daemon. Bounded: an
# open-but-idle stdin exits 2 with a usage error instead of wedging ().
source "$CORE_ROOT/scripts/_stdin_body.sh"
stdin_body_read "evolution-log-append.sh"
BODY="$STDIN_BODY"

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

#  — MEND THE CALL SHAPES THE SKILLS LEAVE IMPLICIT. The record is composed by skill pseudocode
# (about forty call lines), and the daemon only REFUSES what it cannot parse or validate, so a record that
# fell short was lost with the refusal as its only trace: 4 of 4 refusals read in the 16 fleet runs of
#  never re-landed. The repair sits here, at the one chokepoint every call site shares, rather than
# in each skill line, because pseudocode quality rules do not execute under context pressure (rb-10008):
#   * `date` absent, empty, a placeholder (<today>, {today}, <date>, ...) or unexpanded command-substitution
#     text (`$(date +%Y-%m-%d)` inside single quotes reaches us literal)  ->  today, UTC, YYYY-MM-DD;
#   * an empty body, or data after the first JSON value (two events in one call)  ->  a Usage line, exit 2.
# Everything else goes to the daemon untouched, so its own refusal still names a missing event/details or a
# malformed date. Fail-open: if the repair itself cannot run, the body is sent as it arrived.
_NORM_PY="$(cat <<'PY'
import datetime, json, re, sys
USAGE = ('Usage: echo \'{"event":"<name>","details":"<one line>"}\' | bash core/scripts/evolution-log-append.sh'
         '  (ONE JSON object per call; "date" is optional and defaults to today, UTC, YYYY-MM-DD)')
PLACEHOLDER = re.compile(r'^\s*(?:|<today>|\{today\}|<date>|\.\.\.)\s*$|\$\(|`', re.I)


def send(body):
    # Bytes in, bytes out: on Windows a text stream writes every "\n" as "\r\n", which altered the body.
    sys.stdout.buffer.write(body.encode('utf-8', 'surrogateescape'))


raw = sys.stdin.buffer.read().decode('utf-8', 'surrogateescape')
if not raw.strip():
    sys.stderr.write('evolution-log-append.sh: empty body. ' + USAGE + '\n')
    sys.exit(2)
text = raw.lstrip()
try:
    evt, end = json.JSONDecoder().raw_decode(text)
except ValueError:
    send(raw)                        # not JSON: the daemon names the parse error
    sys.exit(0)
if text[end:].strip():
    sys.stderr.write('evolution-log-append.sh: data after the first JSON value; one call writes ONE event, '
                     'so call it once per event. ' + USAGE + '\n')
    sys.exit(2)
if isinstance(evt, dict):
    d = evt.get('date')
    if d is None or (isinstance(d, str) and PLACEHOLDER.search(d)):
        evt['date'] = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
        send(json.dumps(evt, ensure_ascii=False))
        sys.exit(0)
send(raw)
PY
)"
_nrc=0
# shellcheck disable=SC2086
_NORM_BODY="$(printf '%s' "$BODY" | $(rt_python_launcher) -c "$_NORM_PY")" || _nrc=$?
case $_nrc in
    0) BODY="$_NORM_BODY";;
    2) exit 2;;
    *) echo "[evolution-log-append] WARN: body repair could not run (rc=$_nrc) — sending the body as it arrived" >&2;;
esac

_print_record() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
rec = resp.get('event') or resp
print(json.dumps(rec, indent=2, ensure_ascii=False))
"
}

rc=0
RESPONSE="$(rt_call POST /v1/aspirations/evolution-append \
    --body-string "$BODY")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/aspirations/evolution-append \
                --body-string "$BODY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "evolution-log-append.sh";;
    *) exit $rc;;
esac
