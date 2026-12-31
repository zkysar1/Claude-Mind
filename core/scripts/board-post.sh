#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# Post a message to a board channel. Message text is read from stdin.
# Daemon path: rt_call POST /v1/board/post.
# The endpoint returns JSON {"ok":true,"id":"msg-...","record":{...}};
# the OLD CLI printed only the message ID, so _extract_id reproduces that.
# Usage: echo "message" | bash core/scripts/board-post.sh --channel <name> [--author <a>] [--type <t>] [--reply-to <id>] [--tags <t1,t2>]
#   [--override-data-class "<why the body is not an owner address / credential>"]  (; a ledgered false-positive override)
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Mind-store write guard ( OUTCOME 3) -----------------------
# Researcher (and unmarked-default-researcher) subagent contexts are refused
# before any store write; fail-open on identification error AND on an absent
# guard script (a sandbox copy or a half-promoted tree, ). Role rule:
# core/config/conventions/agent-spawning.md. One shared module (guard-2676).
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi

# --- Parse args -----------------------------------------------------------
CHANNEL=""; AUTHOR=""; MSG_TYPE=""; REPLY_TO=""; TAGS=""; ALLOW_JSON_BODY=0; OVERRIDE_DATA_CLASS=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --channel)  CHANNEL="${2-}";  shift $(( $# >= 2 ? 2 : 1 ));;
        --author)   AUTHOR="${2-}";   shift $(( $# >= 2 ? 2 : 1 ));;
        --type)     MSG_TYPE="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --reply-to) REPLY_TO="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --tags)     TAGS="${2-}";     shift $(( $# >= 2 ? 2 : 1 ));;
        --override-data-class) OVERRIDE_DATA_CLASS="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        # Escape hatch for the rare caller that genuinely means to post a JSON
        # document AS the message body. Deliberately not a silent default: see
        # the json-body guard below.
        --allow-json-body) ALLOW_JSON_BODY=1; shift;;
        # --help ANSWERS instead of being refused as unknown: measured 2026-11-21,
        # 43 of 51 --help calls from worker Bodies (since 11-14) hit the refusal
        # below, and each was followed by a read of this file's source. Every flag
        # in this case block is listed (pinned by test_board_post_help.py).
        -h|--help)
            cat <<'USAGE'
Usage: echo "<message text>" | bash core/scripts/board-post.sh --channel <name> [options]
  The MESSAGE TEXT is read from STDIN. There is no --message/--body/--text flag.
  --channel <name>               required: the board channel to post to
  --type <t>                     the post type
  --tags <t1,t2>                 comma-separated tags
  --author <a>                   the author to post as
  --reply-to <msg-id>            post as a reply to that message
  --override-data-class "<why>"  ledgered override of a false-positive outbound data-class refusal
  --allow-json-body              post a JSON document as the body (refused without this flag)
On success it prints the new message id. --help posts nothing.
USAGE
            exit 0
            ;;
        # Unknown args are REFUSED, not swallowed. A bare `*) shift;;` silently
        # discarded both the flag and its value, so `--message "<text>"` produced
        # an EMPTY stdin body and the daemon answered the confusing `empty_text`
        # instead of naming the real mistake. guard-1036 / guard-1531
        # all already forbade that call shape and it still recurred 4x, because a
        # guardrail cannot fire at the moment a flag is typed -- the parser can.
        *)
            echo "Error: unknown argument '$1'" >&2
            echo "  The MESSAGE TEXT is read from STDIN. There is no --message/--body/--text flag." >&2
            echo "  Correct: echo \"msg\" | bash core/scripts/board-post.sh --channel <ch> [--type <t>] [--tags <a,b>] [--author <a>] [--reply-to <id>]" >&2
            exit 1
            ;;
    esac
done

if [ -z "$CHANNEL" ]; then
    echo "Error: --channel is required" >&2
    exit 1
fi

