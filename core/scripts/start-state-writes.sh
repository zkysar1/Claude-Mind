#!/usr/bin/env bash
# start-state-writes.sh -- the /start state writes as ONE atomic, read-back-verified
# script ().
#
# WHY: on 2026-12-04 (DEV env fc5a7cc4) an assistant-mode /start split the four
# state writes across three model turns — agent-mode landed 30s AFTER the first
# turn ended (the PROD 9a265019 signature, reproduced). A write the model must
# emit at step N is a write the model can end the turn at (rb-189 / guard-399:
# an LLM instruction without the bash path is worth nothing). This script performs
# the writes in order, reads each back, and fails LOUD on any mismatch, so the
# ceremony either lands whole in one call or the skill halts with the failing
# step named.
#
# The four writes, in /start order:
#   1. agent-mode      (all modes)          session-mode-set.sh
#   2. persona-active  (reader/assistant)   session-persona-set.sh
#   3. runner claim    (autonomous only)    triple-write + runner-claim.sh acquire
#   4. agent-state     (autonomous only)    RUNNING flip, LAST (rb-323/guard-403)
#
# The claim read-back is the three files under agents/<agent>/session/
# (running-session-id, latest-session-id, runner-token); `runner-claim.sh status`
# is deliberately NOT used for read-back — it is an asserting op that refuses on
# backends without a claim store, which would fail a clean acquire.
#
# Between acquire and the RUNNING flip the fail-open intermediate steps run
# (team-state clears, body-manifest reducer, checkpoint removal, loop-active
# clear, session_start seed, first heartbeat). Fail-open there is deliberate and
# pre-existing: a manifest or heartbeat write failure must never block the
# RUNNING transition. Their ORDERING is preserved exactly (heartbeat AFTER the
# acquire, BEFORE the flip).
#
# IRREDUCIBLY LOCAL — per-Bash-call latency budget; session-state critical path.
# The daemon endpoints (team-state-update, wm-set, runner-claim, heartbeat-tick)
# are the maximum allowed indirection; never add a remote hop here.
#
# Usage:
#   bash core/scripts/start-state-writes.sh --agent <name> --mode <mode> \
#        [--reducer-only] [--open] [--tidy]
#
#   --agent        required; the agent to write state for (also exported as
#                  MIND_AGENT for the child wrappers).
#   --mode         required; the target mode (reader|assistant|autonomous).
#                  Validation belongs to session-mode-set.sh.
#   --reducer-only forwarded to runner-claim-acquire-verdict.sh.
#   --open         BEFORE write 1 (the skill's IDLE Steps 0.4-0.5): start the
#                  daemon (mind-api-start.sh) so the writes below need no wrapper
#                  auto-spawn; for reader/assistant, the observer body manifest
#                  (--role observer; autonomous writes its reducer manifest after
#                  the acquire, below); the session-telemetry open record.
#   --tidy         AFTER the last write, only when every write landed (the skill's
#                  IDLE Steps 2.5-2.6): clear stop-requested then stop-loop, pull
#                  the continuity files (owncloud-pull.sh), and for reader/assistant
#                  seed the WM session_start slot (autonomous seeds it below).
#                  The clears stay /start's: only /start calls this script, and
#                  clearing is not one of the signal writes stop-signal-writers.md
#                  catalogs. A clear the live-stop guard REFUSES (rc 1) is printed.
#
#   Every --open / --tidy step is fail-open: it prints one `open: <step> ok` or
#   `tidy: <step> ok` line (stdout), or `... failed (rc=N, non-fatal)` (stderr),
#   and never changes the exit code. Without the two flags the script does
#   exactly what it did before them.
#
# TEST INJECTION: every child wrapper and read-back is resolved through
# $START_SCRIPTS_DIR when that variable is non-empty (falling back to this
# script's own directory). The test suite (core/scripts/tests/
# test_start_state_writes.py) points it at a stub dir so it pins the order and
# the loud-failure paths without touching the live agent store or the daemon.
# Production callers MUST NOT set it.
#
# Exit codes:
#   0   every performed write landed and every read-back matched
#   1   bad usage (missing/unknown arg, empty agent or mode)
#   2   write 1 FAILED — agent-mode (mode set or mode read-back mismatch)
#   3   write 2 FAILED — persona-active (set or read-back mismatch)
#   4   write 3 FAILED — runner claim (empty MIND_SID, token generation, or
#       triple-write/read-back mismatch). Message names RUNNER_TOKEN_GEN_FAILED
#       when Python could not generate a UUID (skill halt text preserved).
#   5   acquire verdict was halt (rc=2 — the acquire never reached the backend),
#       or an unrecognized verdict word (fail-safe: nothing confirmed).
#       NEVER write RUNNING after either.
#   10  acquire verdict join-as-worker — a live reducer runs on another machine;
#       the skill runs CW-pre..CW3 and does NOT continue here.
#   11  acquire verdict refuse (only with --reducer-only) — a peer holds the
#       live claim; the skill refuses the autonomous start.
#   6   write 4 FAILED — agent-state RUNNING (flip or read-back mismatch).
#   7   --mode is not the mode this session's newest /start asked for
#       (). Nothing was written; the message names the mode.
#
# Every failure prints `FAILED: <step> — <why>` to stderr before exiting.

