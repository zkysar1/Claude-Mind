#!/usr/bin/env bash
# worker-cycle-preamble.sh — the MECHANICAL phases of the worker loop's cycle preamble, in ONE call.
#
# The worker-loop skill's cycle preamble is ONE call of this script. Run by hand it was about
# nine Bash steps before SELECT on every re-entry, and on a slow served model each step was its
# own model response, often with a plan update between them, so the preamble alone took a
# median 6.5-20.9 min per cycle (measured on four worker Bodies over the 24 h to
# 2026-11-21T07:00Z, 5-9 cycles each). This script runs those phases in order, each as a CALL
# to that phase's own script (guard-2676: no transcription of any phase's logic), and prints
# one short line per phase plus a final directive the model follows. The by-hand text is the
# MANUAL fallback: core/config/conventions/worker-loop-rare-branches.md, "The preamble by
# hand"; tests/test_worker_cycle_preamble.py pins its list and this script's together.
#
# In it (guard-365 category a, mechanical):
#   Phase -0-stop  user stop        stop-requested in this session's dir
#   Phase -0       closure gate     body_state in the body manifest; park-due when parked
#   Phase -0.4     liveness tick    heartbeat-tick.sh (rc 2 is EXPECTED on a worker)
#   Phase -0.3     framework pull   iteration-push.sh --no-push (escalation lines echoed)
#   Phase -0.25    product pull     product-repo-freshness.py --pull (output echoed)
#   Phase -0.2     watchdog tick    agent-watchdog.py --tick
#   Phase -0.15    spool flushes    gate-firings-flush.sh, trigger-firings-flush.sh
#   Phase -0.1     world jobs tick  world-jobs-tick.py --tick (the world's due jobs, spawned detached)
#   Phase 0.5      reducer poll     worker_reducer_liveness.py (rc 1 = PARK)
# NOT in it (guard-365 category b, the model's own steps): Phase -0.5, the light prime, whose
# point is text the model must read (its sentinel state is printed so the model knows which
# half is due); the park sequence, the merge escalation section, ScheduleWakeup and ending
# the turn. The directive names each one when it is due.
#
# The LAST line is always exactly one of:
#   PREAMBLE_NEXT=END_TURN reason=user-stop ...   stop requested: end the turn, no net, no SELECT
#   PREAMBLE_NEXT=END_TURN reason=closed ...      body closed: end the turn, no net
#   PREAMBLE_NEXT=PARK_WAIT seconds=N ...         parked and the re-poll is not due
#   PREAMBLE_NEXT=PARK ...                        reducer poll said park
#   PREAMBLE_NEXT=SELECT ...                      continue: light prime, then Phase 1
#   PREAMBLE_NEXT=MANUAL ...                      this script stopped early: run the phases by hand
# Each phase's full output is kept under this session's scratch home (the dir is printed);
# with no agent or session id bound nothing is kept, and the escalation check says so.
# Always exits 0: every phase is fail-open by its own contract, and the directive line is
# the contract of this script. An unrecognised state resolves toward running, as in the
# skill (a wrong close is the unrecoverable direction).
#
# Env: MIND_AGENT and MIND_SID, as for every worker-loop step.
set -u
set -o pipefail
DONE=0
# finish <directive>: print the last line and leave. The EXIT trap covers every other way out
# (a sourcing failure, an unbound variable): the model is then told to run the phases by hand.
finish() { echo "PREAMBLE_NEXT=$*"; DONE=1; exit 0; }
trap 'if [ "$DONE" != 1 ]; then echo "PREAMBLE_NEXT=MANUAL -- this script stopped early: Read core/config/conventions/worker-loop-rare-branches.md and run its \"The preamble by hand\" section, then the skill'"'"'s Phase -0.5 and Phase 1"; exit 0; fi' EXIT
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT" || exit 0
source "$CORE_ROOT/scripts/_platform.sh"

AGENT="${MIND_AGENT:-}"
SID="${MIND_SID:-}"
SDIR=""
LOG=""
if [ -n "$AGENT" ] && [ -n "$SID" ]; then
    SDIR="$(agent_session_dir "$AGENT" "$SID")"
    LOG="$(agent_dir "$AGENT")/temp/scratch/$SID/preamble"
    mkdir -p "$LOG" 2>/dev/null || LOG=""
fi

