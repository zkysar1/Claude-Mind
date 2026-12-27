#!/usr/bin/env bash
# recurring-close.sh — atomic close for a recurring goal.
#
# Replaces the manual 5-step workflow:
#   bash iteration-close.sh --phase verify        --goal <id> --status completed --source <s> --outcome <o>
#   bash iteration-close.sh --phase state-update  --goal <id> --source <s> --outcome <o>
#   bash iteration-close.sh --phase learning-gate --goal <id> --source <s> --outcome <o>
#   bash iteration-close.sh --phase productivity-check
#   bash aspirations-update-goal.sh <id> lastAchievedAt "$(date +%Y-%m-%dT%H:%M:%S)"
#
# Now one command:
#   bash recurring-close.sh <goal-id> <outcome-class> --source <world|agent> \
#                           [--summary "..."] [--override-uncommitted "<reason>"]
#     outcome-class ∈ {routine, deep}
#
#   --override-uncommitted forwards to iteration-close.sh do_verify (the only
#   wrapped phase that consumes it). Use when closing an audit-only / inspection
#   goal whose dirty files in the working tree belong to PRIOR iterations, not
#   this goal. Routes through the same world/uncommitted-work-overrides.jsonl
#   audit ledger as direct iteration-close calls. (, 2026-05-08).
#
#   --no-retrieval-applicable "<reason>" forwards to iteration-close.sh
#   --phase state-update ONLY: phase-4-26-gate blocks every all_noise manifest,
#   and this is the override it names. Without it a recurring close attested
#   --all-noise ended state-update=fail(1) and needed a hand re-run of
#   iteration-close.sh. Pass it on THIS call (guard-1235). ()
#
#   --record-failure forwards to --phase verify ONLY: the loop's Phase 5.3
#   circuit-breaker record, run by do_verify after its status write lands.
#
# Behavior:
#   1. Validate args (MIND_AGENT set, goal-id present, outcome ∈ {routine,deep}).
#   2. Verify the goal IS recurring (refuse otherwise).
#      In a member's home, exit 3 with nothing booked when the standing subject goal closes and no finding landed
#      since its last close: asked once, the same call again passes ().
#   3. Run the 4 iteration-close phases in order. iteration-close.sh do_verify
#      now routes recurring goals through aspirations-complete-by.sh, which
#      bumps lastAchievedAt + achievedCount + currentStreak/longestStreak.
#   4. Update consecutive_routine on the goal record:
#        outcome=routine → increment by 1
#        outcome=deep    → reset to 0
#   5. If consecutive_routine >= recurring.cargo_cult_threshold (default 3),
#      fire cargo-cult-detector.py to auto-file an Idea goal proposing interval
#      extension or skill change.
#
# Per the plan improve-recurring-goals-kind-yao.md (2026-04-19): this script is
# the canonical close path for recurring goals. Non-recurring goals continue to
# use iteration-close.sh directly.

set -uo pipefail
# NOTE: NOT set -e. Previously -e caused partial-progress failure: if phase N
# exited non-zero, phases N+1..4 never ran AND the consecutive_routine update
# never fired, leaving the goal in a mid-iteration limbo.  (session 53
# iter 13 ) documents this. Each phase call is now wrapped below with
# explicit `|| PHASE_N_RC=$?` capture; a final summary exits with the max rc.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
# Convert MSYS /c/... → Windows C:/... for inline `python3 -c "open(r'$path', ...)"`.
source "$SCRIPT_DIR/_platform.sh"
# _platform.sh converts REPO_ROOT/PROJECT_ROOT/CORE_ROOT/etc but NOT SCRIPT_DIR,
# which was set via pwd in MSYS form. The inline Python block below exports
# SD="$SCRIPT_DIR" and does `Path(os.environ["SD"]) / "cargo-cult-detector.py"` — without
# this conversion, Python receives /c/... which becomes C:\c\... on Windows
# subprocess.run ( iter 14  trace). Convert SCRIPT_DIR too.
if [ "${MSYSTEM:-}" != "" ] && command -v cygpath &>/dev/null; then
    SCRIPT_DIR="$(cygpath -m "$SCRIPT_DIR")"
fi
cd "$PROJECT_ROOT"

# Record which phase aborted if something goes catastrophically wrong after the
# graceful-degradation wrapper (e.g., bash parse error, signal). Fail-open —
# trap only logs, never blocks.
FAILED_PHASE=""
trap '[[ -n "$FAILED_PHASE" ]] && echo "[recurring-close] ABORT during: $FAILED_PHASE" >&2 || true' EXIT

if [[ -z "${MIND_AGENT:-}" ]]; then
    echo "recurring-close: MIND_AGENT not set" >&2
    exit 2
fi

# ─────────────────────────── arg parse ───────────────────────────
GOAL_ID=""
OUTCOME=""
SOURCE=""
SUMMARY=""
OVERRIDE_UNCOMMITTED=""
OVERRIDE_DOMAIN_SUITE=""
# : § STATE-UPDATE quality flags. iteration-close.sh has parsed these
# since , but this wrapper did not — so `--artifacts-count` et al. exited
# rc=2 "unknown flag" and a recurring deep close could never carry them.
# What was and was NOT broken (measured 2026-07-28, don't re-derive):
#   - `--tree-updated` was ALREADY reachable here, via the  auto-detect
#     inside iteration-close do_state_update (probes iteration-checkpoint.json
#     :selected_at against tree .md mtimes). Since state-update-audit.py sets
#     `measured = bool(tree_updated) or any(...)`, a recurring deep close that
#     edited the tree before this wrapper ran was already measured.
#   - The three VALUE flags had no auto-detect and no parser entry, so they were
#     genuinely unreachable — the close was measured but never enriched.
# Explicit beats inferred either way: passing --tree-updated makes the claim
# auditable (and the  validator still IGNORES it, loudly, when no tree
# edit is detectable since the anchor), so forwarding it is not redundant.
TREE_UPDATED=""
TREE_UPDATED_OVERRIDE=""
ARTIFACTS_COUNT=""
ENCODING_SCORE=""
FINDINGS_COUNT=""
NO_RETRIEVAL_APPLICABLE=""
RECORD_FAILURE=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --source)  SOURCE="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --summary) SUMMARY="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --outcome) OUTCOME="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --goal)    GOAL_ID="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        # § STATE-UPDATE quality flags — forwarded to iteration-close.sh
        # --phase state-update ONLY (mirrors iteration-close.sh:179-186).
        # Pass them on THIS call: guard-1235 rules out any post-hoc amend,
        # because re-running state-update to add them re-fires journal-append
        # and iteration-commit. (guard-1235 also cites goals_completed
        # double-counting; that specific arm is stale — loop-state-bump-counters.py
        # :473 is an idempotent per-goal_id no-op within a session. The
        # do-not-re-run conclusion still stands on the other two writers.)
        --tree-updated)          TREE_UPDATED="true"; shift ;;
        --tree-updated-override) TREE_UPDATED_OVERRIDE="true"; shift ;;
        --artifacts-count)       ARTIFACTS_COUNT="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --encoding-score)        ENCODING_SCORE="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --findings-count)        FINDINGS_COUNT="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        # Forward --override-uncommitted to iteration-close.sh do_verify
        # (the only wrapped phase that consumes it).  — was missing
        # the twin patch from b13325b which only updated iteration-close.sh.
        #
        # DO NOT "fix" this by adding --override-missing-artifact and
        # --override-residual to match iteration-close.sh (checked and rejected,
        # , 2026-08-13). That symmetry argument is wrong here, and the
        # asymmetry is correct: all THREE completion gates fire from exactly one
        # site — cmd_update_goal's `field == "status" and value == "completed"`
        # branch (aspirations.py ~1799 / ~1864 / ~1974) — and a RECURRING goal
        # never reaches it. iteration-close.sh do_verify routes recurring goals
        # to aspirations-complete-by.sh, and the daemon REFUSES the direct write
        # outright (`invalid_status_transition: Cannot set status=completed on
        # recurring goal. Use complete-by for cycle tracking`, observed live on
        # ). So those two flags would be DEAD on this path — accepted,
        # forwarded, and never consulted, which is worse than absent because it
        # advertises an override that silently does nothing.
        #
        # By that same argument --override-uncommitted is itself now VESTIGIAL:
        # its gate is at ~1974, on the same unreachable branch. It predates the
        # complete-by routing ( is 2026-05-08) and is kept only because
        # removing a flag callers may still pass is a breaking change with no
        # benefit. Harmless, but do not read its presence as evidence that the
        # completion gates fire here — that inference is what makes the
        # add-the-other-two "fix" look right.
        --override-uncommitted) OVERRIDE_UNCOMMITTED="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --override-domain-suite) OVERRIDE_DOMAIN_SUITE="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --record-failure) RECORD_FAILURE="true"; shift ;;
        # Phase 4.26 override () — forwarded to --phase state-update ONLY,
        # the one phase whose gate (phase-4-26-gate.sh) consumes it. Unlike the
        # value flags above this arm REFUSES a missing, empty or dash-led reason:
        # used bare it would swallow the NEXT flag as the "reason" and override
        # the gate with that text, silently dropping the flag (guard-7247).
        --no-retrieval-applicable)
            if [[ $# -lt 2 || -z "$2" || "$2" == -* ]]; then
                echo "recurring-close: --no-retrieval-applicable needs a non-empty <reason> that does not start with '-' (got: '${2:-}')" >&2
                exit 2
            fi
            NO_RETRIEVAL_APPLICABLE="$2"; shift 2 ;;
        -*) echo "recurring-close: unknown flag $1" >&2; exit 2 ;;
        *)
            if [[ -z "$GOAL_ID" ]]; then
                GOAL_ID="$1"
            elif [[ -z "$OUTCOME" ]]; then
                OUTCOME="$1"
            else
                echo "recurring-close: too many positional args (got: $1)" >&2
                exit 2
            fi
            shift
            ;;
    esac
done

if [[ -z "$GOAL_ID" || -z "$OUTCOME" || -z "$SOURCE" ]]; then
    echo "Usage: recurring-close.sh <goal-id> <outcome-class> --source <world|agent> [--summary <text>]" >&2
    echo "  deep closes may also pass the § STATE-UPDATE quality flags, forwarded to" >&2
    echo "  --phase state-update: [--tree-updated] [--tree-updated-override]" >&2
    echo "  [--artifacts-count N] [--encoding-score X] [--findings-count N]" >&2
    echo "  Pass them on THIS call — there is no post-hoc amend (guard-1235)." >&2
    echo "  [--no-retrieval-applicable \"<reason>\"] clears the Phase 4.26 gate for an" >&2
    echo "  attested --all-noise manifest; forwarded to --phase state-update only." >&2
    echo "  outcome-class ∈ {routine, deep}" >&2
    exit 2
fi

if [[ "$OUTCOME" != "routine" && "$OUTCOME" != "deep" ]]; then
    echo "recurring-close: outcome-class must be 'routine' or 'deep' (got: $OUTCOME)" >&2
    exit 2
fi

# Track caller-supplied outcome for post-mutation comparison + journal entries.
# loop-state-mutate may flip routine→deep via Block A (per-goal streak) or
# Block C (global ratio). We pass the FINAL outcome to the iteration-close
# phases so verify/state-update/learning-gate see the post-flip class.
ORIGINAL_OUTCOME="$OUTCOME"

# ─────────────────────────── recurring check ───────────────────────────
# WORLD_AGENT_ONLY: cross-agent goals run under an MIND_AGENT env override
# ( Option 3), so $AGENT_DIR already points at the owning agent.
if [[ "$SOURCE" == "world" ]]; then
    SRC_FILE="$WORLD_DIR/aspirations.jsonl"
elif [[ "$SOURCE" == "agent" ]]; then
    SRC_FILE="$AGENT_DIR/aspirations.jsonl"
