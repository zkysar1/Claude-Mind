#!/usr/bin/env bash
# worker-rotate.sh <agent> <old session id> <compactions> <old session dir>
#
# The second half of a worker session rotation ( lever 5). The first half is
# `worker_execute.py select-walk`: at the one point where a worker Body holds no goal, a
# session that has compacted ROTATE_AFTER_COMPACTIONS times or more writes the ordinary
# genuine-close sentinel (body-closing) and rotate-armed into its session dir, tells the
# model to end the turn, and starts this script detached. This script runs inside the
# Body's box, beside the harness that runs the session:
#   1. wait for the old session to end its turn; the stop hook's genuine-close path turns
#      body-closing into closed-pending-merge and allows the turn end. After
#      WORKER_ROTATE_GRACE seconds it interrupts the turn instead;
#   2. if the sentinel is still there (no stop hook ran), run the same close the hook runs;
#   3. say /clear into the harness inbox and wait for the new session;
#   4. carry the trial file into the new session's dir and say the join note.
# A rotation is not a close of the Body's loop (guard-3479): the loop goes on in the new
# session at once, with no /start.
#
# IDLE-STALE (2026-12-01). A turn the interrupt cancels before its first step (zakcode opens a
# streamed turn's status, then runs the session-start hook, the pre-turn compaction and the
# prompt hooks before the block that closes it) leaves the status file at "working" with no call,
# no tool and 0 model calls and tools, while the REPL is back at its idle prompt. The busy marker
# that turn took is never released or refreshed again (a live turn refreshes it every 30 s). This
# script read that as a turn that never ends: it interrupted three times, called itself off, and
# the Body sat idle with no wake: one Body for 11 h (from 11:47Z 11-30), another for 8 h (15:04Z), the
# only 2 of about 30 rotations that week to be called off. probe() now reports that state as
# idle-stale (the Body's own .busy over WORKER_ROTATE_STALE s old), the wait takes it as idle, and
# the call-off waits WORKER_ROTATE_OFFWAIT s after the last interrupt, long enough to see it.
#
# A /CLEAR A TURN TOOK (2026-12-04). A /clear that reaches the inbox as a turn starts is taken by
# that turn and starts no session (rb-100868), and the Body stays on its closed old session until
# the turn ends. Step 3 used to wait about 5 min and say /clear once more only if the Body read idle
# in the last 3 min of that wait. On one Body the /clear went in at 03:10:58Z 12-04, 5 s after the
# close; a turn ran on the closed session until 03:17:04Z; the wait gave up at 03:16:03Z with no
# second /clear said (say ledger and rotate.log mtimes: that the turn took the /clear is inferred,
# the log text was not read), and the Body sat idle with no wake until a fleet check restarted it
# at 04:18Z. Step 3 now says /clear again each time the Body is back at an idle prompt on the old
# session (at most every WORKER_ROTATE_RESAY s and WORKER_ROTATE_MAXCLEAR times) until
# WORKER_ROTATE_CLEARWAIT s have passed.
#
# Never overwrites a pending say. Every step and refusal is a line in
# <old session dir>/rotate.log. A refusal BEFORE the old session ended its turn removes the
# sentinel and the armed marker and writes rotate-failed (no second try in that session), so
# the session keeps working.
#
# Exit: 0 rotated, or the session changed or was stopped on its own; 2 usage;
#       3 called off before the close (the session keeps working); 4 no new session
#       WORKER_ROTATE_CLEARWAIT s after the first /clear; 5 a say stayed pending; 6 the join
#       note was not said.
# Env (tests): ZAKCODE_BIN ZAKCODE_STATUS_DIR ZAKCODE_SAY_LEDGER WORKER_ROTATE_NAP
#              WORKER_ROTATE_GRACE WORKER_ROTATE_REINTERRUPT WORKER_ROTATE_SETTLE WORKER_ROTATE_PY
#              WORKER_ROTATE_RESAY WORKER_ROTATE_MAXCLEAR WORKER_ROTATE_CLEARWAIT
set -u
AGENT=${1:-}; OLD=${2:-}; N=${3:-}; SDIR=${4:-}
case "$AGENT" in ''|*[!A-Za-z0-9_-]*) echo "usage: worker-rotate.sh <agent> <old sid> <compactions> <old session dir>" >&2; exit 2;; esac
case "$OLD" in ''|*[!A-Za-z0-9-]*) echo "worker-rotate: the session id is not one token" >&2; exit 2;; esac
case "$N" in ''|*[!0-9]*) echo "worker-rotate: compactions is not a number" >&2; exit 2;; esac
[ -d "$SDIR" ] && [ "$(basename "$SDIR")" = "$OLD" ] || { echo "worker-rotate: $SDIR is not the old session's dir" >&2; exit 2; }
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
SROOT=$(dirname "$SDIR")
ZC=${ZAKCODE_BIN:-/usr/local/bin/zakcode}
STATUS_DIR=${ZAKCODE_STATUS_DIR:-/etc/zakcode/status}
LEDGER=${ZAKCODE_SAY_LEDGER:-/var/log/zakcode/say-ledger.jsonl}
NAP=${WORKER_ROTATE_NAP:-3}
GRACE=${WORKER_ROTATE_GRACE:-120}
REINT=${WORKER_ROTATE_REINTERRUPT:-60}
STALE=${WORKER_ROTATE_STALE:-150}
OFFWAIT=${WORKER_ROTATE_OFFWAIT:-$((STALE + 30))}
RESAY=${WORKER_ROTATE_RESAY:-120}
MAXCLEAR=${WORKER_ROTATE_MAXCLEAR:-5}
CLEARWAIT=${WORKER_ROTATE_CLEARWAIT:-3600}
PY=${WORKER_ROTATE_PY:-python3}
OP="worker-rotate (g-353-13568)"

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%S)" "$*" >> "$SDIR/rotate.log"; }
nap() { read -r -t "$1" _ <> <(:) || true; }
probe() {  # "<session> <state>" of the newest harness status file; state idle-stale: see the header
    local f
    f=$(ls -t "$STATUS_DIR"/*.json 2>/dev/null | head -1)
    [ -n "$f" ] || { echo "none none"; return; }
    "$PY" - "$f" "$ROOT/.busy" "$STALE" 2>/dev/null <<'Q' || echo "none none"
import json, os, sys, time
d = json.load(open(sys.argv[1]))
st, t = d.get("state"), d.get("turn") or {}
if (st == "working" and d.get("call") is None and d.get("tool") is None and d.get("pid") is not None
        and not t.get("model_calls") and not t.get("tool_calls")):
    try:
        if (json.load(open(sys.argv[2])).get("pid") == d.get("pid")
                and time.time() - os.path.getmtime(sys.argv[2]) > float(sys.argv[3])):
            st = "idle-stale"
    except (OSError, ValueError, AttributeError):
        pass
print(d.get("session"), st)
Q
}
say_free() { [ ! -e "$ROOT/.say" ]; }
zsay() { "$ZC" say -w "$ROOT" --ledger "$LEDGER" --operator "$OP" "$1" >/dev/null 2>&1; }
call_off() {  # before the turn ended: put the session back as it was
    log "CALLED OFF before the close: $1; the session keeps working"
    rm -f "$SDIR/body-closing" "$SDIR/rotate-armed"
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%S)" "$1" > "$SDIR/rotate-failed"
    exit 3
}

log "START compactions=$N grace=${GRACE}s"
# 1. Wait for the turn to end; after the grace, interrupt it (at most 3 times, REINT apart).
s=none; st=none; t0=$(date +%s); el=0; interrupts=0; last_int=0
while :; do
    read -r s st <<<"$(probe)"
    if [ "$s" != "$OLD" ]; then
        log "the live session is ${s:0:8}, not ${OLD:0:8}: it changed on its own; nothing to do"
        rm -f "$SDIR/rotate-armed"
        exit 0
    fi
    if [ -e "$SDIR/stop-requested" ]; then
        log "an operator stop is armed for this session: no rotation"
        rm -f "$SDIR/rotate-armed"
        exit 0
    fi
    [ "$st" = idle ] && break
    if [ "$st" = idle-stale ]; then
        log "idle-stale: the status reads working with no call and no tool this turn, and this Body's own .busy is over ${STALE}s old: the turn is gone and the REPL is at its prompt; taken as idle"
        break
    fi
    now=$(date +%s); el=$((now - t0))
    if [ "$el" -ge "$GRACE" ] && { [ "$interrupts" -eq 0 ] || [ $((now - last_int)) -ge "$REINT" ]; }; then
        if [ "$interrupts" -ge 3 ]; then
            # A turn the last interrupt cancelled before its first step reads idle-stale only once
            # its leaked .busy is STALE s old: do not call off before the probe could see that.
            if [ $((now - last_int)) -lt "$OFFWAIT" ]; then nap "$NAP"; continue; fi
            # The turn never ended, so the stop hook never consumed the sentinel: undo it.
            [ -e "$SDIR/body-closing" ] && call_off "not idle after $interrupts interrupts"
            log "HALT not idle after $interrupts interrupts and the sentinel is gone (closed); a fleet check must restart this Body"
            exit 3
        fi
        "$ZC" interrupt -w "$ROOT" >/dev/null 2>&1
        interrupts=$((interrupts + 1)); last_int=$now; log "interrupt $interrupts sent (state $st)"
    fi
    nap "$NAP"
done
log "idle after ${el}s, interrupts=$interrupts"

# 2. The close, if no stop hook ran it.
if [ -e "$SDIR/body-closing" ]; then
    r=$("$PY" "$ROOT/core/scripts/body-manifest.py" close-body-on-genuine --sid "$OLD" --agent "$AGENT" 2>>"$SDIR/rotate.log")
    log "close-body-on-genuine by this script: ${r:-no output}"
    case "$r" in
        marked|marked-push-failed)
            r2=$("$PY" "$ROOT/core/scripts/worker_close_in_flight_clear.py" --agent "$AGENT" --sid "$OLD" 2>>"$SDIR/rotate.log")
            log "in-flight clear: ${r2:-no output}" ;;
    esac
else
    log "the stop hook closed the session (sentinel consumed)"
fi

# 3. /clear on the idle Body, then wait for the new session. A /clear a turn took leaves the Body
# on its closed old session: say it again each time the Body is back at an idle prompt (header).
for i in $(seq 1 20); do say_free && break; nap "$NAP"; done
say_free || { log "HALT a say stayed pending; /clear NOT said"; exit 5; }
zsay /clear; log "said /clear"
NEW=""; clears=1; said=$(date +%s); t3=$said
while :; do
    nap "$NAP"
    read -r s st <<<"$(probe)"
    if [ -n "$s" ] && [ "$s" != none ] && [ "$s" != None ] && [ "$s" != "$OLD" ]; then NEW=$s; break; fi
    now=$(date +%s)
    [ $((now - t3)) -ge "$CLEARWAIT" ] && break
    if [ -e "$SDIR/stop-requested" ]; then
        log "an operator stop is armed for this session: no more /clear"
        rm -f "$SDIR/rotate-armed"
        exit 0
    fi
    if [ "$clears" -lt "$MAXCLEAR" ] && [ $((now - said)) -ge "$RESAY" ] \
            && { [ "$st" = idle ] || [ "$st" = idle-stale ]; } && say_free; then
        zsay /clear; clears=$((clears + 1)); said=$now; log "said /clear again ($clears of $MAXCLEAR, state $st)"
    fi
done
[ -n "$NEW" ] || { log "HALT no new session ${CLEARWAIT}s after the first /clear ($clears said); the old session ${OLD:0:8} is closed: a fleet check must restart this Body"; exit 4; }
case "$NEW" in *[!A-Za-z0-9-]*) log "HALT the new session id is not one token"; exit 4;; esac
log "new session ${NEW:0:8}"

# 4. Carry the trial into the new session and say the join note.
mkdir -p "$SROOT/$NEW" && : > "$SROOT/$NEW/rotate-trial" && printf '%s compactions=%s\n' "$OLD" "$N" > "$SROOT/$NEW/rotated-from"
log "trial file carried to ${NEW:0:8}: $([ -e "$SROOT/$NEW/rotate-trial" ] && echo yes || echo NO)"
for i in $(seq 1 20); do say_free && break; nap "$NAP"; done
say_free || { log "HALT a say stayed pending; join note NOT said"; exit 5; }
NOTE="Worker session rotation (g-353-13568): the first message of this session. Your previous session (${OLD:0:8}) had compacted $N times and held no goal at its last select, so it closed through the ordinary close path and this Body started this fresh session for its next unit. Nothing is lost: goals, claims and notes live in the store.

This box is a WORKER: do not run /start here; join directly.
1. ONE update_plan call with one step: 'Join as a worker with start-join-worker.sh, then run the worker loop'.
2. Guard: ls agents/$AGENT/sessions/\$MIND_SID/body-manifest.yaml. Only that path counts: a manifest under any other session folder is a previous session's. If the ls fails, run this exactly as written, as ONE Bash call with a 600000 ms timeout:
cd $ROOT && export MIND_AGENT=$AGENT && bash core/scripts/start-join-worker.sh --agent $AGENT; echo \"JOIN_RC=\$?\"
It checks first and writes nothing unless the reducer is live on another machine and agent-mode is autonomous. Its CW1b step writes that manifest, so after a compaction a present manifest means the join is done.
3. On RESULT=JOINED, your next call is Skill(worker-loop), with no status message in between. On RESULT=HALT step=CW0 (no live reducer), do not run /start and do no reducer work on this box: arm a 30-minute wake, end the turn, and when it fires run the same guarded call again. On a RESULT=HALT whose reason says timed out or RT_CURL_TIMEOUT, the shared store is slow, not broken: arm a 15-minute wake, end the turn, and when it fires run the same guarded call again. On any other RESULT=HALT, fix the step it names and run the same call again (every step is safe to repeat).
4. Never run heartbeat-tick.sh --bypass-state or session-state-set.sh on this box: they belong to the reducer. A worker stays agent-state IDLE.
Re-read a rule only when you need a detail it does not already give you, and at most once per rule in this session. No chat reply is needed. End every turn the way the worker loop says, so a wake is always set."
zsay "$NOTE" || { log "HALT the join note was not said (say exited non-zero)"; exit 6; }
log "join note said (${#NOTE} chars) to ${NEW:0:8}"
nap "${WORKER_ROTATE_SETTLE:-8}"
read -r s st <<<"$(probe)"
log "DONE ${OLD:0:8} -> ${NEW:0:8}; now ${s:0:8} $st"
exit 0