set -uo pipefail

_RUNTIME_SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_DIR="$_RUNTIME_SELF"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"
cd "$PROJECT_ROOT"

# shellcheck source=/dev/null
source "$CORE_ROOT/scripts/_paths.sh"

# Child-wrapper resolution (test injection point; see header).
CALL_DIR="${START_SCRIPTS_DIR:-$SCRIPT_DIR}"
_cw() { bash "$CALL_DIR/$1" "${@:2}"; }

AGENT=""
MODE=""
REDUCER_ONLY=""
OPEN=""
TIDY=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --agent)        AGENT="${2-}";        shift $(( $# >= 2 ? 2 : 1 ));;
        --mode)         MODE="${2-}";         shift $(( $# >= 2 ? 2 : 1 ));;
        --reducer-only) REDUCER_ONLY="--reducer-only"; shift;;
        --open)         OPEN=1; shift;;
        --tidy)         TIDY=1; shift;;
        *) echo "[start-state-writes] unknown arg: $1" >&2; exit 1;;
    esac
done

if [ -z "$AGENT" ]; then echo "[start-state-writes] ERROR: --agent is required" >&2; exit 1; fi
if [ -z "$MODE" ];   then echo "[start-state-writes] ERROR: --mode is required" >&2; exit 1; fi

# The child wrappers (session-*.sh, team-state-update.sh, heartbeat-tick.sh,
# wm-set.sh) resolve the agent from MIND_AGENT. Export it for this process and
# its children; an explicit --agent wins over any ambient binding.
export MIND_AGENT="$AGENT"
SID="${MIND_SID:-}"
AGENT_STATE_DIR="$AGENT_DIR/session"

_fail() {  # _fail <code> <step> <why>
    echo "FAILED: $2 — $3" >&2
    exit "$1"
}

# ── the mode asked for decides () ─────────────────────────────────
# A served home's bare /start was finished with --mode reader: the Mind had read
# session-mode-get.sh, which says reader when NO mode file exists. Only a session
# whose transcript lies in this workspace is judged; one that is absent, unreadable
# or without a /start gives no verdict, and the start goes on (fail-open).
_TRANSCRIPT="$PROJECT_ROOT/.zakcode/transcripts/$SID.jsonl"
if [ -n "$SID" ] && [ -r "$_TRANSCRIPT" ]; then
    _PY=python3
    if source "$CORE_ROOT/scripts/_python_launcher.sh" 2>/dev/null; then
        _PY="$(rt_python_launcher)" || _PY=python3
    fi
    ASKED="$($_PY "$SCRIPT_DIR/start_unbound_hold.py" --asked-mode "$_TRANSCRIPT" "$AGENT" 2>/dev/null)" || ASKED=""
    if [ -n "$ASKED" ] && [ "$ASKED" != "$MODE" ]; then
        _fail 7 "mode" "this session's /start asked for '$ASKED', not '$MODE'. Nothing was written. Write the session binding again with --mode $ASKED, then run this script with --mode $ASKED. (session-mode-get.sh says reader when no mode is on disk; that is nobody's choice.)"
    fi
fi

_step() {  # _step <open|tidy> <step> <rc> — one fail-open status line
    if [ "$3" = 0 ]; then echo "[start-state-writes] $1: $2 ok"
    else echo "[start-state-writes] $1: $2 failed (rc=$3, non-fatal)" >&2; fi
}

# ── --tidy: the skill's Steps 2.5-2.6, after the last write (fail-open) ──────
_tidy() {
    [ -n "$TIDY" ] || return 0
    local rc
    rc=0; _cw session-signal-clear.sh stop-requested || rc=$?; _step tidy "clear stop-requested" "$rc"
    rc=0; _cw session-signal-clear.sh stop-loop || rc=$?; _step tidy "clear stop-loop" "$rc"
    rc=0; _cw owncloud-pull.sh --agent "$AGENT" || rc=$?; _step tidy "pull" "$rc"
    [ "$rc" = 0 ] || echo "[owncloud-pull] WARN: continuity pull returned non-zero — resuming from local state (may be stale on a just-moved machine; the periodic sweep reconciles next tick)" >&2
    case "$MODE" in
    reader|assistant)
        rc=0; date +%Y-%m-%dT%H:%M:%S | _cw wm-set.sh session_start || rc=$?; _step tidy "session_start seed" "$rc"
        ;;
    esac
}

