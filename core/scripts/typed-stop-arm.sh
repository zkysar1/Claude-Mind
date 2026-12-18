#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- runs on a vessel's OnSkillSelected path, where no mind_api daemon need be running. Keep local: never add MCP or remote-service indirection here, and call only scripts that are local too.
# typed-stop-arm.sh — arm the stop signal when a person's typed /stop reaches the mind ().
#
# The AUTHORIZED stop-signal writer for a typed /stop on a vessel (stop-signal-writers.md § 8). Zak-Code's
# OnSkillSelected hook is declared in .zakcode/settings.json, a file Claude Code never reads. The runtime runs it
# when a skill is selected, with the lifecycle payload on stdin, and AWAITS it before the skill's page is delivered:
#   {"hook_event_name": "OnSkillSelected", "session_id": "<the run's current session>", "cwd": "<workspace root>",
#    "data": {"skill": "stop", "query": "...", "source": "command" | "tool" | "harness"}}
# `source` is who selected the skill: "command" is a person's typed `/stop`, "tool" is the model's own `use_skill`.
# A served run's ending is a typed command: the platform queues `/stop <agent>` into the say inbox and the mind reads
# it as one. The /stop skill's first act, arming `stop-requested`, was an instruction the model had to elect to
# follow, and in the run read line by line it did not: its next action continued the work it was on. So the signal
# the relay and the stop hook act on never existed. This script does that act, before the model reads the page.
#
# The DECISION is typed_stop_arm.py (pure, fully branch-tested) and keys on a fact the model supplies no input to:
# who selected the skill. The model cannot arm a stop by choosing /stop, which is disable-model-invocation anyway.
# The typed command's own arguments are not in the payload, so a bare `/stop` (which the skill refuses) or one naming
# another agent cannot be told from the platform's ending line. The hook is therefore ADDRESSED: it arms only in a
# served process whose environment carries that ending line (ZAKCODE_RUN_STOP_MESSAGE="/stop <agent>"), and only for
# the agent it names. This wrapper owns only the WRITE, in the order every stop writer keeps: `stop-target-mode` FIRST
# ("assistant"), because graceful-stop D7 reads it with no fallback, then `stop-requested`, with the mode removed
# again when the signal cannot be set. A `--reader` flag is not seen here either; the skill rewrites the mode in its
# Step 1, before its idempotent guard, and chains the loop either way.
#
# EXIT CODE is always 0. The runtime ignores a hook's exit code and output, and this hook only observes. FAIL-OPEN
# EVERYWHERE: a hook that cannot decide arms nothing and never delays or breaks a turn; the typed /stop then runs
# exactly as it did before this hook existed. Every typed /stop leaves one line in session/typed-stop-arm.log
# (armed, or skipped and why), because a hook that stays silent is indistinguishable from one that never ran.
# Why a hook and not a firmer page, what it cannot do, and the measurement: core/config/rationale/typed-stop-arming.md
set -uo pipefail   # no -e: every path below ends in a deliberate exit 0

SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPTS/_python_launcher.sh"
rt_python_launcher_into PYLAUNCH || PYLAUNCH=python3

# One JSON line, or nothing: nothing means the event was not a typed /stop, or the decision could not be made.
# The payload on this script's stdin reaches the decision unread.
# Git Bash only: the ending line ("/stop <agent>") would reach a native python rewritten as a file path, so it is
# excluded from that rewrite; and print() ends its lines in CR there (guard-5779), so FIELDS drops them below.
VERDICT_JSON="$(MSYS2_ENV_CONV_EXCL=ZAKCODE_RUN_STOP_MESSAGE $PYLAUNCH "$SCRIPTS/typed_stop_arm.py" 2>/dev/null)" || exit 0
[ -n "$VERDICT_JSON" ] || exit 0

# verdict, reason, agent, sid, session_dir: one per line, so an empty field cannot shift the ones after it.
FIELDS="$(printf '%s' "$VERDICT_JSON" | $PYLAUNCH -c "import json,sys;d=json.load(sys.stdin);print(*(str(d.get(k) or '') for k in ('verdict','reason','agent','sid','session_dir')),sep=chr(10))" 2>/dev/null)" || exit 0
FIELDS="${FIELDS//$'\r'/}"
{ IFS= read -r verdict; IFS= read -r reason; IFS= read -r agent; IFS= read -r sid; IFS= read -r sdir; } <<< "$FIELDS"

_log() {   # $1 = what happened, $2 = why. Best effort: a log that cannot be written changes nothing.
    [ -n "${sdir:-}" ] && [ -d "$sdir" ] || return 0
    printf '%s typed-stop-arm %s reason=%s agent=%s sid=%s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%S)" "$1" "$2" "${agent:-}" "${sid:-}" \
        >> "$sdir/typed-stop-arm.log" 2>/dev/null || true
}

case "$verdict" in
    arm) ;;
    skip) _log skipped "$reason"; exit 0 ;;
    *) exit 0 ;;
esac

# The decision names an agent and its session dir whenever it says arm; hold if either is missing anyway, since
# a write under an unresolved dir would split stop-target-mode from the signal (reducer-self-fence F-001).
if [ -z "${agent:-}" ] || [ -z "${sdir:-}" ] || [ ! -d "$sdir" ]; then
    exit 0
fi

# Idempotent, and checked again here: another writer may have armed since the decision. Re-writing
# stop-target-mode under a stop in progress could race the /stop skill's own write.
if MIND_AGENT="$agent" bash "$SCRIPTS/session-signal-exists.sh" stop-requested >/dev/null 2>&1; then
    _log skipped already-armed
    exit 0
fi

# ORDER CRITICAL: graceful-stop D7 reads stop-target-mode with no fallback, so the file MUST exist before
# stop-requested is set. Do NOT reorder.
if ! printf 'assistant' > "$sdir/stop-target-mode" 2>/dev/null; then
    _log failed stop-target-mode-not-written
    exit 0
fi
if ! MIND_AGENT="$agent" bash "$SCRIPTS/session-signal-set.sh" stop-requested >/dev/null 2>&1; then
    rm -f "$sdir/stop-target-mode" 2>/dev/null || true
    _log failed stop-requested-not-set-mode-reverted
    exit 0
fi
_log armed "$reason"
exit 0
