#!/usr/bin/env bash
# graceful-stop-teardown.sh — aspirations-graceful-stop D4.5 to D6.8 in one call.
#
# The teardown between the D4 consolidation and the D7 mode flip, run in the
# skill's order. Every step is fail-open, exactly as it was as separate skill
# calls: a step that fails prints why and the next one still runs, and the
# script exits 0 so the D7 chain that follows is never broken. The model keeps
# D1 to D4.1 and D7 to D7.1 (state and mode writes, consolidation, the farewell).
#
# Usage: graceful-stop-teardown.sh --agent <name>
#   rc 0 always once it ran; rc 2 on a usage error, or when the agent is still
#   RUNNING (D1 sets IDLE first; this teardown deletes the loop's session files).
#
# Each step keeps its D-label so the rationale files and other callers that
# cite them (worker_execute.py, stop-closeout.py) still point at the right step.
set -uo pipefail
GST_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)

AGENT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --agent) [ $# -ge 2 ] || { echo "usage: graceful-stop-teardown.sh --agent <name>" >&2; exit 2; }
                 AGENT="$2"; shift 2 ;;
        *) echo "graceful-stop-teardown: unknown argument: $1" >&2
           echo "usage: graceful-stop-teardown.sh --agent <name>" >&2; exit 2 ;;
    esac
done
[ -n "$AGENT" ] || { echo "usage: graceful-stop-teardown.sh --agent <name>" >&2; exit 2; }

source "$GST_HOME/_paths.sh"
cd "$PROJECT_ROOT" || { echo "graceful-stop-teardown: cannot cd to PROJECT_ROOT" >&2; exit 2; }
# The explicit agent on every call (graceful-stop-agent-prefix.md): never the binding.
export MIND_AGENT="$AGENT"
source "$GST_HOME/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
SESS="$(agent_dir "$AGENT")/session"

STATE="$(bash "$GST_HOME/session-state-get.sh" 2>/dev/null | tr -d '\r\n')"
if [ "$STATE" = "RUNNING" ]; then
    echo "graceful-stop-teardown: $AGENT is still RUNNING; run D1 (set IDLE) first" >&2
    exit 2
fi
SID="$(cat "$SESS/latest-session-id" 2>/dev/null | tr -d '\r\n')"

# D4.5: clear session identity (session_id, session_start). wm-reset inside
# consolidate keeps them across autocompact because the session continues there;
# /stop is the one place the session ends. See wm.py SESSION_IDENTITY_FIELDS.
bash "$GST_HOME/wm-clear-identity.sh" || echo "[stop-teardown] D4.5 wm-clear-identity rc=$?" >&2

# D5: clear loop_state.
echo 'null' | bash "$GST_HOME/wm-set.sh" loop_state || echo "[stop-teardown] D5 loop_state clear rc=$?" >&2

# D5.5 RETIRED: the watchdog is a probe, not a daemon; D6 clears its state. No kill.

# D6: runner-session files only, NOT the SID binding (D7.1 deletes that, so D7's
# mode set still runs as this agent). loop-active and stop-loop ARE cleaned here:
# deleting running-session-id makes stop-hook.sh exit at Gate 0, so its Gate 2
# clear never runs on the happy path. /start's sweep stays as the crash backstop.
rm -f "$SESS/running-session-id" "$SESS/aspirations-compact.json" "$SESS/context-budget.json" \
      "$SESS/context-reads.txt" "$SESS/background-jobs.yaml" "$SESS/compact-pending" \
      "$SESS/iteration-checkpoint.json" "$SESS/loop-active" "$SESS/stop-loop"

if [ -n "$SID" ]; then
    # D6.5: per-session summary into the bound session dir. Best-effort.
    bash "$GST_HOME/session-summary-write.sh" --sid "$SID" --agent "$AGENT" --reason graceful-stop >/dev/null || true
    # D6.55 (): close THIS Body's carrier.
    # WHY: core/config/rationale/reducer-carrier-graceful-close.md
    $PYLAUNCH "$GST_HOME/body-manifest.py" close-body-late --sid "$SID" --agent "$AGENT" --graceful >/dev/null 2>&1 || true
    # D6.6: finalize the durable telemetry record (status=completed,
    # ended_reason=graceful-stop) under world/, carried by the D6.7 flush. A
    # library call, not a daemon endpoint: it must work with the daemon dead.
    # guard-165: values pass through env vars, never into the python source.
    TSID="$SID" TAGENT="$AGENT" TMODE="$(cat "$SESS/stop-target-mode" 2>/dev/null | tr -d '\r\n')" \
        $PYLAUNCH -c 'import os,sys; sys.path.insert(0,"core/scripts"); from _session_telemetry import write_close; write_close(sid=os.environ["TSID"], agent=os.environ["TAGENT"], status="completed", ended_reason="graceful-stop", mode_at_end=(os.environ.get("TMODE") or None))' >/dev/null 2>&1 || true