# run <name> <cmd...>: run one phase with stdin closed and its output in $LOG/<name>.out -- a
# FILE, never a pipe, so a background child that keeps the stream open cannot hang this script.
# Sets RC and OUT. With no log dir the output goes to /dev/null, and OUT says so.
run() {
    local name=$1; shift
    OUT=/dev/null
    if [ -n "$LOG" ] && : 2>/dev/null > "$LOG/$name.out"; then OUT="$LOG/$name.out"; fi
    "$@" < /dev/null > "$OUT" 2>&1
    RC=$?
}
# run_bounded <name> <budget_s> <cmd...>: like run, but gives the phase a bounded wait
# (). On overrun the phase is NOT killed: it stays detached and keeps writing
# to the SAME $OUT file (the file-never-a-pipe invariant of run() is what makes a
# background child safe), and RC=124 tells the caller the result is not in yet -- the
# model reads $OUT from the log instead of blocking the whole preamble on one slow phase.
# The preamble runs inside one 600 s foreground tool call; an unbounded phase (measured:
# product-pull over 81-87 repos ~9.5 min on the Windows desktop box, 2026-12-10) would
# blow that cap before any work unit could start. Budget overridable for tests.
run_bounded() {
    local name=$1 budget=$2; shift 2
    OUT=/dev/null
    if [ -n "$LOG" ] && : 2>/dev/null > "$LOG/$name.out"; then OUT="$LOG/$name.out"; fi
    "$@" < /dev/null > "$OUT" 2>&1 &
    local pid=$! waited=0
    while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt "$budget" ]; do
        sleep 1; waited=$((waited + 1))
    done
    if kill -0 "$pid" 2>/dev/null; then
        RC=124
    else
        wait "$pid"; RC=$?
    fi
}
last_line() {
    if [ "$1" = /dev/null ]; then echo "(output not kept)"
    elif [ -s "$1" ]; then tail -n 1 "$1" | cut -c1-200
    else echo "(no output)"; fi
}

# Phase -0-stop — a user stop stands down FIRST ().
if [ -n "$SDIR" ] && [ -f "$SDIR/stop-requested" ]; then
    echo "phase -0-stop: user-stop ($SDIR/stop-requested)"
    finish "END_TURN reason=user-stop file=$SDIR/stop-requested -- end the turn on a Bash echo naming that file; do NOT re-arm the net, do NOT poll, do NOT SELECT, do NOT run a work unit"
fi
echo "phase -0-stop: no-stop-or-unreadable:sid=${SID:-EMPTY}"

# Phase -0 — closure gate: test the CLOSED SET, never 'not active'.
BS=""
[ -n "$SDIR" ] && BS=$(grep -m 1 "^body_state:" "$SDIR/body-manifest.yaml" 2>/dev/null \
    | sed -e 's/^body_state:[[:space:]]*//' -e 's/[[:space:]]*$//' -e "s/^[\"']//" -e "s/[\"']$//")
case "$BS" in
    closed-pending-merge|merged|closed-stale)
        echo "phase -0: body_state=$BS (closed)"
        finish "END_TURN reason=closed body_state=$BS -- this Body already closed: run no work unit, do NOT re-arm the net; end the turn on a Bash echo naming body_state=$BS" ;;
    parked)
        run park-due python3 "$CORE_ROOT/scripts/body-manifest.py" park-due --sid "$SID" --agent "$AGENT"
        if [ "$RC" -eq 1 ]; then
            SECS=$(tail -n 1 "$OUT" 2>/dev/null | tr -cd '0-9')
            echo "phase -0: body_state=parked; park-due rc=1 (not due)"
            grep -F "park-waiter: " "$OUT" 2>/dev/null | head -n 1
            finish "PARK_WAIT seconds=${SECS:-unknown} -- if a park-waiter: line is printed above, run it first (run_in_background, timeout 7200000); then Tool (not Bash): ScheduleWakeup(prompt=<THE PARK PROMPT, in the skill>, delaySeconds=min(${SECS:-3600},3600), noop=false, reason=\"park re-poll\") and END the turn on a Bash echo. No SELECT"
        fi
        echo "phase -0: body_state=parked; park-due rc=$RC (due, or an error: fail toward polling) -- continuing"
        head -n 5 "$OUT" 2>/dev/null | cut -c1-200 | sed 's/^/  /' ;;
    "")
        echo "phase -0: no body_state read (manifest missing or unreadable) -- treated as OPEN" ;;
    *)
        echo "phase -0: body_state=$BS -- open" ;;
esac

# The light prime's sentinel, read so the directive can say which half is due (the reads stay the model's).
if [ -n "$SDIR" ] && [ -f "$SDIR/light-prime-done" ]; then PRIME="the recency half only, since the identity half is done this session"
else PRIME="the recency half, then the identity half, since its sentinel is missing"; fi

# Phase -0.4 — liveness tick. rc 2 on a worker is expected: never branch on it.
run heartbeat bash "$CORE_ROOT/scripts/heartbeat-tick.sh"
echo "phase -0.4 heartbeat-tick: rc=$RC (rc 2 is expected on a worker) | $(last_line "$OUT")"