else
    echo "recurring-close: --source must be 'world' or 'agent' (got: $SOURCE)" >&2
    exit 2
fi

if ! GID="$GOAL_ID" SF="$SRC_FILE" python3 - <<'PYEOF'
import json, os, sys
gid = os.environ["GID"]
sf  = os.environ["SF"]
try:
    with open(sf, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            asp = json.loads(line)
            for g in asp.get("goals", []):
                if g.get("id") == gid:
                    sys.exit(0 if g.get("recurring") else 1)
except Exception as e:
    print(f"[recurring-close] source read failed: {e}", file=sys.stderr)
    sys.exit(1)
sys.exit(1)
PYEOF
then
    echo "recurring-close: goal $GOAL_ID not found or not recurring in $SRC_FILE" >&2
    exit 1
fi

# Both queues can hold this id, as two goals (aspirations.md, Dual-Scope Bootstrap IDs). When this
# session's claim is on the other one (rc 3), the phases below refuse, but the streaks, the spark
# and the counters around them would still move. Any other answer goes on.
if [[ -n "${MIND_SID:-}" ]]; then
    _queue_rc=0
    _queue_why="$(python3 "$SCRIPT_DIR/goal-store-resolve.py" --goal "$GOAL_ID" --source "$SOURCE" \
        --sid "$MIND_SID" 2>&1)" || _queue_rc=$?
    if [[ $_queue_rc -eq 3 ]]; then
        echo "recurring-close: $_queue_why" >&2
        exit 2
    fi
fi

# In a member's home the standing subject goal is asked ONCE for the finding its round owes ().
# BEFORE anything below moves a counter. The same close run again always passes, a stop is never held,
# and any fault of the check asks nothing (body_manners.py finding_ask).
if [[ "$SOURCE" == "world" ]]; then
    FINDING_ASK="$(python3 "$SCRIPT_DIR/body_manners.py" finding-ask "$GOAL_ID" 2>/dev/null)" || FINDING_ASK=""
    if [[ -n "$FINDING_ASK" ]]; then
        echo "recurring-close: $FINDING_ASK" >&2
        exit 3
    fi
fi

# ─────────────────── deliverable-file verification () ───────────────────
# rb-428 class: a recurring skill's deliverable-writing step (e.g. /agent-completion-
# report writing agents/<agent>/COMPLETION-REPORT.md in its Phase 4) is LLM-gated and
# can drift — a close advances lastAchievedAt WITHOUT the named deliverable being
# regenerated (canonical , 2026-07-11: lastAchievedAt bumped, no write touched
# the report). This bash-gated FLAG makes that drift VISIBLE at close time (bash steps
# do not drift, LLM steps do). deliverable-verify.py reads the goal's deliverable_file
# + its CURRENT lastAchievedAt (verify has NOT yet bumped it — this block runs before
# the phases below) and checks mtime > lastAchievedAt. Goals WITHOUT the field verdict
# "skip" → they close exactly as before. FAIL-OPEN + FLAG-ONLY: never blocks a close (a
# false-stale mtime — e.g. an own-cloud stale pull,  — must not gate real
# work). {agent} in the path expands to $MIND_AGENT (a shared recurring goal produces
# a per-agent deliverable — rb-1556). A hard-refuse mode would hook in here.
DELIV_VERDICT="$(python3 "$SCRIPT_DIR/deliverable-verify.py" \
    --goal-id "$GOAL_ID" --source-file "$SRC_FILE" \
    --agent "$MIND_AGENT" --project-root "$PROJECT_ROOT" 2>/dev/null || echo skip)"
case "$DELIV_VERDICT" in
    stale)
        echo "[recurring-close] ⚠ DELIVERABLE NOT REGENERATED: $GOAL_ID is closing (lastAchievedAt about to advance) but its deliverable_file has NOT been modified since the prior close. The skill's deliverable-writing step may have been skipped (rb-428 LLM-abbreviation drift). Close proceeding — this is a FLAG, not a block (g-115-2036)." >&2
        ;;
    missing)
        echo "[recurring-close] ⚠ DELIVERABLE MISSING: $GOAL_ID names a deliverable_file that does not exist on disk — the deliverable was likely never produced. Close proceeding — FLAG only (g-115-2036)." >&2
        ;;
esac
# : on stale/missing, record the verdict DURABLY. The stderr warning
# above is the only signal today and it dies with the close's stdout: measured on
# ZDS (omni, ), after a deliverable_file was added 4 of the next 13
# fires skipped it anyway (30.8% vs 9.4%) and the warning string appeared 0
# times in execution-diary.jsonl. A recurring goal that silently stops producing
# its deliverable is now detectable from the record (owner directive
# 2026-08-11: detection outranks attribution). FLAG-ONLY preserved: the diary
# append and the stamp are best-effort (|| true) and never block the close.
# The stamp itself rides the counter-fields daemon write below (one write per
# close, ) via DELIV_VERDICT in its environment.
if [ "$DELIV_VERDICT" = "stale" ] || [ "$DELIV_VERDICT" = "missing" ]; then
    GID="$GOAL_ID" SF="$SRC_FILE" AG="$MIND_AGENT" PR="$PROJECT_ROOT" VD="$DELIV_VERDICT" python3 - <<'PYEOF' 2>/dev/null | bash "$SCRIPT_DIR/execution-diary.sh" append || true