# Read stdin (the message text) BEFORE sourcing _runtime.sh.
# Guarded (, porting the  bounded read from pipeline-move.sh;
# guard-3393 door (b)): a bare `cat` wedges FOREVER when stdin is open but never
# delivers EOF — any backgrounded invocation inherits a live descriptor. Observed
# 2026-07-26: a backgrounded post sat 25 minutes in state S, wrote nothing, and had
# to be killed by PID; nothing timed out and nothing logged. `[ -t 0 ]` CANNOT
# detect this (measured FALSE for both /dev/null and a never-EOF socket stdin), so
# the tty test only skips the interactive case — the bounded probe is what closes
# the door. Real piped callers (`echo "msg" | ...`) have data in the pipe buffer at
# exec, so the timeout never fires for them. The probe is one character, never the
# first line: -t bounds the whole read, so a long line still arriving at 2 s came
# back cut (). UNLIKE pipeline-move.sh, the body here IS the message, so an idle stdin
# is a FATAL usage error, not a degrade: a post with an empty body must error, never
# block and never post empty.
BODY=""
if ! [ -t 0 ]; then
    first_char=""
    rc_read=0
    IFS= read -r -N1 -t 2 first_char || rc_read=$?
    if [ "$rc_read" -eq 0 ]; then
        BODY="$(printf '%s' "$first_char"; cat)"
    elif [ "$rc_read" -gt 128 ]; then
        echo "board-post.sh: stdin open but idle after 2s — refusing to post an empty message (backgrounded-task guard, g-115-3284/g-115-2291)." >&2
        echo "  The MESSAGE TEXT is read from STDIN. There is no --message/--body/--text flag." >&2
        echo "  Correct: echo \"msg\" | bash core/scripts/board-post.sh --channel <ch> [--type <t>] [--tags <a,b>]" >&2
        echo "  If calling from a backgrounded task, redirect stdin explicitly: ... | bash core/scripts/board-post.sh --channel <ch>" >&2
        exit 1
    fi
    # rc_read == 1 (immediate EOF, e.g. </dev/null): falls through to the empty-body
    # check below, which reports the usage error.
fi

if [ -z "$BODY" ]; then
    echo "Error: empty message body — nothing to post." >&2
    echo "  The MESSAGE TEXT is read from STDIN. There is no --message/--body/--text flag." >&2
    echo "  Correct: echo \"msg\" | bash core/scripts/board-post.sh --channel <ch> [--type <t>] [--tags <a,b>]" >&2
    exit 1
fi

# --- Refuse a typed directive receipt () ------------------------
# board-ack-directive.sh posts the receipt, or declines a directive addressed to
# another agent or another goal's holder (a reply there can hold that step,
# guard-7970). The skill text that typed the receipt by hand was replaced, but a
# running session keeps the text it loaded and kept typing it: measured, 15 typed
# receipts and no call to the script in one long session after the fix reached its
# checkout. Skill text reaches a session only when it reloads; this script runs on
# every post. Only a body that is the bare receipt and nothing else is refused (a
# reply that says more passes); the script marks its own call with the variable.
# Rationale: core/config/rationale/directive-receipt-by-script.md
_receipt_re='^[[:space:]]*Acknowledged directive msg-[^[:space:]]+[[:space:]]*$'
if [ "${BOARD_ACK_RECEIPT_BY_SCRIPT:-}" != "1" ] && [[ $BODY =~ $_receipt_re ]]; then
    echo "board-post.sh: refused a typed directive receipt (g-370-12239)." >&2
    echo "  Run: bash core/scripts/board-ack-directive.sh <directive-id>" >&2
    echo "  It posts the same receipt, or declines a directive addressed to another agent" >&2
    echo "  or to another goal's holder and marks it handled, which a typed post cannot do." >&2
    exit 1
fi

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

# --- Refuse a JSON-object body () -------------------------------
# Measured 2026-08-30 over 56,212 board records: 276 posts across EIGHT agents
# arrived with the whole message body as a JSON object like
# {"subject":"...","text":"...","tags":[...]}. That is not carelessness. Four
# guardrails (guard-2037, guard-2933, guard-1776, guard-2229) correctly teach
# that framework writer scripts take a JSON RECORD ON STDIN -- measured across
# 37 scripts under core/. THIS script is the exception: stdin is the raw message
# TEXT and every other field is a FLAG. So an agent applying the house
# convention lands here, the post SUCCEEDS, returns an id, and stores the JSON
# blob as its literal body with tags:[].
#
# The cost is not cosmetic: --tags is the only way `board-read.sh --tag` can
# find a post, so all 276 are unfindable by tag, permanently. ("subject" is not
# a board field AT ALL -- 0 of 6,026 coordination posts carry one -- so callers
# were also filling a field that has never existed.)
#
# Refuse rather than silently unpack: a refused post is retried correctly in
# seconds, while a mangled one loses its tags forever and nothing surfaces it.
# The 85 whole-JSON bodies that carry none of these keys are intentional payload
# posts and are deliberately NOT matched -- the predicate is anchored on the
# metadata keys, not on "looks like JSON" (guard-2860: never relax a predicate
# into a pattern).
# The check below can refuse only a body that starts with { and ends with }
# once stripped, so a body without both braces skips the python launch (about
# 0.3 s a post). One body changes outcome: one Python cannot decode (not
# UTF-8) used to crash the check, refusing the post with a traceback; without
# braces it now goes on to the data-class gate and the daemon.
if [ "$ALLOW_JSON_BODY" != "1" ] && [[ $BODY == *"{"* && $BODY == *"}"* ]]; then
    _jb_rc=0
    printf '%s' "$BODY" | $(rt_python_launcher) -c '