# Phase -0.3 — pull the latest framework. Fail-soft: never branch on rc, only on the escalation headline.
run iteration-push bash "$CORE_ROOT/scripts/iteration-push.sh" --no-push
ESC=$(grep -F -- "— ESCALATION REQUIRED (g-" "$OUT" 2>/dev/null | head -n 3)
UNCHECKED=""
[ "$OUT" = /dev/null ] && UNCHECKED=yes
echo "phase -0.3 iteration-push --no-push: rc=$RC | $(last_line "$OUT")"
[ -n "$ESC" ] && printf '%s\n' "$ESC"
# That headline prints ONCE per streak, and a streak that outlives it still keeps every framework fix off
# this checkout, so each cycle of a live streak (2+) names it, with the paths git blocked on (:
# a Body ran 12 h and 434 commits behind after its one headline).
STREAK_N=0; STREAK_SINCE=""; STREAK_SHAPE=""
GD=$(git rev-parse --absolute-git-dir 2>/dev/null)
if [ -n "$GD" ] && [ -f "$GD/iteration-push-defer-streak" ]; then
    read -r STREAK_N STREAK_SINCE STREAK_SHAPE _ < "$GD/iteration-push-defer-streak"
fi
case "$STREAK_N" in ''|*[!0-9]*) STREAK_N=0 ;; esac
if [ "$STREAK_N" -ge 2 ]; then
    BLOCKED=$(grep -F -- "git blocked on: " "$OUT" 2>/dev/null | tail -n 1 | sed 's/.*git blocked on: //' | cut -c1-300)
    echo "phase -0.3 integrate streak: $STREAK_N failed in a row since ${STREAK_SINCE:-?}, shape=${STREAK_SHAPE:-unknown}${BLOCKED:+, blocked on: $BLOCKED}"
    # The pull settles a blocked shared store (agents/, .mind-data/) itself where it can, but ONE changed path outside
    # them vetoes that whole heal, and the list above does not say which one it is. 2026-12-24: a Body read five names, four of them
    # ledgers, reported twice that a person had to clear them, and stayed 676 commits behind over a stray two-byte file
    # (). So that path is named, with its time and the command. The command sets the change aside, and nothing
    # here can tell a leftover from a commit put off on purpose (worker-loop Phase 3.8) or from another session's edit:
    # the look comes first. The list is joined with spaces, so a piece git does not call changed means a name was split,
    # and then nothing is printed.
    if [ "$STREAK_SHAPE" = dirty-defer ]; then
        MINE=""; WHEN=""
        while IFS= read -r P; do
            [ -n "$P" ] || continue
            [ -n "$(git status --porcelain --untracked-files=all -- "$P" 2>/dev/null)" ] || { MINE=""; break; }
            case "$P" in agents/*|.mind-data/*) continue ;; esac
            MINE="$MINE $(printf '%q' "$P")"
            WHEN="$WHEN $(date -u -r "$P" +%Y-%m-%dT%H:%MZ 2>/dev/null || echo deleted)"
        done < <(grep -F -- "git blocked on: " "$OUT" 2>/dev/null | tail -n 1 | sed 's/.*git blocked on: //' | tr ' ' '\n')
        if [ -n "$MINE" ]; then
            echo "phase -0.3 way out: yours to settle:$MINE (last changed:$WHEN). Leave the other blocked paths to the pull. Look first: git status --short --$MINE; git diff HEAD --$MINE (?? is a new file: open it)"
            echo "  Your own work, for this goal or a commit you put off: commit it. Another session's: leave it. A leftover of an earlier goal: run the next line with only the leftover paths in it. It keeps a copy, then pulls; if the pull is put off again, go on with the section"
            echo "  bash core/scripts/worker-own-merge.sh clear-leftovers$MINE && bash core/scripts/iteration-push.sh --no-push"
        fi
    fi
fi
# An OPEN merge (MERGE_HEAD present) stops every commit and every pull here until it closes, and nothing
# above names it: the pull only logs it and own-merge start refuses it. So each cycle names it, with the
# paths still unmerged (2026-11-28: a Body sat 12.8 h mid-merge while each cycle printed only the streak).
OPEN_MERGE=""
if [ -n "$GD" ] && [ -f "$GD/MERGE_HEAD" ]; then
    OPEN_MERGE=yes
    if UNMERGED=$(git diff --name-only --diff-filter=U 2>/dev/null); then
        UNMERGED=$(printf '%s\n' "$UNMERGED" | sed -n '1,5p' | tr '\n' ' ' | sed 's/ *$//')
    else
        UNMERGED="(unreadable)"
    fi
    OPENED="by hand"; [ -f "$GD/OWN_MERGE_PATHS" ] && OPENED="by own-merge start"
    AGE=""; MT=$(date -r "$GD/MERGE_HEAD" +%s 2>/dev/null) && AGE=" $(( ($(date +%s) - MT) / 3600 ))h ago"
    echo "phase -0.3 open merge: MERGE_HEAD $(head -c 10 "$GD/MERGE_HEAD" 2>/dev/null), opened ${OPENED}${AGE}, unmerged: ${UNMERGED:-none} -- no commit or pull lands until it closes"
fi

# Phase -0.25 — pull the latest product repos. Fail-open; its lines are echoed so the off-default ones are read.
# BOUNDED (): a budget, then detach — the phase keeps writing its SAME output
# file; on overrun the directive says so and the model reads the log instead of blocking.
# Budget: worst-case ~24 s/repo × the repo count; default 480 s (env-overridable for tests).
PULL_BUDGET="${WORKER_CYCLE_PULL_BUDGET:-480}"
run_bounded product-pull "$PULL_BUDGET" python3 "$CORE_ROOT/scripts/product-repo-freshness.py" --pull
echo "phase -0.25 product-repo-freshness --pull: rc=$RC"
PULL_DETACHED=""
if [ "$RC" -eq 124 ]; then
    PULL_DETACHED=1
    echo "  phase -0.25 exceeded ${PULL_BUDGET}s and is STILL RUNNING detached: its result is not in yet; Read $OUT when it lands, and do NOT wait for it"
elif grep -q "unrecognized arguments: --pull" "$OUT" 2>/dev/null; then
    echo "  this box predates --pull: continue, and do NOT hand-roll a substitute pull"
else
    head -n 30 "$OUT" 2>/dev/null | cut -c1-200 | sed 's/^/  /'
fi

# Phase -0.2 — watchdog tick (box-level probes only, advisory).
run watchdog python3 "$CORE_ROOT/scripts/agent-watchdog.py" --tick
echo "phase -0.2 agent-watchdog --tick: rc=$RC | $(last_line "$OUT")"

# Phase -0.15 — spool flushes (self-throttling; fail-open).
run gate-flush bash "$CORE_ROOT/scripts/gate-firings-flush.sh"; G=$RC
run trigger-flush bash "$CORE_ROOT/scripts/trigger-firings-flush.sh"; T=$RC
run evolution-flush bash "$CORE_ROOT/scripts/evolution-spool-flush.sh"
echo "phase -0.15 gate-firings-flush: rc=$G, trigger-firings-flush: rc=$T, evolution-spool-flush: rc=$RC"

# Phase -0.1 — world jobs tick: the jobs this world registered (world/config/tick-jobs.yaml) that are due on
# this box, each spawned detached. It decides and spawns only; fail-open, so never branch on its rc.
run world-jobs-tick python3 "$CORE_ROOT/scripts/world-jobs-tick.py" --tick --source worker-preamble
echo "phase -0.1 world-jobs-tick: rc=$RC | $(last_line "$OUT")"

# Phase 0.5 — reducer-liveness poll: rc 0 continue, rc 1 park (a wind-down, never a close).
run liveness python3 "$CORE_ROOT/scripts/worker_reducer_liveness.py"
echo "phase 0.5 worker_reducer_liveness: rc=$RC | $(last_line "$OUT")"
echo "full phase output: ${LOG:-not kept (no session bound, or its scratch home is unwritable)}"
FIRST=""
TAG=""
if [ -n "$PULL_DETACHED" ]; then
    TAG="$TAG pull=detached"
    FIRST="first Read $OUT (phase -0.25 product-pull is STILL RUNNING detached; read it when it lands, do NOT wait for it); then "
fi
if [ -n "$ESC" ] || [ "$STREAK_N" -ge 2 ] || [ -n "$OPEN_MERGE" ]; then
    TAG=" escalation=yes"
    FIRST="first Read core/config/conventions/worker-loop-rare-branches.md and run its \"Merge escalation\" section; then "
elif [ -n "$UNCHECKED" ]; then
    TAG=" escalation=unchecked"
    FIRST="first run bash core/scripts/iteration-push.sh --no-push yourself (its output was not kept) and act on any escalation line as the skill says; then "
fi
if [ "$RC" -eq 1 ]; then
    finish "PARK$TAG -- ${FIRST}Read core/config/conventions/worker-loop-rare-branches.md and run its THE PARK SEQUENCE (it ends the turn on its wakeup)"
fi
finish "SELECT$TAG -- ${FIRST}run Phase -0.5, the light prime: $PRIME. Do not re-run Phases -0.4 to 0.5: this script ran them. Then Phase 1: py -3 core/scripts/worker_execute.py claim-top --top 10 (foreground, timeout 600000)"