# ── --open: the skill's Steps 0.4-0.5, before write 1 (fail-open) ────────────
if [ -n "$OPEN" ]; then
    rc=0; _cw mind-api-start.sh || rc=$?; _step open "daemon" "$rc"
    case "$MODE" in
    reader|assistant)
        # Observer-class Body (FORK-BODY Phase 1B, ): never forks, INERT
        # for routing. Autonomous is skipped here on purpose: its reducer manifest
        # is written after the acquire, where running-session-id is fresh.
        rc=0; _cw body-manifest.sh write --sid "$SID" --agent "$AGENT" --role observer >/dev/null || rc=$?
        _step open "observer body-manifest" "$rc"
        ;;
    esac
    PYLAUNCH=python3
    if source "$CORE_ROOT/scripts/_python_launcher.sh" 2>/dev/null; then
        PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
    fi
    # _session_telemetry is imported from $CALL_DIR, so the test stub dir can
    # stand in for it (see TEST INJECTION above).
    rc=0
    TDIR="$CALL_DIR" TSID="$SID" TAGENT="$AGENT" TMODE="$MODE" $PYLAUNCH -c 'import os,sys; sys.path.insert(0,os.environ["TDIR"]); from _session_telemetry import write_open; write_open(sid=os.environ["TSID"], agent=os.environ["TAGENT"], mode=os.environ["TMODE"], started_by="claude-code")' >/dev/null 2>&1 || rc=$?
    _step open "telemetry" "$rc"
fi

# ── write 1: agent-mode (all modes) ──────────────────────────────────────────
_cw session-mode-set.sh "$MODE" \
    || _fail 2 "agent-mode" "session-mode-set.sh exited non-zero"
got="$(_cw session-mode-get.sh)"
[ "$got" = "$MODE" ] || _fail 2 "agent-mode" "read-back mismatch: want '$MODE', got '$got'"
echo "[start-state-writes] agent-mode <- $MODE (read-back ok)"

case "$MODE" in
reader|assistant)
    # ── write 2: persona-active (observer-class modes only) ──────────────────
    _cw session-persona-set.sh true \
        || _fail 3 "persona-active" "session-persona-set.sh exited non-zero"
    got="$(_cw session-persona-get.sh)"
    [ "$got" = "true" ] || _fail 3 "persona-active" "read-back mismatch: want 'true', got '$got'"
    echo "[start-state-writes] persona-active <- true (read-back ok)"
    # A reader or assistant session never runs start-handoff.sh, which prints the home-files line, so it is printed
    # here (); nothing without a body.
    _cw body-manners.sh home-files || true
    _tidy
    echo "[start-state-writes] DONE: $AGENT -> $MODE (observer-class: no runner claim, no state flip)"
    exit 0
    ;;
esac

if [ "$MODE" != "autonomous" ]; then
    _fail 1 "agent-mode" "mode '$MODE' is neither an observer-class mode nor autonomous"
fi

# ══ autonomous: the runner-claim sequence ════════════════════════════════════

# ── write 3a: the triple-write (running-session-id + latest-session-id +
#    runner-token UUID4). The atomic unit from the /start skill; DO NOT split.
if [ -z "$SID" ]; then _fail 4 "runner-claim" "ERROR:EMPTY_MIND_SID — the hook did not inject MIND_SID"; fi
RUNNER_TOKEN="$(py -3 -c "import uuid;print(uuid.uuid4())" 2>/dev/null || python3 -c "import uuid;print(uuid.uuid4())" 2>/dev/null)"
[ -n "$RUNNER_TOKEN" ] || _fail 4 "runner-claim" "ERROR:RUNNER_TOKEN_GEN_FAILED — neither py -3 nor python3 could generate a UUID"
mkdir -p "$AGENT_STATE_DIR" \
    || _fail 4 "runner-claim" "cannot create $AGENT_STATE_DIR"
echo "$SID"          > "$AGENT_STATE_DIR/running-session-id.tmp" && mv "$AGENT_STATE_DIR/running-session-id.tmp"   "$AGENT_STATE_DIR/running-session-id"   || _fail 4 "runner-claim" "triple-write failed at running-session-id"
echo "$SID"          > "$AGENT_STATE_DIR/latest-session-id.tmp"  && mv "$AGENT_STATE_DIR/latest-session-id.tmp"    "$AGENT_STATE_DIR/latest-session-id"    || _fail 4 "runner-claim" "triple-write failed at latest-session-id"
echo "$RUNNER_TOKEN" > "$AGENT_STATE_DIR/runner-token.tmp"        && mv "$AGENT_STATE_DIR/runner-token.tmp"          "$AGENT_STATE_DIR/runner-token"          || _fail 4 "runner-claim" "triple-write failed at runner-token"