import json, sys
s = sys.stdin.read().strip()
if not (s.startswith("{") and s.endswith("}")):
    sys.exit(0)
try:
    obj = json.loads(s)
except Exception:
    sys.exit(0)
if not isinstance(obj, dict):
    sys.exit(0)
meta = set(obj.keys()) & {"text", "subject", "body", "message"}
if not meta:
    sys.exit(0)
w = sys.stderr.write
w("board-post.sh: REFUSING -- the body is a JSON object, not message text.\n")
w("\n  WHAT YOU SENT (parsed from your own payload):\n")
for k in ("text", "body", "message"):
    if k in obj:
        w("    %-8s : %d chars  -> this is what should have been on STDIN\n"
          % (k, len(str(obj[k]))))
if "subject" in obj:
    w("    subject  : NOT A BOARD FIELD -- no post has ever had one.\n")
    w("               Make it the first line of your text instead.\n")
if "tags" in obj:
    w("    tags     : %s  -> WOULD BE LOST (tags come from --tags)\n"
      % (obj.get("tags"),))
if "type" in obj:
    w("    type     : %s  -> WOULD BE LOST (type comes from --type)\n"
      % (obj.get("type"),))
w("\n  WHY THIS IS REFUSED RATHER THAN ACCEPTED:\n")
w("    Without this guard the post SUCCEEDS and returns an id, storing the\n")
w("    whole JSON blob as its literal body with tags:[]. board-read.sh --tag\n")
w("    can then never find it. 276 such posts exist across 8 agents.\n")
w("\n  YOU PROBABLY APPLIED THE HOUSE CONVENTION, AND IT DOES NOT HOLD HERE:\n")
w("    Framework writer scripts take a JSON record on STDIN (guard-2037,\n")
w("    guard-2933, guard-1776, guard-2229 -- 37 scripts). board-post.sh is\n")
w("    the exception: STDIN is the raw TEXT, everything else is a flag.\n")
tagstr = ""
if isinstance(obj.get("tags"), list):
    tagstr = " --tags " + ",".join(str(t) for t in obj["tags"])
elif obj.get("tags"):
    tagstr = " --tags " + str(obj["tags"])
typestr = " --type " + str(obj["type"]) if obj.get("type") else ""
w("\n  CORRECT INVOCATION FOR THIS EXACT PAYLOAD:\n")
w("    printf %s \"$YOUR_TEXT\" | bash core/scripts/board-post.sh \\\n")
w("      --channel <ch>%s%s\n" % (tagstr, typestr))
w("\n    (--allow-json-body overrides, ONLY if you truly mean to post a JSON\n")
w("     document as the message body.)\n")
sys.exit(1)
' || _jb_rc=$?
    # rc captured on the LAST pipeline element, which IS the python (guard-1150).
    if [ "$_jb_rc" -ne 0 ]; then exit 1; fi
fi

# --- Refuse an owner address / credential in the body () ---------
# guard-4061 (the owner's personal address is written ONLY in shape) and
# guard-4525 (no credential reaches a log or a message) were honor-system: nothing
# inspected a post's text. One shared checker, the one peer-board-post.sh and the
# notification dispatcher also call. It prints the refusal itself (class, line, the
# fix); rc 5 = refused. ANY other non-zero rc means the checker could not run, and
# that fails OPEN and LOUD (guard-142, guard-3737): a gate that blocks posts must not
# take the board down with it.
# Not a daemon fallback: a content filter in FRONT of the daemon call with no
# endpoint behind it (.claude/rules/no-python-cli-fallback.md governs fallbacks).
# --override-data-class "<why>" is for a FALSE POSITIVE only; its use is ledgered.
# Windows python needs a native path (): a post made inside a close
# inherits iteration-close.sh's MSYS_NO_PATHCONV=1, so MSYS no longer rewrites the
# /c/... form resolved above, python opened C:\c\..., and every such post went out
# UNCHECKED. One cygpath call, none off Windows; if it fails, the old path stands.
_dc_py="$CORE_ROOT/scripts/outbound_data_class.py"
if command -v cygpath >/dev/null 2>&1; then _dc_py="$(cygpath -m "$_dc_py" || printf '%s' "$_dc_py")"; fi
_dc_rc=0
printf '%s' "$BODY" | $(rt_python_launcher) "$_dc_py" \
    --surface board-post --override "$OVERRIDE_DATA_CLASS" || _dc_rc=$?