import datetime, json, os
gid = os.environ.get("GID", "")
sf = os.environ.get("SF", "")
ag = os.environ.get("AG", "")
pr = os.environ.get("PR", "")
vd = os.environ.get("VD", "")
path = ""
mtime = ""
try:
    with open(sf, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            asp = json.loads(line)
            for g in asp.get("goals", []):
                if g.get("id") == gid:
                    d = g.get("deliverable_file") or ""
                    path = d.replace("{agent}", ag)
                    if not os.path.isabs(path):
                        path = os.path.join(pr, path)
                    if os.path.exists(path):
                        mtime = datetime.datetime.fromtimestamp(
                            os.path.getmtime(path)).isoformat()
                    break
            if path:
                break
except Exception:
    pass  # fail-open: a path/mtime read failure must not break the close
content = (f"deliverable-verify verdict={vd} goal={gid} "
           f"path={path or '(unresolved)'} mtime={mtime or '(n/a)'}")
print(json.dumps({"entry_type": "observation", "goal_id": gid,
                  "content": content}))
PYEOF
fi

# ─────────────────────────── loop_state mutation (Block A/B/C/D) ───────────────────────────
# Magic Wand #1 (alpha session-60 reflection, 2026-05-07). Single-writer for
# loop_state mutations during the recurring path. Replaces the LLM-side
# manual patch ("after recurring-close, bump goals_completed, update
# routine_streaks, recompute Block A/B/C") that was the silent-corruption
# class flagged in the magic-wand analysis. Bash now owns:
#
#   - routine_streaks[goal.id] (per-goal anti-drift streak + flip-at-threshold)
#   - signals.routine_streak_global, routine_count_total, productive_streak
#   - signals.consecutive_blocked_sleeps (reset on deep)
#   - goals_completed_this_session, productive_goals_this_session
#
# As of , bash ALSO owns evolutions / last_evolution_at /
# alignment_check_at / aspirations_touched (loop-state-bump-counters.py:
# --goal-id increments alignment+touched every close, --reset-alignment at
# aspirations-select, --evolution-fired at aspirations-evolve), and
# goal-failure-counter.sh owns the circuit-breaker pair (consecutive_goal_failures,
# last_failed_goal_id; loop Phase 5.3/5.5). The only field the LLM still overlays
# is idle_fallback_created (all-blocked) — a narrow slot-specific read-merge-write,
# not a full-slot mirror. Mirrors tree-encoding-drift-gate.sh which is the
# single writer for goals_since_last_tree_update (, rb-428 family).
#
# Stdout is the post-mutation outcome (routine|deep). Block A may flip
# routine → deep when per-goal streak crosses recurring.routine_streak_flip_threshold
# (default 5). Block C may flip again on the global routine ratio. The
# 4 iteration-close phases below use this post-flip outcome so verify /
# state-update / learning-gate see the final classification.
#
# Fail-open: script always exits 0; on error it echoes the caller's claimed
# outcome on stdout. Caller continues with the unflipped outcome — never
# blocks recurring close.
#
# Asked BEFORE the mutation: a repeat of a close this session already landed is no new occurrence.
# It must not advance the streaks here, re-arm the Phase-6 spark, or advance the run counters in
# finalize_counters. The later phases still run: a gate may have refused one of them the first
# time, and repeating this command is how a caller comes back to it. Cost, accepted: a first run
# killed by SIGKILL after verify, before its EXIT trap, keeps its counters one short.

# The store's answer to "did this session close this occurrence?". verify's rc 3 alone is not
# that answer: a sub-call's own rc 3 can pass through it.
_own_close_landed() {
    [[ -n "${GOAL_ID:-}" && -n "${MIND_SID:-}" ]] || return 1
    local verdict
    verdict="$(python3 "$SCRIPT_DIR/goal-store-resolve.py" --goal "$GOAL_ID" --source "${SOURCE:-}" \
        --sid "$MIND_SID" --completed-elsewhere 2>/dev/null)" || true
    [[ "$verdict" == *'"verdict": "completed-by-self"'* ]]
}

ALREADY_CLOSED=0
if _own_close_landed; then
    ALREADY_CLOSED=1
    FINAL_OUTCOME="$ORIGINAL_OUTCOME"
else
FINAL_OUTCOME="$(bash "$SCRIPT_DIR/recurring-loop-state-mutate.sh" \
    --goal-id "$GOAL_ID" --outcome "$OUTCOME" \
    || echo "$ORIGINAL_OUTCOME")"
fi
# Strip whitespace defensively; one-token outcome on stdout per the contract.
FINAL_OUTCOME="$(echo -n "$FINAL_OUTCOME" | tr -d '[:space:]')"
if [[ "$FINAL_OUTCOME" != "routine" && "$FINAL_OUTCOME" != "deep" ]]; then
    echo "[recurring-close] WARN: loop-state-mutate returned unexpected outcome '$FINAL_OUTCOME' — falling back to caller's claim '$ORIGINAL_OUTCOME'" >&2
    FINAL_OUTCOME="$ORIGINAL_OUTCOME"
fi
if [[ "$FINAL_OUTCOME" != "$ORIGINAL_OUTCOME" ]]; then
    echo "[recurring-close] outcome flipped: $ORIGINAL_OUTCOME → $FINAL_OUTCOME (Block A/C reclassification — see recurring-loop-state-mutate stderr summary)" >&2
fi
OUTCOME="$FINAL_OUTCOME"

# ─── Phase-6 sentinel: written HERE, BEFORE the kill window () ─────
# OUTCOME is final on the line above (Block A/C reclassification, L270-282).
# The four iteration-close phases dispatch further below; this sentinel USED
# to be written ~836 lines below, at end-of-script. A SIGTERM at the harness's
# 2-minute Bash ceiling anywhere in that window left the close COMMITTED (or
# PARTIALLY committed) with the sentinel never written — so the stdout
# imperative AND its backstop were lost to ONE event, and Phase 6 was silently
# skipped on a DEEP close. Four detected instances in 11 days, three agents,
# three boxes (07-30 bravo, 08-04 bravo, 08-09 echo, 08-10
# zeta); every one was caught BY HAND, so four is a FLOOR, not a rate.
# Writing here also covers the guard-2357 manual repair route, which re-enters
# iteration-close.sh but never this script — so no second write site is needed.
#
# TRADE-OFF, taken deliberately: if the close later aborts BEFORE committing,
# the sentinel is set for a close that never finished. That costs at most one
# redundant spark (the consumer is one-shot) and de-duplicated by
# spark-fire-dedup. A LOST spark is unbounded and silent. Cheap-and-noisy beats
# free-and-invisible.
#
# Fail-open at every step — must never change MAX_RC or block the close.
write_phase6_sentinel() {
    [[ "${ALREADY_CLOSED:-0}" != "1" ]] || return 0  # a repeat of a landed close owes no new spark
    local _exp _set _payload _existing _verdict
    _exp="$($PYLAUNCH -c "from datetime import datetime, timedelta; print((datetime.now() + timedelta(minutes=60)).isoformat(timespec='seconds'))" 2>/dev/null || true)"
    if [[ -z "$_exp" ]]; then
        echo "[recurring-close] WARN: could not compute expires_at for pending_phase_6_spark (non-fatal)" >&2
        return 0
    fi
    _set="$($PYLAUNCH -c "from datetime import datetime; print(datetime.now().isoformat(timespec='seconds'))" 2>/dev/null || true)"

    # guard-2104 REFUSE-GUARD. This slot is a payload-carrying SINGLE-SLOT
    # sentinel whose payload is derived from THIS close, so it is LOSS-BEARING:
    # an unconditional write silently CANCELS an unconsumed obligation still
    # sitting there, and nothing reports the loss. guard-2104 sanctions MERGE or
    # REFUSE LOUDLY. Refusing is chosen because merging would require the slot to
    # hold a LIST, and five readers consume it as a SINGLE object (aspirations
    # Phase -0.5c.2, spark-fire-dedup.py, orchestrator-entry-battery,
    # _sentinel_registry.py, stale-sentinel-canary.py).
    #
    # NEW PREDICATE (, closing the gap  left open): the
    # guard used to read expires_at ALONE — an expired foreign payload was
    # overwritten freely, which is NARROWER than the consumer. Since 
    # Phase -0.5c.2 asks spark-fire-dedup before it clears an expired DEEP
    # payload, so one that aged out unconsumed (a held spark) is still owed
    # there; overwriting it here cancelled the owed spark with nothing reporting
    # it. The guard now matches the consumer: an expired DEEP foreign payload is
    # overwritten ONLY when spark-fire-dedup holds a record that its spark
    # fired; while it says fire (no record), the guard refuses. A routine
    # foreign payload owes no spark and is still overwritten freely; an
    # unexpired foreign payload still refuses unconditionally. The dedup
    # verdict fails closed to "fire" (refuse) on any error: the safe direction
    # is to keep an obligation alive, never to cancel one on a broken probe.
    _existing="$(bash "$SCRIPT_DIR/wm-read.sh" pending_phase_6_spark --json 2>/dev/null || true)"
    _verdict="$(printf '%s' "$_existing" | GID="$GOAL_ID" SD="$SCRIPT_DIR" PR="$PROJECT_ROOT" AG="$MIND_AGENT" $PYLAUNCH -c '
import json, os, subprocess, sys
from datetime import datetime
raw = sys.stdin.read().strip()
if not raw or raw == "null":
    sys.exit(0)
try:
    d = json.loads(raw)
except Exception:
    sys.exit(0)
if not isinstance(d, dict):
    sys.exit(0)
gid = d.get("goal_id")
if not gid or gid == os.environ["GID"]:
    sys.exit(0)
# : an expired DEEP foreign payload is only safe to overwrite when
# the dedup record says its spark fired. Unexpired foreign payloads still
# refuse unconditionally; expired ROUTINE foreign payloads (and anything whose
# outcome is not deep) owe no spark and are overwritten freely, exactly as
# before this fix — the consumer side (Phase -0.5c.2) clears those on expiry
# without consulting the dedup record either.
exp = d.get("expires_at") or ""
expired = False
if exp:
    try:
        expired = datetime.now() > datetime.fromisoformat(exp)
    except Exception:
        expired = False
if not expired:
    print(gid)
    sys.exit(0)
if d.get("outcome") != "deep":
    sys.exit(0)
set_at = d.get("set_at") or ""
occ = d.get("occurrence_started_at") or ""
prod = d.get("producer") or ""
diary = os.path.join(os.environ.get("PR", ""), "agents",
                     os.environ.get("AG", ""), "session", "execution-diary.jsonl")
cmd = [sys.executable, os.path.join(os.environ["SD"], "spark-fire-dedup.py"),
       "check", gid]
if set_at:
    cmd += ["--sentinel-set-at", set_at]
if occ:
    cmd += ["--occurrence-start", occ]
if prod:
    cmd += ["--producer", prod]
if os.path.exists(diary):
    cmd += ["--diary-file", diary]
cmd += ["--consumed-at", datetime.now().isoformat(timespec="seconds")]
try:
    fired_map = subprocess.run(
        ["bash", os.path.join(os.environ["SD"], "wm-read.sh"),
         "spark_fired_session", "--json"],
        capture_output=True, text=True, timeout=30).stdout
    verdict = subprocess.run(cmd, input=fired_map,
                             capture_output=True, text=True, timeout=30).stdout.strip()
except Exception:
    verdict = "fire"  # fail closed: keep the obligation alive
if verdict != "skip":
    print(gid)  # dedup says fire (or anything other than skip) -> still owed
' 2>/dev/null || true)"
    if [[ -n "$_verdict" ]]; then
        echo "[recurring-close] REFUSING to overwrite pending_phase_6_spark: the slot holds an UNCONSUMED Phase-6 obligation for $_verdict and this close is $GOAL_ID. guard-2104 — overwriting would silently cancel $_verdict's obligation with nothing reporting it. An expired DEEP payload is only overwritten when spark-fire-dedup records that its spark fired (g-115-16199); while the record is absent or says fire the obligation stands. Leaving it intact; $GOAL_ID's Phase 6 rides the stdout imperative at end-of-script." >&2
        return 0
    fi

    # occurrence_started_at () is this occurrence's CLAIM time, the floor
    # spark-fire-dedup.py uses in place of its bounded lookback: a claim rewrites
    # claimed_at fresh and the close pops it only AFTER this write, whereas
    # started is stale or date-only on a recurring goal. Anything unreadable, or
    # not a full timestamp, leaves it empty and the consumer keeps the old window.
    _payload="$(GID="$GOAL_ID" OUT="$OUTCOME" SRC="$SOURCE" SUM="$SUMMARY" EXP="$_exp" SETAT="$_set" SF="$SRC_FILE" SD="$SCRIPT_DIR" $PYLAUNCH -c "
import json, os, sys
from datetime import datetime
started = ''
try:
    sys.path.insert(0, os.environ['SD'])
    import recurring_tally
    claimed = (recurring_tally.read_goal(os.environ['SF'], os.environ['GID']) or {}).get('claimed_at')
    if isinstance(claimed, str) and 'T' in claimed:
        datetime.fromisoformat(claimed)
        started = claimed
except Exception:
    started = ''
print(json.dumps({
    'goal_id':    os.environ['GID'],
    'outcome':    os.environ['OUT'],
    'source':     os.environ['SRC'],
    'summary':    os.environ.get('SUM',''),
    'expires_at': os.environ['EXP'],
    'set_at':     os.environ.get('SETAT',''),
    'occurrence_started_at': started,
}))
" 2>/dev/null || true)"
    if [[ -n "$_payload" ]]; then
        echo "$_payload" | bash "$SCRIPT_DIR/wm-set.sh" pending_phase_6_spark >/dev/null 2>&1 \
            || echo "[recurring-close] WARN: pending_phase_6_spark sentinel write failed (non-fatal — stdout imperative remains as fallback)" >&2
    else
        echo "[recurring-close] WARN: could not build pending_phase_6_spark payload (non-fatal)" >&2
    fi
    return 0
}

write_phase6_sentinel

# ─── close out phase-4-execute () ───────────────────────────────────
# Phase 4's phase-END lives at the tail of the Phase-4 body in the loop digest,
# and the recurring shortcut never walks that far: its terminal imperative sends
# the LLM straight from here to Skill(aspirations-spark) and LOOP_CONTINUE. So on
# the recurring path phase-4-execute got a start and never an end, and phase-4 is
# the one duration worth costing. Measured before this line existed — alpha
# start=6 end=2, bravo start=9 end=4 — while EVERY phase this script wraps
# paired exactly (verify 7/7, state-update 9/9, learning-gate 6/6). That contrast
# is the fingerprint: the gap is precisely the phase nobody emits an end for.
#
# Script-side, not a digest instruction telling the LLM to emit it first: this
# shortcut exists to REMOVE LLM-owned steps from the close, so re-adding one at
# the exact seam would reintroduce the drift the shortcut was built to prevent
# (the  / g-283 signal-mutation rationale).
#
# POSITION IS CONSTRAINED FROM BOTH SIDES — do not move this line:
#   BELOW  — it must precede the first wrapped phase, or the recorded end lands
#            after phase-5-verify's start and the diary is out of order.
#   ABOVE  — it must stay OUT of the span that test_recurring_close_quality_flags.py
#            extracts (the quality-flag array build, up to the first wrapped
#            phase). That test executes the span standalone under `set -u`, and
#            this line references $SCRIPT_DIR and $GOAL_ID, which are unbound in
#            an isolated fragment — placing it there fails all 5 of those tests
#            with "SCRIPT_DIR: unbound variable". Measured, not hypothesised:
#            that is exactly where this line was first written.
#
# AND DO NOT SPELL THE ANCHOR STRINGS IN THIS COMMENT. That test locates its
# span with a plain text.index() on two literals; a comment QUOTING them becomes
# the first match, so the test then extracts and executes this prose instead of
# the real block and reports a nonsense array. Also measured — the first draft
# of this comment named both anchors and broke the same 5 tests a second time,
# by a completely different mechanism than the first. Describing a matcher's
# pattern inside the text it scans is itself a match.
#
# Failure suppressed and `|| true`, mirroring iteration-close.sh::_emit_marker —
# telemetry must never block a close; a broken diary writer is a dev-env bug, not
# a close failure. Arg shape copied from that helper's live call, not from the
# --help text (guard-920); the --note lands in the record's `content` field.
bash "$SCRIPT_DIR/execution-diary.sh" phase-end phase-4-execute \
    --goal "$GOAL_ID" --note "emitted by recurring-close (shortcut path)" \
    >/dev/null 2>&1 || true

# ─────────────────────────── 4 iteration-close phases ───────────────────────────
# verify routes recurring goals through aspirations-complete-by.sh
# (see iteration-close.sh do_verify, IS_RECURRING branch).
#
# Graceful-degradation wrapper (): each phase is run in an isolated
# rc capture so a failure in phase N does NOT abort phases N+1..4. The
# consecutive_routine update at the end still fires so cross-session streaks
# don't silently drift. We track the max rc across phases and exit with that
# at the end (non-zero if ANY phase failed, 0 if all succeeded).
COMMON=(--goal "$GOAL_ID" --source "$SOURCE")
[[ -n "$SUMMARY" ]] && COMMON+=(--summary "$SUMMARY")

MAX_RC=0
PHASE_RESULTS=""
FAILED_PHASES=""       # space-separated names, for the repair imperative ()
FAILED_RETRY_CMDS=""   # one exact retry command per failed phase, newline-separated
# : state for the post-phase counter-block safety net below.
#   COUNTERS_OWED      -- the counters owe an advance. Set from TWO places, and
#                         both are load-bearing: (a) the moment verify lands,
#                         because that is when achievedCount advances and the
#                         split this fix repairs opens; (b) unconditionally once
#                         the four phases have been dispatched, so a run whose
#                         verify FAILED still advances the counters exactly as it
#                         did before this fix. Gating on (a) alone would have
#                         silently changed behaviour on every verify-failed close.
#   COUNTERS_FINALIZED -- one-shot guard; the block is read-modify-write
#                         (current + 1), so a blind re-run double-counts
#   PY_RC              -- consumed at the bottom of this file; pre-seeded so an
#                         early-returning finalize_counters() cannot trip `set -u`
#   INTERVAL_REVIEW    -- : the review finalize_counters renders when
#                         this close's own tuner MOVED the goal's persisted
#                         interval_hours; empty on every close where nothing moved
#   INTERVAL_REVIEW_PRINTED -- set once the terminal region prints the review, so
#                         the EXIT trap prints it only when no terminal form did
COUNTERS_OWED=0
COUNTERS_FINALIZED=0
INTERVAL_REVIEW=""
INTERVAL_REVIEW_PRINTED=0
PY_RC=0

run_phase() {
    local phase_name="$1"; shift
    FAILED_PHASE="$phase_name"  # updated before call; trap reports this if we abort
    local rc=0
    # RECURRING_TALLY_OWNER (): this script writes the five tally
    # counters itself, in its post-phase heredoc below. do_verify grew a
    # worker-only branch that writes the SAME counters -- correct for a worker
    # closing through iteration-close.sh directly, and a DOUBLE-COUNT if it
    # also fired here, because this call is that very do_verify. BODY_ROLE
    # alone does not separate the two: guard-1591 actively instructs agents to
    # close recurring goals with THIS script, so a worker Body following it
    # would arrive here with BODY_ROLE=worker set by the bash hook. Declaring
    # ownership makes the condition exact -- "advance the tally only when
    # nobody else is going to" -- instead of relying on which role happens to
    # be running.
    RECURRING_TALLY_OWNER="recurring-close" bash "$SCRIPT_DIR/iteration-close.sh" "$@" || rc=$?
    if [[ "$phase_name" == "verify" && $rc -eq 3 && "${ALREADY_CLOSED:-0}" == "1" ]]; then
        # verify refuses to repeat a close this session already landed. That is no failure:
        # the repair text below would send the caller to a verify that is refused each time.
        echo "[recurring-close] ${GOAL_ID:-?}: already closed, nothing was written. achievedCount, the streak and the run counters did not move. The steps after verify run again, in case a gate stopped one the first time."
        PHASE_RESULTS+="verify=already-closed "
    elif [[ $rc -ne 0 ]]; then
        echo "[recurring-close] PHASE FAILED: $phase_name (rc=$rc) — continuing to next phase" >&2
        PHASE_RESULTS+="${phase_name}=fail(${rc}) "
        FAILED_PHASES+="${phase_name} "
        # Capture the retry argv FROM THE CALL THAT FAILED rather than
        # reconstructing it in the imperative. The four phases take genuinely
        # different flag sets (verify alone takes --status/--outcome/
        # --override-uncommitted; productivity takes no --goal at all), so a
        # hand-written retry line is one refactor away from naming a shape the
        # script never invokes — guard-920, the same defect class as a
        # regression test pinned to a contract-ideal arg shape. %q quotes each
        # word so a --summary containing spaces survives copy-paste.
        FAILED_RETRY_CMDS+="bash core/scripts/iteration-close.sh $(printf '%q ' "$@")"$'\n'
        [[ $rc -gt $MAX_RC ]] && MAX_RC=$rc
    else
        PHASE_RESULTS+="${phase_name}=ok "
        # Source (a): verify is what advances achievedCount / lastAchievedAt.
        # Once IT lands, the close has happened and the  counters owe an
        # advance whether or not this process survives to run them. This is the
        # setter that covers a kill DURING state-update / learning-gate /
        # productivity, where the achievedCount-vs-counters split is already open
        # ().
        [[ "$phase_name" == "verify" ]] && COUNTERS_OWED=1
    fi
    FAILED_PHASE=""  # clear so trap EXIT doesn't misreport a successful phase
}

# ─── : post-phase counter-block safety net ───
# finalize_counters (defined below, BEFORE the phase dispatch) is the ONLY writer
# of the seven  counter fields. A SIGTERM landing after verify committed
# the close but before the script reached that block dropped all seven silently:
# the goal's achievedCount had advanced while consecutive_routine /
# consecutive_deep / substantive_hits / substantive_runs / pull_signal had not,
# and no `--phase` call can reach the block to repair it.  already
# moved the SENTINEL out of this window (bb3e67c02); this is the remaining
# payload. guard-2592 names the delivery vector: never wrap this script in
# `timeout N`.
#
# Installed HERE, before the dispatch, so the whole post-verify window is
# covered rather than just the tail. Bash allows ONE trap per signal, so this
# REPLACES the FAILED_PHASE-only trap from the top of the file and must keep
# doing that job. The explicit TERM/INT traps make EXIT-trap delivery
# deterministic under a signal instead of version-dependent. `declare -F` is
# load-bearing: this trap can fire before the function definition below has been
# evaluated, and calling a not-yet-defined function would emit a spurious
# "command not found" over the real diagnostic.
_recurring_close_on_exit() {
    local _rc=$?
    # A second TERM or INT must not end the rescue where it stands: the traps below were still
    # armed here, so a kill that signals twice cut it short (). Ignored by this shell
    # and the children it starts from here on; SIGKILL still ends a hung one.
    trap '' TERM INT
    if declare -F finalize_counters >/dev/null 2>&1; then
        # OBSERVABILITY (fresh-eyes on ). Without this line the rescue is
        # UNFALSIFIABLE IN THE FIELD: finalize_counters prints the same
        # `outcome_origin=... consecutive_deep=...` narration on both paths, so no
        # log anywhere distinguishes "the trap saved this close" from "nothing was
        # ever interrupted" -- and the recurrence this fix exists to stop could
        # never be attributed either way. Fires ONLY on the genuine rescue: the
        # counters are owed and the normal path never reached them.
        if [[ "$COUNTERS_FINALIZED" != "1" && "$COUNTERS_OWED" == "1" ]]; then
            echo "[recurring-close] ABORT-PATH FINALIZE (g-115-8668): the normal path never reached the g-317-02 counter block; the EXIT trap is writing all seven fields now. exit_rc=$_rc" >&2
        fi
        finalize_counters || true
        # : a run that dies before any terminal form printed the
        # interval review would drop it. Every terminal form sets
        # INTERVAL_REVIEW_PRINTED first, so a normal exit never repeats it.
        if [[ -n "${INTERVAL_REVIEW:-}" && "${INTERVAL_REVIEW_PRINTED:-0}" != "1" ]]; then
            printf '%s\n' "$INTERVAL_REVIEW" >&2
        fi
    fi
    [[ -n "$FAILED_PHASE" ]] && echo "[recurring-close] ABORT during: $FAILED_PHASE" >&2
    return $_rc
}
trap _recurring_close_on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# ─── : the block below is now a guarded, idempotent function ───
# Called once on the normal path (after the dispatch) and once from the EXIT
# trap installed above. COUNTERS_FINALIZED makes it one-shot per process
# (guard-1185's double-count hazard); COUNTERS_OWED keeps it from firing on a
# run that died before the close committed. Body is unchanged -- it still reads
# post-phase state, which is exactly why the WRITE cannot simply be moved earlier
# the way  moved the sentinel. The DEFINITION is a different matter and
# must sit above the first run_phase (, ): the trap's
# `declare -F` guard is false until this statement has run, so a definition after
# the dispatch left the rescue dead for every kill DURING a phase (no ABORT-PATH
# FINALIZE line, counters unmoved, pull_signal left set). The tests pin the order.
finalize_counters() {
    [[ "$COUNTERS_FINALIZED" == "1" ]] && return 0
    [[ "${ALREADY_CLOSED:-0}" != "1" ]] || return 0  # a repeat of a landed close is no new run
    [[ "$COUNTERS_OWED" == "1" ]] || return 0
    COUNTERS_FINALIZED=1

# ─────────────────────────── consecutive_routine + cargo-cult ───────────────────────────
# OUTCOME_ORIGIN (): derived from caller-side comparison of the
# LLM's claimed outcome (ORIGINAL_OUTCOME) vs the post-mutation outcome
# (FINAL_OUTCOME, now in OUTCOME). When the mutate script's Block A or
# Block C force-flips routine→deep for anti-drift, the resulting "deep"
# outcome is a SESSION-level pattern-matching artifact, NOT a goal-level
# signal that genuine work emerged. Persisting this distinction lets
# auto-contract (cargo-cult-detector.py --contract-mode) count only
# GENUINE deeps in consecutive_deep, breaking the runaway feedback loop
# documented in  /  (interval 1.0h → 0.33h via three
# consecutive forced flips).
#
# origin = "forced-flip" when ORIGINAL=routine AND FINAL=deep
#        = "genuine" otherwise (caller claimed deep, or stayed routine)
#
# Effect on consecutive_deep:
#   genuine deep    → consecutive_deep += 1 (drives auto-contract as before)
#   forced-flip deep → consecutive_deep UNCHANGED (forced flips don't count)
#   routine          → consecutive_deep = 0 (reset on streak break)
if [[ "$OUTCOME" == "deep" && "$ORIGINAL_OUTCOME" == "routine" ]]; then
    OUTCOME_ORIGIN="forced-flip"
else
    OUTCOME_ORIGIN="genuine"
fi

NOW="$(date +%Y-%m-%dT%H:%M:%S)"
# : the heredoc renders an interval-move review into this file; it is
# read back into INTERVAL_REVIEW below and printed before every terminal form.
local _irf
_irf="$(mktemp)" || _irf=""
# Same MSYS conversion as SCRIPT_DIR above (): _platform.sh exports
# MSYS_NO_PATHCONV=1, so a raw /tmp/... would reach Windows Python unconverted.
if [ -n "$_irf" ] && [ "${MSYSTEM:-}" != "" ] && command -v cygpath &>/dev/null; then
    _irf="$(cygpath -m "$_irf")"
fi
# : the heredoc names the counter fields it could not write in this
# file (first line: the names; then one repair command per field), so the PHASE
# FAILURE banner can name them. Empty when every field landed.
local _cff
_cff="$(mktemp)" || _cff=""
if [ -n "$_cff" ] && [ "${MSYSTEM:-}" != "" ] && command -v cygpath &>/dev/null; then
    _cff="$(cygpath -m "$_cff")"
fi
GID="$GOAL_ID" SF="$SRC_FILE" OUTCOME="$OUTCOME" OUTCOME_ORIGIN="$OUTCOME_ORIGIN" SRC_FLAG="$SOURCE" SD="$SCRIPT_DIR" NOW="$NOW" INTERVAL_REVIEW_FILE="$_irf" COUNTER_FAILURE_FILE="$_cff" DELIV_VERDICT="${DELIV_VERDICT:-}" python3 - <<'PYEOF'
import json, os, subprocess, sys
from pathlib import Path
import yaml

gid     = os.environ["GID"]
sf      = os.environ["SF"]
outcome = os.environ["OUTCOME"]
outcome_origin = os.environ["OUTCOME_ORIGIN"]
src     = os.environ["SRC_FLAG"]
sd      = Path(os.environ["SD"])

# Read current consecutive_routine AND consecutive_deep counters. Both default
# to 0 for legacy goals. Errors propagate.
# : ALSO read the lifetime substantive-hit tally. substantive_hits is
# the numerator, substantive_runs the denominator. Both default to 0 for legacy
# goals — substantive_runs is counted from field-introduction (NOT seeded from
# achievedCount) so the lifetime rate the chronic-low detector keys on is never
# poisoned by pre-tracking run history.
current = 0
current_deep = 0
current_sub_hits = 0
current_sub_runs = 0
has_pull_signal = False   # : only CLEAR what is actually set
interval_before = None    # : captured BEFORE either tuner can write it
with open(sf, "r", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        asp = json.loads(line)
        for g in asp.get("goals", []):
            if g.get("id") == gid:
                current = int(g.get("consecutive_routine", 0))
                current_deep = int(g.get("consecutive_deep", 0))
                current_sub_hits = int(g.get("substantive_hits", 0))
                current_sub_runs = int(g.get("substantive_runs", 0))
                has_pull_signal = g.get("pull_signal") is not None
                interval_before = g.get("interval_hours")
                break

new_val = current + 1 if outcome == "routine" else 0
# consecutive_deep is the mirror counter that drives the auto-contract path.
# Only GENUINE deep outcomes advance it; anti-drift forced-flips (Block A/C)
# leave it unchanged so the contract trigger reflects real signal, not the
# session-level pattern-matching defense.
# Pre- logic: new_deep = current_deep + 1 if outcome == "deep" else 0
# Post-fix logic: forced-flips are pinned in place; only routine resets.
if outcome == "deep" and outcome_origin == "genuine":
    new_deep = current_deep + 1
elif outcome == "deep":  # outcome_origin == "forced-flip"
    new_deep = current_deep  # unchanged — forced flips don't count toward contract
else:  # routine
    new_deep = 0

# : lifetime substantive-hit tally. substantive_runs is the denominator
# (advances on EVERY close); substantive_hits is the numerator (GENUINE deep
# only — a forced-flip is the anti-drift mechanism, not real substantive output,
# so it must not inflate the lifetime rate chronic-low detection reads). Mirrors
# the consecutive_deep genuine/forced split above.
new_sub_runs = current_sub_runs + 1
if outcome == "deep" and outcome_origin == "genuine":
    new_sub_hits = current_sub_hits + 1
else:
    new_sub_hits = current_sub_hits

# : every counter field of this close lands through ONE daemon write
# (POST /v1/aspirations/update-goal-fields), not one `update-goal` call per
# field. Each of those calls was a full rewrite of the goal store: up to eight
# per close, which on a versioned object store is eight new versions of the
# hottest key (). The write is all-or-named: ANY field the daemon
# could not confirm fails the close and is NAMED. Before this, only
# consecutive_routine could fail it (), and the first failed write
# dropped every later one ().
sys.path.insert(0, str(sd))
import _rt


def _write_counter_fields(counter_fields):
    """-> (unwritten field names, detail). An empty list means every field was
    confirmed. Never raises: a daemon refusal and an unreachable daemon both
    come back as the fields that did not land."""
    try:
        resp = _rt.aspirations_update_goal_fields(gid, counter_fields, source=src)
    except _rt.RtError as e:
        body = {}
        try:
            body = json.loads(e.body or "")
        except ValueError:
            pass
        if not isinstance(body, dict):
            body = {}
        return list(body.get("unwritten") or counter_fields), body.get("detail") or str(e)
    # The reply must carry every value just written. A 200 over a field the
    # daemon did not apply is the partial-apply-while-printing-success shape
    # (ZDS guard-920), so the client checks it rather than trusting the status.
    persisted = resp.get("goal") or {}
    missing = [n for n, v in counter_fields.items() if persisted.get(n) != v]
    return missing, ("the reply's goal does not carry the value written" if missing else "")


fields = {"consecutive_routine": new_val, "consecutive_deep": new_deep}

# Persist last_outcome_origin on the goal for audit / observability ().
# Overwritten each close. Lets future debugging trace WHY consecutive_deep
# stalled or advanced without diving into stderr logs from prior sessions.
# Only meaningful when outcome=deep; for routine closes we still write
# "genuine" (the natural state — no flip happened, the LLM's routine claim
# was honored).
fields["last_outcome_origin"] = outcome_origin

# : persist the deliverable-verify verdict of THIS close so a
# stale/missing deliverable is readable from the goal record itself, not just
# from the diary the block above appends. Stamped on EVERY close with a real
# verdict (skip/advanced/stale/missing) — the counter of skip-closes is the
# chronic-drift signal. Verdict is empty only when deliverable-verify.py was
# unreachable (fail-open path echoed "skip" there, so that is also a real
# verdict); the field is never written as empty.
_deliv_verdict = os.environ.get("DELIV_VERDICT", "")
if _deliv_verdict:
    fields["last_deliverable_verdict"] = _deliv_verdict

# : persist the lifetime substantive-hit tally — the WRITER half of the
# chronic-low detector (reader is cargo-cult-detector.py _score_recurring /
# cmd_audit_all). Writer+reader ship together; reader-without-writer is the
# retired-Path-A trap.
fields["substantive_runs"] = new_sub_runs
if new_sub_hits != current_sub_hits:
    # A GENUINE deep advanced the tally — write the count + stamp the last-catch
    # timestamp (R1 'last catch'). NOW is local system time, passed via env.
    fields["substantive_hits"] = new_sub_hits
    fields["last_substantive_at"] = os.environ["NOW"]

# : CLEAR the dependency-pull signal on close. This goal has now RUN,
# so whatever the producer pulled it for has been consumed; leaving the signal
# set would re-boost it on the very next selection.
#
# NULL, NEVER KEY REMOVAL. Measured against coordination_merge._merge_goal: a
# clear by removing the key is RESURRECTED by the cross-box merge even when the
# clearer is strictly newer, while a null clear survives whenever the clearer is
# the newer write. See goal-schemas.md "THE CLEAR IS FRAGILE".
#
# GATED ON has_pull_signal, and that gate is load-bearing rather than an
# optimisation: recurring-close runs on EVERY recurring goal, so an
# unconditional write would stamp `pull_signal: null` onto every recurring
# record in the store — turning a field ~no goal carries into a field ~every
# goal carries, and destroying the "absence is the no-op path" property the
# consumer's no-regression argument rests on.
#
# It rides the SAME one write as the counters (), so a clear the
# daemon could not confirm fails the close and is named like any other field.
# The consumer does not depend on it landing: max_age_hours ages the signal out
# on its own.
if has_pull_signal:
    fields["pull_signal"] = None

unwritten, write_detail = _write_counter_fields(fields)
if unwritten:
    print(f"[recurring-close] COUNTER WRITE FAILED for {gid}: unwritten fields: "
          f"{', '.join(unwritten)} — {write_detail}", file=sys.stderr)
    # Hand the names and one exact repair command per field to the bash side, so
    # the PHASE FAILURE banner names them. The values are the ones this close
    # computed; each is absolute (not current+1), so a repair cannot double-count.
    failure_file = os.environ.get("COUNTER_FAILURE_FILE", "")
    if failure_file:
        import shlex
        retry = [
            "bash core/scripts/aspirations-update-goal.sh --source %s %s %s %s" % (
                src, gid, n, "null" if fields[n] is None else shlex.quote(str(fields[n])))
            for n in unwritten if n in fields]
        try:
            with open(failure_file, "w", encoding="utf-8") as ff:
                ff.write(",".join(unwritten) + "\n" + "\n".join(retry) + "\n")
        except OSError as e:
            print(f"[recurring-close] counter failure file unwritable ({e}); the "
                  f"banner will not name the fields", file=sys.stderr)
    sys.exit(1)
if has_pull_signal:
    print(f"[recurring-close] {gid}: pull_signal CLEARED (null, not key removal)", file=sys.stderr)

# Surface the decision so the loop's stderr stream captures it. Mirrors the
# Block A/C flip notification line above (line ~192).
# : report the PERSISTED state, never the INTENDED one. A close's
# output is a CLAIM about the store, and a reader trusting it is reading the
# claim, not the record (guard-3826). The counter write above is all-or-fatal
# and its reply was checked against every value, so reaching this line means
# consecutive_deep read back as written; a failed write never gets here.
if outcome == "deep":
    print(
        f"[recurring-close] {gid}: outcome_origin={outcome_origin} "
        f"consecutive_deep={current_deep}→{new_deep} "
        f"(genuine-deeps advance counter; forced-flips pin it; routine resets)",
        file=sys.stderr,
    )

import _paths
with open(_paths.CONFIG_DIR / "aspirations.yaml", encoding="utf-8") as cf:
    cfg = yaml.safe_load(cf) or {}
threshold = int(cfg["recurring"]["cargo_cult_threshold"])
tuner = None  # : (name, streak) of a tuner below that can write interval_hours

print(f"[recurring-close] {gid}: outcome={outcome} consecutive_routine={new_val} threshold={threshold}")

if outcome == "routine" and new_val >= threshold:
    # Change 3: batch-mode routing. When cargo_cult.batch_audit_dedupe_hours
    # is set, run --audit-all instead of the per-goal path. One sweep over ALL
    # recurring goals replaces N individual filings — collapses symptom-chasing.
    #
    # No dedupe check here (). The detector's _recent_audit_all_batch
    # is the only one: it skips the filing while a batch is open at any age, or
    # was created or closed within cargo_cult.audit_all_batch_dedup_hours, and
    # exits 0 either way. A creation-age copy lived here until 2026-10-28; with
    # both checks testing creation age, a batch left open past the window
    # stopped suppressing on both sides at once.
    batch_hours = float((cfg.get("cargo_cult") or {}).get("batch_audit_dedupe_hours", 0))

    def _reset_counter():
        # A SECOND write by design: the batch audit below reads the streak this
        # close just wrote, so the reset cannot be folded into that write.
        unwritten, reset_detail = _write_counter_fields({"consecutive_routine": 0})
        if unwritten:
            # Non-fatal: next cycle's dedupe (or audit) catches repeat firings.
            # Surface the failure so it isn't invisible.
            print(f"[recurring-close] consecutive_routine reset failed: "
                  f"{reset_detail}", file=sys.stderr)

    if batch_hours > 0:
        # Run the batch audit instead of per-goal; it decides whether to file.
        det = subprocess.run(
            [sys.executable, str(sd / "cargo-cult-detector.py"),
             "--audit-all"],
            capture_output=True, text=True, encoding="utf-8",
        )
        if det.returncode == 0:
            if det.stdout.strip():
                print(det.stdout.strip())
            # Still reset THIS goal's counter — the batch, new or outstanding,
            # covers all, and the counter must not re-trigger before review.
            _reset_counter()
        else:
            print(f"[recurring-close] cargo-cult-detector --audit-all failed: "
                  f"{det.stderr}", file=sys.stderr)
    else:
        # Legacy per-goal path (batch_audit_dedupe_hours=0 or missing).
        tuner = ("auto-extend", f"consecutive_routine={new_val}")
        det = subprocess.run(
            [sys.executable, str(sd / "cargo-cult-detector.py"), gid, "--source", src],
            capture_output=True, text=True, encoding="utf-8",
        )
        if det.returncode == 0:
            if det.stdout.strip():
                print(det.stdout.strip())
        else:
            print(f"[recurring-close] cargo-cult-detector failed: {det.stderr}",
                  file=sys.stderr)

# Auto-contract path: when consecutive_deep crosses threshold, the recurring
# goal's cadence is too loose — shrink it. Symmetric to the cargo-cult
# auto-extend above. Origin: LifingPolls plan item 4 (2026-05-08).
contract_threshold = int(cfg["recurring"].get(
    "deep_streak_contract_threshold", 3))
if outcome == "deep" and new_deep >= contract_threshold:
    tuner = ("auto-contract", f"consecutive_deep={new_deep}")
    det = subprocess.run(
        [sys.executable, str(sd / "cargo-cult-detector.py"), gid,
         "--source", src, "--contract-mode"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if det.returncode == 0:
        if det.stdout.strip():
            print(det.stdout.strip())
    else:
        print(f"[recurring-close] cargo-cult-detector --contract-mode "
              f"failed: {det.stderr}", file=sys.stderr)

# ─── : the READER for the two tuners above ───
# Each tuner prints one line when it moves interval_hours, and nothing consumed
# it: a directive-set cadence was lowered and restored by hand three times,
# caught only when an agent happened to read a long close's stdout. So compare
# the PERSISTED value across the tuner step (never the detector's wording: a
# write whose line never printed would pass unseen) and hand bash a review that
# it prints before every terminal form, with the NEXT ACTION line pointing at
# it. Two questions, because a contraction can be wrong for two independent
# reasons and the interval_pinned_by pin answers only the first.
# Fail-open: the review can never break the close it rides on (guard-142).
if tuner is not None:
    name, streak = tuner
    try:
        found, interval_after, original_after = False, None, None
        with open(sf, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                for g in json.loads(line).get("goals", []):
                    if g.get("id") == gid:
                        found = True
                        interval_after = g.get("interval_hours")
                        original_after = g.get("original_interval_hours")
                        break
                if found:
                    break
    except Exception as e:
        print(f"[recurring-close] interval review SKIPPED for {gid}: could not "
              f"re-read the store after {name} ({e})", file=sys.stderr)
    else:
        def _num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        b, a = _num(interval_before), _num(interval_after)
        if not found or b is None or a is None:
            print(f"[recurring-close] interval review SKIPPED for {gid}: no numeric "
                  f"interval_hours to compare across {name} (before="
                  f"{interval_before!r}, after={interval_after!r}, found={found})",
                  file=sys.stderr)
        elif a != b:
            orig = original_after if original_after is not None else "unset"
            lines = [
                f"⚠ INTERVAL MOVED — {gid} interval_hours {interval_before}h -> "
                f"{interval_after}h across this close's {name} step ({streak}, "
                f"original_interval_hours={orig}). A tuner changed a cadence and "
                f"nothing else reads this (g-115-6612): answer before you leave "
                f"this close.",
                f"  Q1: was {interval_before}h a HUMAN decision (a directive, a user "
                f"ruling)? YES -> restore it AND pin it: set interval_pinned_by to "
                f"that directive's id, which both tuners refuse to cross.",
            ]
            if name == "auto-contract":
                lines.append(
                    "  Q2 (guard-3060): if this goal had been the ONLY thing you did, "
                    "would its OWN reading have taught you anything new? NO -> the "
                    "deep streak belonged to the iteration around it, not to this "
                    "goal (guard-2406): restore.")
            lines.append(
                f"  Restore: bash core/scripts/aspirations-update-goal.sh --source "
                f"{src} {gid} interval_hours {interval_before}")
            lines.append("  Otherwise the tuner was right: change nothing.")
            review = "\n".join(f"[recurring-close] {l}" for l in lines)
            wrote = False
            review_file = os.environ.get("INTERVAL_REVIEW_FILE", "")
            if review_file:
                try:
                    with open(review_file, "w", encoding="utf-8") as rf:
                        rf.write(review + "\n")
                    wrote = True
                except OSError as e:
                    print(f"[recurring-close] interval review file unwritable "
                          f"({e}); printing it here instead", file=sys.stderr)
            if not wrote:
                print(review)
PYEOF
PY_RC=$?
if [[ -n "$_irf" ]]; then
    INTERVAL_REVIEW="$(cat "$_irf")"
    rm -f "$_irf"
fi
if [[ -n "$_cff" ]]; then
    if [[ -s "$_cff" ]]; then
        # Not a phase, so it has no retry argv of its own: the heredoc wrote one
        # exact repair command per unwritten field, and those join the list the
        # banner prints under "Re-run ONLY the failed phase(s)".
        FAILED_PHASES+="counters[$(head -n 1 "$_cff")] "
        PHASE_RESULTS+="counters=fail(${PY_RC}) "
        FAILED_RETRY_CMDS+="$(tail -n +2 "$_cff")"$'\n'
    fi
    rm -f "$_cff"
fi
}

# Build verify-specific arg array — only this phase consumes
# --override-uncommitted (per iteration-close.sh do_verify gating in b13325b:
# the flag is only forwarded to aspirations-update-goal.sh when status=completed).
# Empty OVERRIDE_UNCOMMITTED preserves normal gate enforcement.
VERIFY_EXTRA=()
[[ -n "$OVERRIDE_UNCOMMITTED" ]] && VERIFY_EXTRA+=(--override-uncommitted "$OVERRIDE_UNCOMMITTED")
[[ -n "$OVERRIDE_DOMAIN_SUITE" ]] && VERIFY_EXTRA+=(--override-domain-suite "$OVERRIDE_DOMAIN_SUITE")
[[ "${RECORD_FAILURE:-}" == "true" ]] && VERIFY_EXTRA+=(--record-failure)

# Build state-update-specific arg array — only this phase consumes the four
# § STATE-UPDATE quality flags (). Each is appended only when the
# caller supplied it, so an omitted flag leaves iteration-close.sh at exactly
# its argparse default and the pre-existing behavior is byte-identical.
# Deliberately NOT added to COMMON: verify and learning-gate reject unknown
# flags, so a COMMON-level add would break every recurring close.
# The Phase 4.26 override () rides here too: do_state_update hands it
# to phase-4-26-gate.sh, which runs BEFORE journal-append and iteration-commit,
# so a pass fires them once. iteration-close's parser knows it on every phase but
# only state-update consumes it, so COMMON would hand it to phases that ignore it.
STATE_EXTRA=()
[[ "$TREE_UPDATED" == "true" ]]          && STATE_EXTRA+=(--tree-updated)
[[ "$TREE_UPDATED_OVERRIDE" == "true" ]] && STATE_EXTRA+=(--tree-updated-override)
[[ -n "$ARTIFACTS_COUNT" ]]              && STATE_EXTRA+=(--artifacts-count "$ARTIFACTS_COUNT")
[[ -n "$ENCODING_SCORE" ]]               && STATE_EXTRA+=(--encoding-score "$ENCODING_SCORE")
[[ -n "$FINDINGS_COUNT" ]]               && STATE_EXTRA+=(--findings-count "$FINDINGS_COUNT")
[[ -n "$NO_RETRIEVAL_APPLICABLE" ]]      && STATE_EXTRA+=(--no-retrieval-applicable "$NO_RETRIEVAL_APPLICABLE")

run_phase verify           --phase verify           "${COMMON[@]}" --status completed --outcome "$OUTCOME" "${VERIFY_EXTRA[@]}"
run_phase state-update     --phase state-update     "${COMMON[@]}" --outcome "$OUTCOME" "${STATE_EXTRA[@]}"

# ─── force_tree_encoding bypass-consumer (, follow-up rb-911 / ) ───
# tree-encoding-drift-gate.py fires inside iteration-close state-update and writes
# force_tree_encoding="true" when goals_since_last_tree_update crosses threshold.
# Its only consumer is aspirations-state-update SKILL.md Step 8 (LLM-side) — which
# this recurring-close shortcut BYPASSES by design. Without this hook, the sentinel
# accumulates "true" on recurring-only sessions and the per-goal encoding-quality
# override never fires for them. We log + clear so the next non-recurring deep
# goal doesn't inherit a stale signal (or worse, treat it as a fresh trigger).
# force_tree_maintain (paired sentinel) is consumed independently by precheck
# Phase 0-pre; only force_tree_encoding needs this bypass-consumer.
FTE_VAL="$(bash "$SCRIPT_DIR/wm-read.sh" force_tree_encoding 2>/dev/null || echo null)"
# wm-read returns the JSON-encoded value; "true" string vs JSON true. Match both.
if [[ "$FTE_VAL" == '"true"' || "$FTE_VAL" == 'true' ]]; then
    NOW_ISO="$(date +%Y-%m-%dT%H:%M:%S)"
    # Journal a short observation so the bypass is auditable. journal-add.sh
    # takes JSON on stdin (the argv form was silently failing).
    printf '{"date":"%s","entry_type":"observation","goal_id":"%s","content":"recurring-close force_tree_encoding bypass-consume: sentinel was set by tree-encoding-drift-gate during state-update but Step 8 was skipped (recurring-close shortcut). force_tree_maintain backstops global tree maintenance; per-goal encoding override is logged here and sentinel cleared so non-recurring goals do not inherit stale signal."}' \
        "$NOW_ISO" "$GOAL_ID" \
        | bash "$SCRIPT_DIR/journal-add.sh" >/dev/null 2>&1 \
        || echo "[recurring-close] WARN: force_tree_encoding bypass-journal-append failed (non-fatal)" >&2
    # Clear sentinel — same semantics as aspirations-state-update SKILL.md Step 8.
    echo '"false"' | bash "$SCRIPT_DIR/wm-set.sh" force_tree_encoding >/dev/null 2>&1 \
        || echo "[recurring-close] WARN: force_tree_encoding clear failed (non-fatal — next iteration will re-clear)" >&2
    echo "[recurring-close] force_tree_encoding bypass-consumed for recurring goal $GOAL_ID (cleared; per-goal encoding override n/a on recurring path)" >&2
fi
# ─── end force_tree_encoding bypass-consumer ───

run_phase learning-gate    --phase learning-gate    "${COMMON[@]}" --outcome "$OUTCOME"
run_phase productivity     --phase productivity-check

echo "[recurring-close] phases: $PHASE_RESULTS" >&2

# Source (b): the dispatch finished. Before  the counter block ran
# unconditionally from here regardless of any phase's rc, so this assignment is
# what keeps a verify-FAILED close advancing its counters exactly as it always
# did. Without it, gating on source (a) alone would have been a silent behaviour
# change on a path this goal never set out to touch.
COUNTERS_OWED=1

# Normal path: run it here, exactly where it always ran. The EXIT trap's call is
# a no-op after this (COUNTERS_FINALIZED), so a completed run advances each
# counter exactly once.
finalize_counters

# In a member's home the standing subject goal may come back before its clock (). AFTER
# finalize_counters: that step clears the goal's pull_signal, and this may set a fresh one.
python3 "$SCRIPT_DIR/standing-goal-recall.py" || true

# ─────────────────────────── Phase 4.25 enforcement () ───────────────────────────
# Per-goal experience-staleness check for deep-outcome recurring goals.
# Closes the LLM-residue gap diagnosed in : Phase 4.25 (experience
# archival) is LLM-driven and gets forgotten under the recurring-close
# shortcut. The existing rb-428 backstop (experience-staleness-check.sh)
# fires at 12h global staleness — too lax for high-value events.
#
# This block fires for deep outcomes only. If alpha/experience.jsonl has
# no entry matching this goal_id within the last 30 minutes, set
# force_experience_archival WM sentinel. Phase 0-pre2 of next iteration's
# precheck (aspirations-precheck) consumes the sentinel and forces the LLM
# to retro-compose. Per-goal granularity, event-driven (vs time-driven).
#
# Fail-open: any exception → silently exit (no sentinel set). The 12h
# global backstop catches anything this misses.
GID="$GOAL_ID" OUTCOME="$OUTCOME" ORIGINAL_OUTCOME="$ORIGINAL_OUTCOME" PR="$PROJECT_ROOT" SD="$SCRIPT_DIR" python3 - <<'PYEOF' || true
import json, os, sys, subprocess
from datetime import datetime, timedelta
from pathlib import Path

outcome = os.environ.get("OUTCOME", "")
original_outcome = os.environ.get("ORIGINAL_OUTCOME", "")
gid = os.environ.get("GID", "")
pr = os.environ.get("PR", "")
sd = os.environ.get("SD", "")
if outcome != "deep" or not gid or not sd:
    sys.exit(0)

# : suppress canary on forced-flip + empty signal.
# When recurring-loop-state-mutate.py flips routine→deep via Block A/C
# (per-goal streak >= flip_threshold, global routine_streak_global >=
# global_ceiling (default 5; was 8 before 2026-05-12), or session ratio
# >80%), the canary's premise "deep close implies
# substantive work missing from experience.jsonl" is wrong. The flip
# itself is the documentation; placeholder entries that just record
# "the flip happened" duplicate routine_streaks / signals / journal.
# Skip the canary when ALL of:
#   - original_outcome == "routine" AND outcome == "deep" (forced flip)
#   - encoding_queue is empty (no encoding work signals depth — also
#     proxies for hypothesis-resolution and pipeline-unreflected items
#     because those route through encoding_queue upstream)
#   - sensory_buffer is empty (no perception backlog signals depth)
# Fail-closed on signal-check errors: when any wm-read fails, the
# canary RUNS (existing default). Suppression requires positive
# evidence that signals are empty.
if original_outcome == "routine" and outcome == "deep":
    # Use wm-read.sh (daemon-aware wrapper) — wm.py CLI no longer has a
    # `read` subcommand (deleted in the 2026-05-14 daemon-only migration).
    # Reading via the wrapper routes through /v1/wm/read so the canary
    # actually sees the live WM. Fail-closed: any non-zero subprocess rc
    # or JSON parse error sets the value to None and the canary RUNS.
    wm_read = Path(sd) / "wm-read.sh" if sd else None
    suppress = False
    if wm_read and wm_read.exists():
        def _read_slot(name):
            try:
                r = subprocess.run(
                    ["bash", str(wm_read), name, "--json"],
                    capture_output=True, text=True, timeout=5,
                )
                if r.returncode != 0:
                    return None  # fail-closed
                raw = (r.stdout or "").strip()
                if not raw or raw == "null":
                    return []
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return None  # fail-closed
            except Exception:
                return None  # fail-closed
        eq = _read_slot("encoding_queue")
        sb = _read_slot("sensory_buffer")
        if (
            isinstance(eq, list) and len(eq) == 0
            and isinstance(sb, list) and len(sb) == 0
        ):
            suppress = True
    if suppress:
        print(
            f"[recurring-close] g-115-634: forced-flip "
            f"{original_outcome}->{outcome} with empty encoding_queue + "
            f"sensory_buffer — suppressing canary for {gid}",
            file=sys.stderr,
        )
        sys.exit(0)

    # : substantive-artifact probe (second-layer suppression).
    # When the empty-WM check () did not fire (some buffer was
    # non-empty from earlier work this session), the canary still fires
    # unnecessarily if the just-closed iteration produced no new artifact.
    # Probe four artifact types in a tight time window (default 90s back):
    # tree node .md write, new goal filed, non-status board post,
    # pipeline-meta mtime change. ALL FOUR negative → suppress.
    # Config knobs (core/config/aspirations.yaml recurring:):
    #   cargo_cult_suppress_no_artifact (default true) — gate this layer
    #   cargo_cult_artifact_window_seconds (default 90) — probe window
    # Fail-open: any probe error → sentinel fires as normal (the 12h
    # global staleness backstop catches anything the probe misses).
    try:
        import yaml as _yaml_g_115_1089
        sys.path.insert(0, sd)
        import _paths as _paths_g_115_1089
        _cfg_path = _paths_g_115_1089.CONFIG_DIR / "aspirations.yaml"
        _recurring_cfg = {}
        try:
            with open(_cfg_path, encoding="utf-8") as _cf:
                _recurring_cfg = (_yaml_g_115_1089.safe_load(_cf) or {}).get("recurring", {}) or {}
        except Exception:
            pass
        _cfg_enabled = bool(_recurring_cfg.get("cargo_cult_suppress_no_artifact", True))
        _window_seconds = int(_recurring_cfg.get("cargo_cult_artifact_window_seconds", 90))
        if _cfg_enabled:
            _now_ts = datetime.now()
            _cutoff = _now_ts - timedelta(seconds=_window_seconds)
            _world_dir_probe = _paths_g_115_1089.WORLD_DIR
            _agent_name = os.environ.get("MIND_AGENT", "")
            _agent_dir_probe = _paths_g_115_1089.AGENT_DIR
            _substantive = False
            _reason = "no substantive artifact"
            # 1. Tree node .md file edited in window
            _tree_dir = _world_dir_probe / "knowledge" / "tree"
            if _tree_dir.exists():
                for _p in _tree_dir.rglob("*.md"):
                    try:
                        if datetime.fromtimestamp(_p.stat().st_mtime) > _cutoff:
                            _substantive = True
                            _reason = f"tree-md:{_p.name}"
                            break
                    except Exception:
                        continue
            # 2. New goal in world + agent aspirations
            if not _substantive:
                for _asp_path in (_world_dir_probe / "aspirations.jsonl",
                                  _agent_dir_probe / "aspirations.jsonl"):
                    if not _asp_path.exists():
                        continue
                    try:
                        for _line in _asp_path.read_text(encoding="utf-8").splitlines()[-200:]:
                            _line = _line.strip()
                            if not _line:
                                continue
                            try:
                                _rec = json.loads(_line)
                            except json.JSONDecodeError:
                                continue
                            for _g in (_rec.get("goals") or []):
                                _ts = _g.get("created_at") or _rec.get("updated_at")
                                if not _ts:
                                    continue
                                try:
                                    if datetime.fromisoformat(_ts) > _cutoff:
                                        _substantive = True
                                        _reason = f"goal:{_g.get('id')}"
                                        break
                                except ValueError:
                                    continue
                            if _substantive:
                                break
                    except Exception:
                        continue
                    if _substantive:
                        break
            # 3. Non-status board post by this agent
            if not _substantive:
                _board_dir = _world_dir_probe / "board"
                if _board_dir.exists():
                    for _jl in _board_dir.glob("*.jsonl"):
                        try:
                            for _line in _jl.read_text(encoding="utf-8").splitlines()[-50:]:
                                _line = _line.strip()
                                if not _line:
                                    continue
                                try:
                                    _m = json.loads(_line)
                                except json.JSONDecodeError:
                                    continue
                                if _m.get("author") != _agent_name:
                                    continue
                                if _m.get("type") == "status":
                                    continue
                                _ts = _m.get("timestamp", "")
                                try:
                                    if datetime.fromisoformat(_ts) > _cutoff:
                                        _substantive = True
                                        _reason = f"board:{_m.get('id')}"
                                        break
                                except ValueError:
                                    continue
                            if _substantive:
                                break
                        except Exception:
                            continue
            # 4. Pipeline state change (cheap proxy: pipeline.jsonl OR pipeline-meta.json mtime).
            #    rb-1203 / : pipeline-add.sh writes pipeline.jsonl directly without
            #    touching pipeline-meta.json mtime (only pipeline-recompute-meta.sh refreshes
            #    meta), so checking meta alone missed in-window hypothesis filings and the
            #    canary suppressed genuinely-productive forced-flips. Probe pipeline.jsonl first.
            if not _substantive:
                for _pf, _rsn in (
                    (_world_dir_probe / "pipeline.jsonl", "pipeline-jsonl-updated"),
                    (_world_dir_probe / "pipeline-meta.json", "pipeline-meta-updated"),
                ):
                    try:
                        if _pf.exists() and datetime.fromtimestamp(_pf.stat().st_mtime) > _cutoff:
                            _substantive = True
                            _reason = _rsn
                            break
                    except Exception:
                        pass
            if not _substantive:
                print(
                    f"[recurring-close] g-115-1089: forced-flip "
                    f"{original_outcome}->{outcome} with {_reason} — "
                    f"suppressing canary for {gid}",
                    file=sys.stderr,
                )
                sys.exit(0)
    except Exception as _e:
        # Fail-open: artifact probe error must NOT block sentinel writing.
        print(
            f"[recurring-close] g-115-1089: artifact probe error — {_e}",
            file=sys.stderr,
        )

# Project root via _paths
sys.path.insert(0, sd)
try:
    import _paths
except Exception:
    sys.exit(0)

agent_dir = _paths.AGENT_DIR
if not agent_dir:
    sys.exit(0)

# The per-goal check itself now lives in core/scripts/per-goal-experience-check.py
# (), so the NON-recurring close path can run the identical logic —
# iteration-close.sh do_state_update calls the same helper. Everything above this
# line is recurring-ONLY (the Block A/C forced-flip suppressions need
# ORIGINAL_OUTCOME, which only this path has) and deliberately stays here.
#
# guard-2015: this file keeps NO copy of the extracted logic. A left-behind fork
# stops receiving the shared helper's later hardening, and readers who follow the
# helper's "extracted from recurring-close.sh" header would land on the stale one.
#
# 'trigger' says postflip-deep to make explicit that this fires on the
# POST-Block-A/C-flip outcome, not the caller's original CLI outcome;
# 'original_outcome' carries the caller's CLI arg so consumers can distinguish
# 'caller asked for deep' from 'system flipped routine->deep' ( /
# ). Both travel to the helper as flags — the payload shape Phase
# 0-pre2 consumes is unchanged.
#
# Degradation is VISIBLE, not swallowed. The helper always exits 0 and reports
# its own skips on stderr; this wrapper covers the case the helper cannot report
# on — never being reached at all (missing file, interpreter failure, timeout).
_helper = Path(sd) / "per-goal-experience-check.py"
if not _helper.exists():
    print(f"[recurring-close] WARN: per-goal experience check missing at {_helper} — Phase 4.25 enforcement SKIPPED for {gid}", file=sys.stderr)
else:
    try:
        _r = subprocess.run(
            [
                sys.executable, str(_helper),
                "--goal-id", gid,
                "--trigger", "recurring-close-postflip-deep-no-recent-entry",
                "--original-outcome", original_outcome,
            ],
            capture_output=True, text=True, timeout=30,
        )
        if _r.stderr:
            sys.stderr.write(_r.stderr)
        if _r.returncode != 0:
            print(f"[recurring-close] WARN: per-goal experience check exited rc={_r.returncode} for {gid}", file=sys.stderr)
    except Exception as _e:
        print(f"[recurring-close] WARN: per-goal experience check failed ({_e}) — Phase 4.25 enforcement SKIPPED for {gid}", file=sys.stderr)
PYEOF

# Streak-break reflector: convert any signals emitted by complete_by into
# Investigate goals on the parent aspiration. Fail-silent — a reflector
# error must not propagate to MAX_RC because the recurring close itself
# succeeded. Origin: LifingPolls plan item 1 (2026-05-08).
#
# : "fail-silent" must not mean "fail-invisible". The rc used to be
# swallowed by `|| true`, so a reflector that crashed every close left no trace
# anywhere. The rc is now captured and, when non-zero, appended to the
# execution diary as one observation. Still flag-only: the close proceeds, the
# diary append is best-effort (|| true), MAX_RC is untouched.
SBR_OUT=$(mktemp)
SBR_RC=0
python3 "$SCRIPT_DIR/streak-break-reflector.py" --agent "$MIND_AGENT" \
    >"$SBR_OUT" 2>&1 || SBR_RC=$?
if [ "$SBR_RC" -ne 0 ]; then
    # : the heredoc is expanded by the OUTER shell (it travels as the
    # stdin feed, not as the child's environment), so the values must be visible
    # HERE. A `VAR=.. bash` prefix only sets them for the child process; it does
    # NOT export them to the heredoc body. Export first, then interpolate.
    export SBR_GID="$GOAL_ID" SBR_R="$SBR_RC" SBR_AG="$MIND_AGENT"
    bash "$SCRIPT_DIR/execution-diary.sh" append \
        <<EOF || true
{"entry_type": "observation", "goal_id": "$SBR_GID", "content": "streak-break reflector failed step=streak-break-reflector.py agent=$SBR_AG rc=$SBR_R — signals from complete_by were not converted (g-115-11006)"}
EOF
fi
if [ -s "$SBR_OUT" ]; then
    cat "$SBR_OUT"
fi
rm -f "$SBR_OUT"

# Propagate phase failures + consecutive_routine-update failure to caller.
# MAX_RC reflects the worst phase outcome; PY_RC reflects the inline Python
# block (consecutive_routine update or cargo-cult-detector). Either non-zero
# is a partial failure the caller should see.
if [[ $PY_RC -gt $MAX_RC ]]; then
    MAX_RC=$PY_RC
fi

# Loop-continuity imperative (session 58 alpha-stopping incident). recurring-close
# calls iteration-close --phase productivity-check internally (which also emits an
# imperative), but the cargo-cult-detector Python block above runs AFTER that and
# becomes the TRUE terminal output seen by the LLM. Re-emit the imperative here so
# the last lines in this tool call's stdout are the contract, not detector status.
#
# Outcome-aware terminal imperative (, Option C from  investigation).
# recurring-close.sh wraps Phase 5/8/12 (verify/state-update/learning-gate +
# productivity-check) but does NOT wrap Phase 6 (aspirations-spark). The loop
# orchestrator's skip rule says spark fires whenever outcome_class == deep.
# Without an outcome-aware imperative here, deep-outcome recurring closures
# silently bypass Phase 6 — the same docs-vs-impl drift class universal RB
# "Docs-vs-impl drift in framework shortcut wrappers" was filed against.
# ─── Phase-6 sentinel: NO LONGER WRITTEN HERE () ───────────────────
# The write moved to write_phase6_sentinel(), called immediately after OUTCOME
# is finalized near the top of this script. It used to sit here, 836 lines past
# the outcome flip, so a SIGTERM at the harness's 2-minute Bash ceiling anywhere
# in that window lost BOTH the stdout imperative below AND its sentinel backstop
# to a single event, and Phase 6 was silently skipped on a DEEP close.
# Do NOT re-add a write here: a second write site on this slot would be exactly
# the guard-2104 loss-bearing overwrite of whatever the early write — or a peer
# close — legitimately put there.

# INTERVAL-MOVE REVIEW (). finalize_counters fills INTERVAL_REVIEW only
# when this close's own tuner MOVED the goal's persisted interval_hours. It prints
# ONCE, here, ahead of the landing check and the worker/reducer dispatch below, so
# every terminal form carries it (rb-11640), and _review_gate folds a pointer to it
# into each NEXT ACTION line. On every close where nothing moved both are empty,
# and the output is byte-identical to before.
_review_gate=""
if [[ -n "$INTERVAL_REVIEW" ]]; then
    echo ""
    printf '%s\n' "$INTERVAL_REVIEW"
    INTERVAL_REVIEW_PRINTED=1
    _review_gate=" (settle the INTERVAL MOVED review above first)"
fi

# STATE-MISMATCH LANDING () — mirror of iteration-close.sh. If agent-state
# left RUNNING under this loop (recovery-gate yank, or /stop from another window)
# the landing script tries the yank reversal for THIS sid and, failing that,
# prints the graceful-landing directive (consolidate, then END the turn) and
# exits 0 — after which the ITERATION COMPLETE imperative below MUST NOT print:
# its Skill(aspirations) re-entry refuses at IDLE with nothing consolidated.
if [ -f "$SCRIPT_DIR/state-mismatch-landing.sh" ]    && bash "$SCRIPT_DIR/state-mismatch-landing.sh" --agent "${MIND_AGENT:-}" --sid "${MIND_SID:-}"; then
    printf '{"ts":"%s","script":"recurring-close","goal_id":"%s","outcome":"%s","agent":"%s","max_rc":%s,"event":"state-mismatch-landing"}
'         "$(date +%Y-%m-%dT%H:%M:%S)" "${GOAL_ID:-unknown}" "${OUTCOME:-unknown}" "${MIND_AGENT:-unknown}" "${MAX_RC:-0}"         >> "$CORE_ROOT/logs/imperative-fires.jsonl" 2>>"$CORE_ROOT/logs/iteration-close-stderr.log" || true
    exit $MAX_RC
fi
echo ""
echo "[recurring-close] ═══ ITERATION COMPLETE ═══"
# Deadman's-switch terminal-pair (DEFAULT-ON since Stage 5, 2026-06-23). Mirror
# of iteration-close.sh. ON for every agent by default; opt out per-agent with
# `touch agents/<agent>/session/deadman-disabled` (reverts to byte-identical
# pre-deadman imperative). See aspirations/SKILL.md Return Protocol +
# core/config/rationale/deadman-switch.md.
#
# The proceed text is COMPUTED ONCE into _next_action and then either printed
# on its own (clean close) or folded in as the LAST step of the repair sequence
# (failed close). Deliberately not duplicated across the two paths: a second
# copy of the proceed line is how the two would silently diverge, and this
# block's whole defect () was that a reader could not tell the two
# situations apart from the text.
#
# WORKER Body branch (): a worker Body closes recurring goals through
# this script too, and the reducer re-entry the else-branch prescribes below is
# FORBIDDEN to a worker — aspirations-spark is reducer-only (worker_execute.py
# returns skip), the autonomous-loop net is the reducer's, and the reducer loop
# skill is refused by guard-517/guard-463. A worker that obeys it either dies or
# re-enters as a reducer. Key on the SAME BODY_ROLE predicate bash-agent-inject.py
# exports and iteration-close.sh already branches on (never a second copy of the
# role test), and emit the CANONICAL worker terminal via the shared
# deadman-directive emitter (guard-2676: a scoped CALL, not a transcription of its
# incident-earned resurrection text; it also self-handles this agent's
# deadman-disabled opt-out).
if [[ "${BODY_ROLE:-}" == "worker" ]]; then
    if [[ $MAX_RC -ne 0 ]]; then
        echo "[recurring-close] ⚠ PHASE FAILURE — MAX_RC=$MAX_RC — failed: ${FAILED_PHASES% } — phases: ${PHASE_RESULTS% }"
        echo "[recurring-close] This close did NOT fully apply. Re-run the failed phase(s) — a stale lastAchievedAt re-ranks the goal MAXIMALLY overdue (g-115-5187) — then re-enter your worker loop via the terminal below."
    fi
    echo "[recurring-close] OUTCOME=$OUTCOME (worker Body) — NEXT ACTION REQUIRED${_review_gate:-}: the reducer re-entry (spark, the autonomous-loop net, the reducer loop skill) is FORBIDDEN to a worker; your terminal is the worker net + Skill(worker-loop):"
    bash "$SCRIPT_DIR/deadman-directive.sh" --role worker
else
if [ -f "$AGENT_DIR/session/deadman-disabled" ]; then
    _dm_tag=""
    if [[ "$OUTCOME" == "deep" ]]; then
        _next_action="Call Skill(aspirations-spark) FIRST (Phase 6 fires on deep; NOT wrapped by recurring-close.sh), THEN Skill(aspirations) with args='loop'."
    else
        _next_action="Call Skill(aspirations) with args='loop' as your VERY NEXT tool call."
    fi
else
    _dm_tag=" (deadman-switch ON)"
    _dm_pair="emit the deadman pair as the loop re-entry (BOTH calls MANDATORY, in this order) — (1) ScheduleWakeup(prompt='<<autonomous-loop-dynamic>>', delaySeconds=600, noop=false, reason='deadman resurrection net'), the self-resurrection net (noop and reason REQUIRED unless stop:true or the harness refuses the arm and NO net is set — g-115-10755), do NOT omit it; THEN (2) Skill(aspirations) with args='loop' (the LAST call). Skill ALONE keeps THIS iteration alive but leaves the NEXT unprotected against a silent text-death — arm the net EVERY iteration"
    if [[ "$OUTCOME" == "deep" ]]; then
        _next_action="Call Skill(aspirations-spark) FIRST (Phase 6 fires on deep; NOT wrapped by recurring-close.sh), THEN ${_dm_pair}."
    else
        _next_action="${_dm_pair}."
    fi
fi

if [[ $MAX_RC -ne 0 ]]; then
    # A phase FAILED. Before  this printed the proceed line above
    # byte-identically to a clean close, so the only signal was `exit $MAX_RC`
    # — which no reader of the imperative sees. The graceful-degradation
    # wrapper () that let the later phases run anyway is CORRECT and is
    # untouched; the defect was that its outcome never reached the text.
    echo "[recurring-close] ⚠ PHASE FAILURE — MAX_RC=$MAX_RC — failed: ${FAILED_PHASES% } — phases: ${PHASE_RESULTS% }"
    echo "[recurring-close] This close did NOT fully apply. Do NOT proceed as if it did."
    echo "[recurring-close] Why this outranks the exit code: a failed VERIFY leaves the goal in-progress with a STALE lastAchievedAt, and lastAchievedAt is the field the selector scores recurring urgency from — so the goal comes back ranked MAXIMALLY overdue and re-runs work that already ran (g-115-5187, the completed-not-closed class reached from the close side)."
    echo "[recurring-close] NEXT ACTION REQUIRED — REPAIR FIRST, in this order:"
    echo "[recurring-close]   1. Re-run ONLY the failed phase(s). Exact argv, as invoked:"
    # `|| [[ -n "$_cmd" ]]` is load-bearing, not defensive boilerplate: a bare
    # `while read` DROPS a final line that lacks a trailing newline, and the
    # dropped line here is the only actionable content in the whole repair
    # imperative — the same shape of defect this goal exists to fix, one level
    # down. run_phase appends $'\n' today so the bare form happens to work, but
    # that couples two distant pieces of code with nothing asserting the link.
    printf '%s' "$FAILED_RETRY_CMDS" | while IFS= read -r _cmd || [[ -n "$_cmd" ]]; do
        [[ -n "$_cmd" ]] && echo "[recurring-close]        $_cmd"
    done
    echo "[recurring-close]   2. Read the goal back and assert lastAchievedAt falls inside THIS iteration. An UNMOVED lastAchievedAt is positive proof the retry cannot double-count, so the retry is safe (guard-1185)."
    echo "[recurring-close]   3. ONLY once the retry succeeds, re-enter the loop${_review_gate:-}: OUTCOME=$OUTCOME$_dm_tag — $_next_action"
    echo "[recurring-close]   If the retry keeps failing, file it rather than looping — a repeat here is a real blocker, not contention."
else
    echo "[recurring-close] OUTCOME=$OUTCOME$_dm_tag — NEXT ACTION REQUIRED${_review_gate:-}: $_next_action"
fi
fi
echo "[recurring-close] A Bash echo or text summary as the terminal action kills the loop (see .claude/rules/return-protocol.md)."

# Imperative-fired tracer (): independent observability lane confirming
# the ITERATION COMPLETE imperative above reached this code path (outcome-aware).
# Mirror of the iteration-close.sh tracer; carries goal_id + outcome for the
# recurring path. Append-only, fail-open (|| true) — runs BEFORE `exit $MAX_RC`
# so it never affects the close exit code. Controlled values → printf JSON is
# injection-safe and avoids a python spawn on this hot path.
# max_rc + phases added : PHASE_RESULTS was echoed once to stderr and
# persisted NOWHERE, so 439 recurring closes had fired this imperative without a
# single record of whether a phase failed — the frequency question ("how often
# does this happen?") was not answerable retrospectively at all. These two
# fields make it answerable prospectively; %s is safe because both are
# script-controlled (an rc integer and a fixed "<name>=ok|fail(N) " vocabulary).
printf '{"ts":"%s","script":"recurring-close","goal_id":"%s","outcome":"%s","agent":"%s","max_rc":%s,"phases":"%s","event":"iteration-complete-imperative"}\n' \
    "$(date +%Y-%m-%dT%H:%M:%S)" "${GOAL_ID:-unknown}" "${OUTCOME:-unknown}" "${MIND_AGENT:-unknown}" \
    "${MAX_RC:-0}" "${PHASE_RESULTS% }" \
    >> "$CORE_ROOT/logs/imperative-fires.jsonl" 2>>"$CORE_ROOT/logs/iteration-close-stderr.log" || true

exit $MAX_RC