# ── write 3b: read-back — all three files carry this session's identity ──────
rb_sid="$(tr -d '[:space:]' < "$AGENT_STATE_DIR/running-session-id" 2>/dev/null)"
rb_latest="$(tr -d '[:space:]' < "$AGENT_STATE_DIR/latest-session-id" 2>/dev/null)"
rb_token="$(tr -d '[:space:]' < "$AGENT_STATE_DIR/runner-token" 2>/dev/null)"
{ [ "$rb_sid" = "$SID" ] && [ "$rb_latest" = "$SID" ] && [ -n "$rb_token" ]; } \
    || _fail 4 "runner-claim" "claim read-back mismatch: running-session-id='$rb_sid' latest-session-id='$rb_latest' runner-token empty-or-missing"
echo "[start-state-writes] runner-claim triple-write <- sid=$SID (read-back ok, token present)"

# ── write 3c: the DDB/lease acquire, with the verdict word ───────────────────
ACQUIRE_RC=0
_cw runner-claim.sh acquire --agent "$AGENT" || ACQUIRE_RC=$?
VERDICT="$(_cw runner-claim-acquire-verdict.sh "$ACQUIRE_RC" $REDUCER_ONLY 2>/dev/null)"
case "$VERDICT" in
    proceed)
        echo "[start-state-writes] runner-claim acquire: proceed (rc=$ACQUIRE_RC)"
        ;;
    join-as-worker)
        echo "[start-state-writes] VERDICT=join-as-worker — live reducer on another machine; the skill runs CW-pre..CW3" >&2
        exit 10
        ;;
    refuse)
        echo "[start-state-writes] VERDICT=refuse — a live peer claim blocks this autonomous start" >&2
        exit 11
        ;;
    halt)
        echo "[start-state-writes] VERDICT=halt — the acquire never reached the backend (rc=$ACQUIRE_RC); never write RUNNING" >&2
        exit 5
        ;;
    *)
        _fail 5 "runner-claim" "unrecognized acquire verdict '$VERDICT' (rc=$ACQUIRE_RC); fail-safe: nothing confirmed, no RUNNING write"
        ;;
esac

# ── fail-open intermediates (order preserved from the /start skill) ──────────
_cw team-state-update.sh --field "agent_status.$AGENT.current_focus" --value '""' || true
_cw team-state-update.sh --field "agent_status.$AGENT.session_ended" --value "false" || true
_cw body-manifest.sh write --sid "$SID" --agent "$AGENT" --role reducer >/dev/null \
    || echo "[start-state-writes] WARN: body-manifest write failed (non-fatal, Phase 1B inert)" >&2
rm -f "$AGENT_STATE_DIR/iteration-checkpoint.json" "$AGENT_STATE_DIR/compact-pending" "$AGENT_STATE_DIR/compact-checkpoint.yaml"
_cw session-signal-clear.sh loop-active || true
date +%Y-%m-%dT%H:%M:%S | _cw wm-set.sh session_start || true
# FIRST heartbeat — AFTER the acquire, BEFORE the flip ().
_cw heartbeat-tick.sh --bypass-state || true

# ── write 4: the RUNNING flip, LAST (rb-323/guard-403) ───────────────────────
_cw session-state-set.sh RUNNING \
    || _fail 6 "agent-state" "session-state-set.sh RUNNING exited non-zero; agent stays IDLE, do NOT /boot"
got="$(_cw session-state-get.sh)"
[ "$got" = "RUNNING" ] || _fail 6 "agent-state" "read-back mismatch: want 'RUNNING', got '$got'"
echo "[start-state-writes] agent-state <- RUNNING (read-back ok)"

# ── diary baseline (fail-open, as in the skill) ──────────────────────────────
# Rationale (WHY /start writes this diary entry, why after the state flip, why non-fatal): core/config/rationale/start-diary-baseline.md
printf '%s' '{"entry_type":"state_update","content":"loop start: /start flipped IDLE->RUNNING (loop-exhaustion-fence streak baseline)","phase":"start"}' \
    | _cw execution-diary.sh append \
    || echo "WARN: diary baseline append failed (non-fatal)" >&2

_tidy
echo "[start-state-writes] DONE: $AGENT -> autonomous (mode, claim, RUNNING all confirmed)"
exit 0