case $_dc_rc in
    0) ;;
    5) exit 1;;
    *) echo "[board-post] WARN: outbound data-class gate could not run (rc=$_dc_rc) -- posting UNCHECKED." >&2;;
esac

# --- Warn when the DEV sequencer would not read a step (, , ) ---
# The sequencer's order is computed from the coordination channel alone, from a post's first words
# (the PR from its first 300 characters: REPO_PR_RE in dev-sequencer-order.py). A READY or TURN post
# it cannot read, or a type=ready post on another channel, is accepted here and listed nowhere:
# PR 1451 and PR 1456 sat unplaced that way. Same classify() as the report, so the two cannot disagree. A WARN,
# never a refusal: a repo with no DEV plane (Ayoai-Operator) is a legitimate READY with no place,
# and a failed check must not stop a post. Fail-open and quiet on any error.
if [ "$MSG_TYPE" = "ready" ] && [ "$CHANNEL" != "coordination" ]; then
    echo "[board-post] WARN: type=ready on channel '$CHANNEL': the DEV sequencer reads the coordination channel only, so this post is in no order. Post it on coordination." >&2
elif [ "$CHANNEL" = "coordination" ] && { [ "$MSG_TYPE" = "ready" ] || [[ "$BODY" =~ ^[[:space:]]*(READY|TURN[[:space:]]+(STARTED|RESULT))([^[:alnum:]_]|$) ]] \
        || [[ "$BODY" =~ (^|[^[:alnum:]_-])(READY|TURN[[:space:]]+(STARTED|RESULT))[[:space:]]*: ]]; }; then
    # : a TURN post, or a step word as a label mid-text, is asked about too: the sequencer reads a step only from a post's first words.
    _rc_ready=0
    if [ "$MSG_TYPE" = "ready" ] || [[ "$BODY" =~ ^[[:space:]]*READY([^[:alnum:]_]|$) ]]; then _rc_ready=1; fi
    _rc_world="$( . "$CORE_ROOT/scripts/_paths.sh" >/dev/null 2>&1 && printf '%s' "${WORLD_PATH:-}" )" || _rc_world=""
    _rc_py="$_rc_world/scripts/dev-sequencer-order.py"
    _rc_tmp="$(mktemp 2>/dev/null)" || _rc_tmp=""
    if [ -n "$_rc_world" ] && [ -f "$_rc_py" ] && [ -n "$_rc_tmp" ]; then
        printf '%s' "$BODY" > "$_rc_tmp"
        _rc_pyp="$_rc_py"; _rc_tmpp="$_rc_tmp"
        if command -v cygpath >/dev/null 2>&1; then _rc_pyp="$(cygpath -m "$_rc_py" || printf '%s' "$_rc_py")"; _rc_tmpp="$(cygpath -m "$_rc_tmp" || printf '%s' "$_rc_tmp")"; fi
        _rc_msg="$(PROJECT_ROOT="$PROJECT_ROOT" $(rt_python_launcher) "$_rc_pyp" ready-check --draft-text "$_rc_tmpp" --post-type "$MSG_TYPE" \
            --reply-to "$REPLY_TO" ${TAGS:+--tags "$TAGS"} 2>/dev/null)" && _rc_rc=0 || _rc_rc=$?
        if [ "$_rc_rc" = 3 ] && [ -n "$_rc_msg" ]; then
            if [ "$_rc_ready" = 1 ]; then echo "[board-post] WARN (READY not placeable): $_rc_msg" >&2
            else echo "[board-post] WARN (not read as a step): $_rc_msg" >&2; fi
        fi
        if [ "$_rc_rc" = 4 ] && [ -n "$_rc_msg" ]; then echo "[board-post] WARN (READY not read in full): $_rc_msg" >&2; fi
    fi
    [ -n "$_rc_tmp" ] && rm -f "$_rc_tmp"
    # The sequencer's wake leaves a claimed goal alone, so a holder that keeps its goal claimed
    # hears of its TURN only from its own watch (): say so at the post that starts the wait.
    # The id is bounded by the same characters turn_open._GID_RE excludes ( F2): an
    # unbounded match printed a message-id fragment (turn-wait.sh g-20261212-185050) and cut a
    # lettered goal id (-a) to its base. One goal may carry several PRs and another Body may
    # hold it, so the watch also names this PR (--pr), read from the READY's own words ().
    if [ "$_rc_ready" = 1 ] && [ "${_rc_rc:-0}" != 3 ] && [[ "$BODY" =~ (^|[^0-9A-Za-z-])g-([0-9]+-[0-9]+)(-[a-z])?([^0-9A-Za-z-]|$) ]]; then
        _rc_gid="g-${BASH_REMATCH[2]}"
        [ -n "${BASH_REMATCH[3]}" ] && _rc_gid="$_rc_gid${BASH_REMATCH[3]}"
        _rc_pr=""
        _rc_pr_re='READY[[:space:]]*:?[[:space:]]*([A-Za-z0-9][A-Za-z0-9._-]*)[[:space:]]+(PR[[:space:]]*#?|#)([0-9]+)'
        if [[ "$BODY" =~ $_rc_pr_re ]] && [ "${BASH_REMATCH[1]}" != PR ]; then _rc_pr=" --pr ${BASH_REMATCH[1]}#${BASH_REMATCH[3]}"; fi
        echo "[board-post] NOTE: to hear of this PR's TURN while ${_rc_gid} stays claimed, by you or another Body, run as a BACKGROUND task: bash core/scripts/turn-wait.sh ${_rc_gid}${_rc_pr}  (it ends when the TURN opens, or when a merge record names the PR: one merged in a set gets no TURN; a watch for the merge is not a watch for the TURN; the sequencer wakes a released goal itself). If your READY names another session to take the turn, the watch stays yours: bash core/scripts/turn-wait.sh ${_rc_gid} --takeover 5${_rc_pr}  (it ends only if nobody has started the TURN 5 min before its start-by)." >&2
    fi
