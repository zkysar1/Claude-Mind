#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- runs on the SessionStart critical path. Keep it local: no
# daemon hop, no MCP, no remote service, no network. Its inputs are the
# SessionStart payload, three small local reads and the verdict the staleness
# check already printed.
#
# assistant-resume.sh — the SessionStart component for a session that is NOT the
# loop and whose context CONTINUES across a compact or a resume ().
#
# WHY THIS EXISTS
# ---------------
# core/config/modes/assistant.md syncs the clone once, on the FIRST read of the
# mode file in a session. A session whose context continues (autocompact,
# --resume) never reads it again, and both things that could catch the gap stand
# down: local-backend-staleness-check.sh is warn-only by contract, and
# postcompact-restore.sh skips every non-runner. Measured 2026-09-28 on a
# production assistant session: about 11 hours across an autocompact, the resume
# hook printed "75 commit(s) BEHIND", nothing acted on it, and the push met a
# 3-file true content conflict against a peer's 5 commits on the same module.
#
# WHAT IT DOES
# ------------
# When the staleness verdict says BEHIND, it prints an imperative the agent must
# act on before its next edit: run iteration-push.sh --no-push. It does not merge
# anything itself (a merge is not something to start from a hook while the user's
# edits sit in the tree) and it measures nothing: the verdict is the staleness
# check's own stdout, handed in by the orchestrator in
# ASSISTANT_RESUME_STALENESS_OUT, so the warning and the imperative cannot
# disagree and there is no second fetch.
#
# GATES (all must hold; every miss is a SILENT exit 0)
#   source is compact or resume   a startup or a clear starts a context that
#                                 re-reads the mode file, which syncs
#   the SID is bound to an agent  an unbound session has nothing to sync
#   the agent is not RUNNING      a running loop integrates every iteration, and an
#                                 observer must not race it (assistant.md,
#                                 guard-135 / guard-340)
#   the effective mode is assistant   reader writes nothing, autonomous is the loop
#
# CONTRACT: stdout only, exit 0 always, FAIL OPEN, writes nothing of its own (the
# sourced _platform.sh keeps its detection memo, which every started tree has). In
# particular it never touches running-session-id / latest-session-id (runner-owned,
# guard-340).
#
# ONE COMPONENT FOR THIS TRIGGER POINT:  wants a light re-prime at the
# same moment (an assistant resuming from compaction). Add it here as a second
# step behind these gates; do not fork a second hook.

set -uo pipefail

# _paths.sh + _platform.sh both, so CORE_ROOT is in the form native python can open
# on Windows (same preamble as postcompact-restore.sh).
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" || exit 0
source "$CORE_ROOT/scripts/_platform.sh" || exit 0

# The stdin read is BOUNDED (the  shape): the orchestrator pipes a
# finite payload, but a hand-run under the Bash tool can inherit a never-EOF
# stdin, and an unbounded json.load wedged a sibling hook for 46 hours.
_FIELDS=$(python3 -c '
import json, os, sys, threading
try:
    t_s = float(os.environ.get("ASSISTANT_RESUME_STDIN_TIMEOUT_S", "10"))
except Exception:
    t_s = 10.0
box = {}
def _reader():
    try:
        box["data"] = sys.stdin.read()
    except Exception:
        box["data"] = ""
t = threading.Thread(target=_reader, daemon=True)
t.start()
t.join(t_s)
if "data" not in box:
    sys.stderr.write("[assistant-resume] stdin did not reach EOF within %gs -- no payload was piped in, so NOTHING WAS CHECKED. Pipe the SessionStart payload (JSON with source and session_id) into this script.\n" % t_s)
    sys.exit(3)
try:
    d = json.loads(box["data"])
    print(d.get("source", ""))
    print(d.get("session_id", ""))
except Exception:
    pass
') || exit 0
{ IFS= read -r SOURCE; IFS= read -r SID; } <<<"$_FIELDS"
SOURCE="${SOURCE%$'\r'}"
SID="${SID%$'\r'}"

case "$SOURCE" in compact|resume) ;; *) exit 0 ;; esac
if [ -z "$SID" ]; then
    echo "[assistant-resume] no session_id on stdin -- nothing to check" >&2
    exit 0
fi

# stderr stays OPEN on these three reads: a reader that fails must be visible to a
# hand-run or a hook debug log, not turned into a quiet "nothing to say" (rb-8477).
AGENT=$(python3 "$CORE_ROOT/scripts/_resolve_agent_from_sid.py" "$SID" || echo "")
[ -n "$AGENT" ] || exit 0

STATE=$(MIND_AGENT="$AGENT" bash "$CORE_ROOT/scripts/session-state-get.sh") || exit 0
[ "$STATE" = "RUNNING" ] && exit 0
MODE=$(MIND_AGENT="$AGENT" MIND_SID="$SID" bash "$CORE_ROOT/scripts/session-mode-get.sh") || exit 0
[ "$MODE" = "assistant" ] || exit 0

# ─── Step 1: re-sync imperative () ───────────────────────────────
# Keyed on the staleness check's BEHIND line ("... N commit(s) BEHIND <upstream>"),
# which an own-cloud box prints too once its framework code is hours old. The NOT
# MEASURED and ANOTHER MACHINE lines do not contain it, so each leaves this step silent.
case "${ASSISTANT_RESUME_STALENESS_OUT:-}" in
    *"commit(s) BEHIND"*) ;;
    *) exit 0 ;;
esac

echo "═══ RE-SYNC REQUIRED BEFORE YOUR NEXT EDIT (assistant session, SessionStart source: ${SOURCE}) ═══"
echo "The STALENESS warning above says this clone is BEHIND its upstream. Your context"
echo "continued across this ${SOURCE}, so the Session-Start Sync in core/config/modes/assistant.md will not"
echo "run again by itself. BEFORE you Edit, Write or commit anything, run:"
echo "    (cd \"${PROJECT_ROOT}\" && bash core/scripts/iteration-push.sh --no-push)"
echo "It merges origin in without publishing and self-heals store churn. Do NOT use git pull --ff-only"
echo "(a dirty store tree refuses it) and never rebase (guard-1863). If it reports a conflict, a deferred"
echo "merge or an ESCALATION, tell the user what it printed: do not resolve it by hand and do not keep"
echo "editing a stale tree. Already up to date? Proceed."
echo "════════════════════════════════════════════════════════════════════════════════════════"

exit 0