fi

# D6.62 (): commit BEFORE D6.65's push, else D4's git-tracked writes
# sit uncommitted. All four flags are required (rb-9907). A commit failure never
# aborts a stop, so the git-status line, not the rc, is the check.
bash "$GST_HOME/iteration-commit.sh" --goal-id graceful-stop --title "Maintain: graceful-stop consolidation artifacts" --outcome deep --type chore --repo "$PROJECT_ROOT" || true
D=$(git status --porcelain | wc -l | tr -d ' ')
if [ "$D" -eq 0 ]; then
    echo "[stop-commit] tree clean after D6.62"
else
    echo "[stop-commit] WARN: $D file(s) still uncommitted after D6.62 — session writes may be stranded (rb-9907)" >&2
    git status --porcelain | head -10
fi

# D6.65 (): push every unpushed commit now, batch limits at zero; no
# later iteration will. BEFORE the D6.7 flush (its merge rewrites tracked agent
# files). No --strict. WHY: core/config/rationale/graceful-stop-session-teardown.md
bash "$GST_HOME/iteration-push.sh" --min-commits 0 --max-age-min 0 --fetch-interval-min 0 || true

# D6.7 + D6.8 (flush -> verify -> release HARD GATE, design §6, ).
# D6.7 FLUSH: push this machine's governed writes (the full owned set) to the
# store now, so a machine move right after a clean stop strands nothing; retry
# once. A no-op on the local backend.
# D6.8 RELEASE: the RUNNING -> IDLE release of the cross-machine session lock,
# ONLY after a verified-clean flush: a failed flush plus a release would let the
# next machine pull a partial agent dir. On a failed flush the claim stays
# RUNNING and expires via stale-lock-break while the daemon's sweep retries.
bash "$GST_HOME/owncloud-flush.sh"; frc=$?
if [ "$frc" -ne 0 ]; then
    echo "[stop-flush] D6.7 flush rc=$frc — retrying once before the release decision" >&2
    bash "$GST_HOME/owncloud-flush.sh"; frc=$?
fi
if [ "$frc" -eq 0 ]; then
    bash "$GST_HOME/runner-claim.sh" release --agent "$AGENT"; rrc=$?
    if [ "$rrc" -eq 5 ]; then
        # released=False (): not confirmed RUNNING -> IDLE. A wedged daemon
        # strands a RUNNING self-claim (); /start self-heals it, but say so
        # loudly and leave a durable note for the operator.
        echo "[runner-claim] WARN: DDB release UNCONFIRMED (released=False) — claim may be stranded RUNNING if the daemon was wedged. Next /start reclaims a genuinely-stale claim automatically; verify runner-state if this stop was expected to release a LIVE claim. Proceeding with stop." >&2
        echo "$(date +%Y-%m-%dT%H:%M:%S) g-328-31: /stop DDB runner-claim release UNCONFIRMED (released=False) — DDB claim not confirmed IDLE. Next /start reclaims a stale self-claim (acquire-before-heartbeat); if a LIVE claim was expected to release, verify DDB runner-state before restart." >> "$SESS/runner-release-warning"
    elif [ "$rrc" -ne 0 ]; then
        echo "[runner-claim] WARN: release rc=$rrc nonzero — claim expires via stale-lock-break (~OWNERSHIP_STALE_SECONDS); proceeding with stop" >&2
    fi
else
    echo "[stop-flush] WARN: flush FAILED twice (rc=$frc) — SKIPPING runner-claim release per design §6 (a failed-flush+release strands incomplete S3 state). Claim stays RUNNING, expires via stale-lock-break; daemon periodic sweep (120s) keeps retrying. Avoid a machine-move until S3 is confirmed current." >&2
fi
exit 0