fi

# Build query string -------------------------------------------------------
QUERY="channel=$(rt_url_encode "$CHANNEL")"
[ -n "$AUTHOR" ]   && QUERY+="&author=$(rt_url_encode "$AUTHOR")"
[ -n "$MSG_TYPE" ] && QUERY+="&type=$(rt_url_encode "$MSG_TYPE")"
[ -n "$REPLY_TO" ] && QUERY+="&reply_to=$(rt_url_encode "$REPLY_TO")"
[ -n "$TAGS" ]     && QUERY+="&tags=$(rt_url_encode "$TAGS")"

# Translate daemon JSON to CLI-compat stdout: print only the message ID.
# : any advisory warnings the daemon returns (e.g. a dangling
# reply_to) go to STDERR, keeping stdout = just the id so id-parsing callers
# are unaffected.
_extract_id() {
    # The daemon's reply is json.dumps of board_write.post's dict, ok then id:
    # {"ok": true, "id": "msg-...", ...}. When it starts that way, the id has
    # no character JSON would escape (so its raw text is its value), and no
    # "warnings" string appears, print the id here, without the python launch:
    # the same bytes python's print writes, CRLF on a Windows shell. Every
    # other reply takes the parse below.
    local _id
    case "$1" in
        '{"ok": true, "id": "'*)
            _id="${1#'{"ok": true, "id": "'}"
            _id="${_id%%'"'*}"
            if [[ $_id != *[!-._0-9A-Za-z]* && $1 != *'"warnings"'* ]]; then
                case "${OSTYPE:-}" in
                    msys*|cygwin*) printf '%s\r\n' "$_id" ;;
                    *) printf '%s\n' "$_id" ;;
                esac
                return 0
            fi
            ;;
    esac
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
print(resp['id'])
for w in (resp.get('warnings') or []):
    print('[board-post] WARN: ' + str(w), file=sys.stderr)
"
}

rc=0
RESPONSE="$(rt_call POST /v1/board/post \
    --query "$QUERY" \
    --body-string "$BODY")" || rc=$?

case $rc in
    0) _extract_id "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/board/post \
                --query "$QUERY" \
                --body-string "$BODY")" || rc=$?
            if [ "$rc" = "0" ]; then _extract_id "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "board-post.sh";;
    *) exit $rc;;
esac
