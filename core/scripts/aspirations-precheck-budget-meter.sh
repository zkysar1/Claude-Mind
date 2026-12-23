#!/usr/bin/env bash
# aspirations-precheck-budget-meter.sh — Magic Wand 2 ()
#
# Budget cap on aspirations-precheck. Drops deferrable sweeps ONLY when
# zone == tight (zone_drop_rules.tight=[deferrable]). Always-run sweeps
# NEVER drop. The former wall-clock "budget-exceeded" drop path was REMOVED
# ( — `elapsed` measured inter-tool-call LLM latency, not script
# cost, and dropped every deferrable sweep every iteration, starving the
# fresh-eyes/felt-sense/health-regression cadence rituals). elapsed-ms is
# still tracked per sweep for drop-log telemetry only. Decisions logged to
# <agent>/session/precheck-drops.jsonl.
#
# Operations:
#   start                 — snapshot start time + zone, init state file
#   check <sweep-name> [--zone-exempt]
#                         — print "run" or "drop" on stdout, log decision.
#                           --zone-exempt: the ZONE drop is skipped for this call (the
#                           battery self-bounds its cost; ). Nothing else changes.
#   executed <sweep-name> — record that the lane ACTUALLY RAN ()
#   end                   — finalize, log summary record
#
# `check` and `executed` measure DIFFERENT THINGS and the difference is the whole
# point of the second op. `check` records a PERMISSION DECISION — the caller asked
# and was told run/drop. It cannot observe whether the caller then did the work.
# So `sweeps_ran` conflates two states that a reader needs to tell apart:
#   (i)  the lane executed but never asked the meter (hand-run, or run by a
#        caller that skipped the check) -> contributes NOTHING to any counter
#   (ii) the lane was never invoked at all             -> contributes NOTHING
# Both render as an identical summary row, which is how 34 of 43 tier-table lanes
# went dark for 90-208h across two boxes while `sweeps_dropped: 0` read as healthy
# (: measured one box dark 208h, another dark 94.3h, both fleet-confirmed).
# `executed` is emitted BY THE SCRIPT THAT RUNS THE LANE, never by an LLM reading
# a protocol file — guard-399's witness corollary: the observability of an
# LLM-elected step is itself LLM-elected, so it cannot witness the step.
#
# IT COUNTS INVOCATIONS, NOT LANES, and the two differ in practice: one registered
# lane may legitimately run more than once per iteration (aspirations-recover-recurring
# runs --source world AND --source agent under a single `check`). So a healthy row
# can read tail_executed=8 against 7 registered medium lanes. Do NOT "correct" that
# to a lane count — the question the field answers is "how much tail work actually
# happened", and collapsing two real invocations into one would understate it.
# Proven non-vacuous by the guard-5163 fixture pair in
# core/scripts/tests/test_precheck_medium_battery.py.
#
# Sweep tier table (single source of truth — keep in sync with
# core/config/aspirations.yaml `precheck:` doc-block):
#
#   always-run:  tree-debt-gate, experience-archival-gate, evolution-finalize-gate,
#                fresh-eyes-code-gate, dependency-timeout-check,
#                inbox-alert-age-check, handoff-aging-check,
#                board-ask-age-check, pending-questions-migrate,
#                directive-mix-check,
#                user-blocker-escalation-check
#                (the last two are the notification-age safety gates — escalate
#                aged unclaimed work to external parties, so they fire reliably;
#                . evolution-finalize-gate carries the guard-380
#                user-notification promise on material Self/Program edits — a
#                dropped sweep there means the user is never told their agent's
#                identity changed, so it can never be droppable; )
#                (dependency-timeout-check:  added it to the SKILL.md
#                tier table but NOT to this case arm, so it hit the WARN-default
#                `medium` and was DROPPABLE in a tight zone despite being declared
#                always-run; caught by test_budget_meter_sweep_tier_parity, the
#                allowlist-rot guard this drift class exists for. Fixed
#                independently on two boxes; this merge reconciles them and
#                restores the "last two" referent above, which BOTH fixes had
#                broken by appending into that pair.)
#                completed-not-closed-drain (0.5g.7): the per-iteration DRAIN
#                obligation () — bounded to a few rows, but an
#                obligation, so it must not be the first thing dropped.
#                world-script-crlf-check (0.5g.8): a *.sh carrying CR cannot
#                execute on Linux, and bash is its own parser so the GAE-2
#                CRLF-TOLERANT-PARSER answer cannot reach it. own-cloud delivers
#                CRLF into world/scripts today (positive-controlled 2026-08-24),
#                and .gitattributes does not reach a gitignored tree. The 2026-08-22
#                incident killed the fleet's outbound email transport silently for
#                17+ minutes; a dropped sweep here means the next one is silent too
#                (). Sub-second over ~800 files, zero false-positive class.
#                tree-write-conflict-check (0.5g.10): the only reader of the tree-write
#                fence ledger (). A durable channel built because stderr is
#                not reliable, with no consumer, is the state it closed; a dropped
#                sweep here re-creates it. Reads one small file, sub-second.
#   medium:      aspirations-recover-recurring, monitor-stale-check,
#                precheck-eval, blocker-recheck, defer-recheck,
#                defer-citation-parity-check, defer-scope-coverage,
#                precondition-defer-recheck, recurring-starvation-check
#                (defer-scope-coverage is medium rather than deferrable
#                because it is the ONLY consumer of the population
#                precondition-defer-recheck skips — ~76% of that lane's
#                eligible rows — and the deferrable tier was not dispatched
#                by anything until , which is how its .py sat
#                call-site-less from 2026-08-09 to 2026-09-22; . It is also the cheapest
#                lane in the battery: 0.14s over three runs)
#                (recurring-starvation-check is deliberately NOT deferrable
#                despite sitting among the deferrable sweeps: it exists because
#                a 5-day recurring-lane blind spot went unnoticed, so it must
#                not be the first thing dropped; )
#   deferrable:  recurring-precondition-sweep,
#                parent-supersession-sweep, unblock-parent-status-sweep,
#                defer-drift-check, reason-less-blocked-check,
#                blocked-signal-resolution-check, dependency-cycle-check,
#                hypothesis-terminal-goal-check, locus-sweep,
#                self-blocked-defer-sweep, phantom-goal-audit,
#                hardcoded-scope-audit (0.5b.19/20/21 — added to the SKILL.md
#                table by  without a case arm, so they WARN-defaulted
#                to medium for the whole interval; caught by
#                test_budget_meter_sweep_tier_parity, 2026-08-27),
#                fresh-eyes-cadence, fresh-eyes-program-cadence,
#                strategic-scan-cadence,
#                felt-sense-cadence, l1-skew-cadence, scar-tissue-cadence,
#                completed-not-closed-cadence, health-regression-cadence,
#                curriculum-cadence, evolution-cadence
#
# Unknown sweep names default to medium tier (conservative — less likely to
# get dropped). Add new sweeps here when introducing them.
#
# Fail-open at every layer: any error → "run" decision (never drop a sweep
# due to a meter bug). The meter's job is velocity optimization, not gating.
#
# Exit codes: 0 (always — fail-open). Decision is on stdout, not exit code.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

OP="${1:-}"
# `check <sweep> --zone-exempt` () lifts the ZONE drop for that one call and nothing else
# (see the `check` arm). The flag is stripped wherever it stands so SWEEP_NAME keeps its meaning for
# every other arm, `end --keep-state` included (rb-873: a flag read at one position is rejected at
# another).
ZONE_EXEMPT=""
_pos=()
for _a in "${@:2}"; do
    case "$_a" in
        --zone-exempt) ZONE_EXEMPT=1 ;;
        *) _pos+=("$_a") ;;
    esac
done
SWEEP_NAME="${_pos[0]:-}"

if [[ -z "$AGENT_DIR" ]]; then
    # No bound agent — fail open
    [[ "$OP" == "check" ]] && echo "run"
    exit 0
fi

STATE_FILE="$AGENT_DIR/session/precheck-budget-state.json"
DROP_LOG="$AGENT_DIR/session/precheck-drops.jsonl"

# ─────────────────────────── helpers ───────────────────────────

now_ms() {
    local result
    result=$(py -3 -c "import time; print(int(time.time() * 1000))" 2>/dev/null) || \
        result=$(python3 -c "import time; print(int(time.time() * 1000))" 2>/dev/null) || \
        result=""
    if [[ -z "$result" ]]; then
        echo "[budget-meter] WARN: now_ms() — both py -3 and python3 failed; meter elapsed will be 0 (fail-open broken)" >&2
        echo 0
    else
        echo "$result"
    fi
}

# tier lookup — case statement (POSIX, no associative arrays needed)
# SINGLE SOURCE OF TRUTH for sweep tiers. The SKILL.md tier table and the
# aspirations.yaml precheck doc-block are reflections — if they drift, the
# script wins. To add a new sweep, edit both this function AND those two
# documentation sites in the same change. Bravo fresh-eyes-code review
# (msg-20260510-045314) noted the drift risk; tracked by a verify-learning
# Section PB check that asserts the SKILL.md tier table matches.
sweep_tier() {
    case "$1" in
        tree-debt-gate|experience-archival-gate|evolution-finalize-gate|fresh-eyes-code-gate|dependency-timeout-check|inbox-alert-age-check|handoff-aging-check|user-blocker-escalation-check|directive-mix-check|completed-not-closed-drain|world-script-crlf-check|close-phase-skip-check|inbound-drain|board-ask-age-check|pending-questions-migrate|tree-write-conflict-check|booked-run)
            echo "always-run" ;;
        aspirations-recover-recurring|monitor-stale-check|precheck-eval|blocker-recheck|defer-recheck|defer-citation-parity-check|defer-scope-coverage|precondition-defer-recheck|recurring-starvation-check)
            echo "medium" ;;
        recurring-precondition-sweep|parent-supersession-sweep|unblock-parent-status-sweep|routing-audit-target-status-sweep|detector-audit-resolution-sweep|credential-defer-recheck|defer-drift-check|reason-less-blocked-check|blocked-signal-resolution-check|dependency-cycle-check|hypothesis-terminal-goal-check|locus-sweep|reclaim-defer-audit|reclaim-user-participant-audit|human-blocked-defer-join|self-blocked-defer-sweep|phantom-goal-audit|hardcoded-scope-audit|closed-against-own-note-check|fresh-eyes-cadence|fresh-eyes-program-cadence|fresh-eyes-tree-cadence|strategic-scan-cadence|felt-sense-cadence|l1-skew-cadence|scar-tissue-cadence|completed-not-closed-cadence|health-regression-cadence|curriculum-cadence|evolution-cadence|stalled-goal-ratchet|abandoned-claim-check|check-stderr-json-merge|check-uncommitted-edits-log-freshness|role-multiplier-coverage-audit|verify-rb-type-parity|hand-command-audit|check-agents-parent-dir-sync|fromisoformat-idiom-guard|hook-slot-contract-check|narrative-clobber-audit|guardrail-pair-audit|dropped-field-audit|unchecked-write-ratchet|tree-last-updated-drift-check|goal-field-census-ratchet|check-tests-no-live-agent-wm|embedded-python-audit|tree-adjudication-scan|displaced-id-audit|repo-hygiene-sweep|domain-term-ratchet|domain-leak-marker-ratchet|domain-leak-hostname-ratchet|override-text-goal-id-check)
            echo "deferrable" ;;
        *)
            # Unknown sweep name — surface to stderr so a missing registration
            # doesn't silently classify a new always-run sweep as droppable.
            echo "[budget-meter] WARN: unknown sweep '$1' classified as medium tier (default). Update sweep_tier() if this is a new always-run sweep." >&2
            echo "medium" ;;
    esac
}

# Tier-table rows this meter can NEVER see, by design (). The cadence battery
# (precheck-cadence-battery.sh) decides each one's due-ness itself and is registered
# `meter=False` in precheck-deferrable-battery.py, so none of them calls `check` or
# `executed`. `end` reports them as `lanes_unmetered` instead of counting them as lanes
# that never asked: otherwise every healthy iteration would show seven lanes that did
# not execute, and a lane that really never asked would hide among them. A row that DOES
# reach the meter (a hand-run fallback) is counted as the metered lane it is. Pinned to
# the battery registry by test_precheck_lane_accounting.py.
UNMETERED_BY_DESIGN="fresh-eyes-cadence fresh-eyes-program-cadence fresh-eyes-tree-cadence strategic-scan-cadence felt-sense-cadence curriculum-cadence evolution-cadence"

# Read precheck config from aspirations.yaml. Returns "budget_pct iteration_budget_ms zone_drop_rules_json"
read_config() {
    # MUST use $PYLAUNCH (py -3 on Windows), never bare `python3` (rb-370/guard-335 — the Microsoft
    # Store stub returns non-zero on bare python3, the `|| echo` fallback
    # would mask the failure and silently use hardcoded defaults regardless
    # of aspirations.yaml. Found by bravo fresh-eyes-code review msg-20260510-045254.
    GID="$AGENT_DIR" PROOT="$PROJECT_ROOT" $PYLAUNCH - <<'PYEOF' 2>/dev/null || echo "15 60000 {}"
import os, sys, yaml, json
from pathlib import Path
# Resolve PROJECT_ROOT from the _paths.sh-forwarded PROOT (single source of
# truth — this script sources _paths.sh at the top, which sets PROJECT_ROOT).
# Fall back to agent_dir.parent.parent for the AGENTS_PARENT_DIR=agents layout
# (AGENT_DIR = PROJECT_ROOT/agents/<agent>). Pre-Phase-2.5.D this was a single
# agent_dir.parent (AGENT_DIR=PROJECT_ROOT/<agent>); the relocation moved the
# project root two levels up, silently 404'ing the config and pinning cap_ms to
# the 9000ms fallback regardless of the configured 90000ms ().
proot = os.environ.get("PROOT", "")
agent_dir = Path(os.environ.get("GID", ""))
proj = Path(proot) if proot else agent_dir.parent.parent
cfg_path = proj / "core" / "config" / "aspirations.yaml"
try:
    with open(cfg_path) as f:
        cfg = yaml.safe_load(f) or {}
    pc = cfg.get("precheck", {}) or {}
    if not pc.get("enabled", True):
        # disabled — emit sentinel
        print("disabled")
        sys.exit(0)
    bp = int(pc.get("budget_pct", 15))
    ib = int(pc.get("iteration_budget_ms", 60000))
    zd = pc.get("zone_drop_rules", {}) or {}
    print(f"{bp} {ib} {json.dumps(zd)}")
except Exception:
    print("15 60000 {}")
PYEOF
}

# Read current zone from this session's context-budget reading (:
# prefer the per-session copy, refuse another session's stamped agent-wide reading).
read_zone() {
    # Use env-var pattern (not shell substitution) so paths with apostrophes
    # or special chars don't break the python source. Found by bravo fresh-
    # eyes-code review msg-20260510-045339.
    CB_AGENT_DIR="$AGENT_DIR" CB_SCRIPT_DIR="$SCRIPT_DIR" CB_SID="${MIND_SID:-}" \
    "$PYLAUNCH" - <<'PYEOF' 2>/dev/null || echo "fresh"
import os, sys
sys.path.insert(0, os.environ.get('CB_SCRIPT_DIR', ''))
try:
    from _context_budget_read import read_zone as _rz
except Exception:
    print('fresh'); sys.exit(0)
z = _rz(os.environ.get('CB_AGENT_DIR', ''), os.environ.get('CB_SID', ''))
print(z if z else 'fresh')
PYEOF
}

# Append a record to the drop-log. JSON line.
append_drop_log() {
    local record="$1"
    local logdir
    logdir="$(dirname "$DROP_LOG")"
    mkdir -p "$logdir" 2>/dev/null || true
    echo "$record" >> "$DROP_LOG" 2>/dev/null || true
}

# ─────────────────────────── operations ───────────────────────────

case "$OP" in
    start)
        cfg=$(read_config)
        if [[ "$cfg" == "disabled" ]]; then
            # Disabled — write sentinel state so check always returns "run"
            mkdir -p "$(dirname "$STATE_FILE")" 2>/dev/null || true
            echo '{"disabled": true}' > "$STATE_FILE"
            exit 0
        fi
        bp=$(echo "$cfg" | awk '{print $1}')
        ib=$(echo "$cfg" | awk '{print $2}')
        zd=$(echo "$cfg" | cut -d' ' -f3-)
        zone=$(read_zone)
        start_ms=$(now_ms)
        cap_ms=$(( (bp * ib) / 100 ))
        mkdir -p "$(dirname "$STATE_FILE")" 2>/dev/null || true
        # State JSON: tracks start time, cap, zone, decisions, last sweep end.
        # guard-165 — pass values via env vars and single-quote the python
        # source so bash never interpolates into untrusted data fields.
        # Was: py -3 -c "...$bp..." (interpolation).  fix.
        START_MS_E="$start_ms" CAP_MS_E="$cap_ms" BP_E="$bp" IB_E="$ib" \
        ZONE_E="$zone" ZD_E="$zd" \
        $PYLAUNCH - <<'PYEOF' > "$STATE_FILE" 2>/dev/null || echo '{"disabled":true}' > "$STATE_FILE"
import json, os
state = {
    'disabled': False,
    'start_ms': int(os.environ['START_MS_E']),
    'last_check_ms': int(os.environ['START_MS_E']),
    'cap_ms': int(os.environ['CAP_MS_E']),
    'budget_pct': int(os.environ['BP_E']),
    'iteration_budget_ms': int(os.environ['IB_E']),
    'zone': os.environ['ZONE_E'],
    'zone_drop_rules': json.loads(os.environ['ZD_E']),
    'sweeps': []
}
print(json.dumps(state))
PYEOF
        # Increment the cross-iteration retrospection tracker ().
        # Persistent ACROSS iterations (NOT deleted on `end`, unlike STATE_FILE)
        # -- tracks a DISCRETE per-iteration counter (incremented once per
        # `meter start`) plus the iteration when a retrospection-class sweep last
        # ran. guard-784: a discrete counter, never wall-clock.
        TRACKER_FILE="$AGENT_DIR/session/precheck-retrospection-tracker.json"
        TRACKER_E="$TRACKER_FILE" $PYLAUNCH - <<'PYEOF' 2>/dev/null || true
import os, json
tf = os.environ['TRACKER_E']
try:
    with open(tf) as f:
        t = json.load(f)
except Exception:
    t = {}
t['iter'] = int(t.get('iter', 0)) + 1
t.setdefault('last_retrospection_run_iter', 0)
try:
    with open(tf, 'w') as f:
        json.dump(t, f)
except Exception:
    pass
PYEOF
        ;;

    check)
        if [[ -z "$SWEEP_NAME" ]]; then
            echo "run"  # fail-open
            exit 0
        fi
        if [[ ! -f "$STATE_FILE" ]]; then
            # NO STATE => FAIL-OPEN, AND SAY SO (). The `run` below is
            # DELIBERATE and must not be flipped: a fail-closed here would drop
            # deferrable sweeps whenever the meter is not running, which is the
            # inverted-default trap 's outcome 3 was rewritten to avoid.
            # What was wrong was the SILENCE, not the decision.
            #
            # This branch short-circuits BEFORE the zone is ever read, so the
            # commonly-stated cause "the zone defaults to fresh, whose rule list
            # is empty" is not what happens — `check` never reaches
            # `state.get('zone','fresh')` at all, and every sweep gets `run`
            # regardless of real pressure. The absence itself is normal: `end`
            # unlinks STATE_FILE (one-shot per iteration, see the `end` branch),
            # so the file exists only INSIDE a start..end window. A `check` made
            # outside that window is therefore unmetered by construction.
            #
            # Surfaced two ways because stderr alone is not enough: guard-772 —
            # a fail-open WARN written only to stderr is INVISIBLE when the
            # command runs inside a backgrounded Bash subprocess. So the durable
            # record goes to DROP_LOG, which precheck-gap-check.py already reads
            # (it filters on event == "precheck-end", so this new event type is
            # ignored there rather than breaking it). stdout stays EXACTLY
            # "run" — callers branch on that string, and guard-659 (stderr
            # contaminating a 2>&1 JSON capture) is why nothing extra goes there.
            # `>&2`, never a /dev/stderr path (guard-1883).
            #
            # SUPPRESSED ON A WORKER BODY: iteration-open.py::_meter refuses on a
            # worker (returns "skipped-worker-body") precisely because STATE_FILE
            # is agent-wide and syncable, so on a worker the file is SUPPOSED to
            # be absent and a warning would be pure noise on every sweep.
            if [[ "${BODY_ROLE:-}" != "worker" ]]; then
                echo "[precheck-meter] UNMETERED: no state file at $STATE_FILE — '$SWEEP_NAME' returns run (fail-open) WITHOUT consulting the zone. Nothing is droppable while this persists; the meter's only drop path is inert. Expected only OUTSIDE a start..end window." >&2
                mkdir -p "$(dirname "$DROP_LOG")" 2>/dev/null || true
                SWEEP_E="$SWEEP_NAME" STATE_FILE_E="$STATE_FILE" DROP_LOG_E="$DROP_LOG" \
                $PYLAUNCH - <<'PYEOF' 2>/dev/null || true
import os, json, time
try:
    rec = {
        "ts": int(time.time() * 1000),
        "event": "meter-check-no-state",
        "sweep": os.environ["SWEEP_E"],
        "decision": "run",
        "reason": "no-state-file:fail-open",
        "state_file": os.environ["STATE_FILE_E"],
    }
    with open(os.environ["DROP_LOG_E"], "a") as f:
        f.write(json.dumps(rec) + "\n")
except Exception:
    pass
PYEOF
            fi
            echo "run"  # no state → fail-open (deliberate; see above)
            exit 0
        fi
        tier=$(sweep_tier "$SWEEP_NAME")
        cur_ms=$(now_ms)
        # Decision logic in Python for atomic state update
        STATE_FILE_E="$STATE_FILE" DROP_LOG_E="$DROP_LOG" SWEEP_E="$SWEEP_NAME" TIER_E="$tier" CUR_E="$cur_ms" \
        SCRIPT_DIR_E="$SCRIPT_DIR" TRACKER_FILE_E="$AGENT_DIR/session/precheck-retrospection-tracker.json" \
        CB_AGENT_DIR_E="$AGENT_DIR" CB_SID_E="${MIND_SID:-}" ZONE_EXEMPT_E="$ZONE_EXEMPT" \
        $PYLAUNCH - <<'PYEOF' 2>/dev/null || echo "run"
import os, json, sys
sys.path.insert(0, os.environ.get('SCRIPT_DIR_E', ''))
try:
    from _context_budget_read import resolve_budget_path as _cb_resolve
except Exception:
    _cb_resolve = None
state_file = os.environ['STATE_FILE_E']
drop_log = os.environ['DROP_LOG_E']
sweep = os.environ['SWEEP_E']
tier = os.environ['TIER_E']
cur_ms = int(os.environ['CUR_E'])
try:
    with open(state_file) as f:
        state = json.load(f)
except Exception:
    print('run')
    sys.exit(0)
if state.get('disabled'):
    print('run')
    sys.exit(0)

elapsed = cur_ms - state.get('start_ms', cur_ms)
state['last_check_ms'] = cur_ms
zone = state.get('zone', 'fresh')

# LIVE-ZONE REFRESH (). `zone` above is a SNAPSHOT taken once, in
# `start`. The event most likely to land mid-precheck is an autocompact -- and
# an autocompact is exactly what FREES context -- so the snapshot goes stale
# reliably in the RESTRICTIVE direction: it captures the pre-compaction 'tight'
# and holds it for the whole window while the true zone is 'fresh', silently
# dropping every deferrable lane (all seven cadence rituals, the ratchets, the
# reclaim lanes, every *-audit) on a precheck that then reports clean. The
# freeze is ONE-SIGNED, which is what makes it a defect and not a tradeoff: a
# stale 'fresh' merely runs lanes that could have been skipped; a stale 'tight'
# starves the rituals (guard-6050, measured twice -- one box 20.5 min apart with
# live='normal' vs frozen='tight', and another box with live='fresh' vs frozen=
# 'tight' where re-running `start` flipped the same check from drop to run).
#
# WHY MTIME IS ADMISSIBLE HERE, both halves verified rather than assumed:
#   guard-1504 (enumerate EVERY writer): context-budget.json has exactly ONE
#     writer, context-budget-status.py, and it is REGISTERED MACHINE-LOCAL --
#     `test_owncloud_sync.py::test_session_machine_local_excluded` pins it, so
#     it never syncs and no peer Body or cache-fill can touch its mtime. That
#     is what the amendment's "on a shared store the writer set is the whole
#     fleet" warning would otherwise forbid.
#   guard-2507 (is the file actually RE-WRITTEN during the measured lifetime?):
#     yes -- context-budget-status.py is invoked from aspirations-select,
#     -verify, -state-update, -learning-gate, loop-state-save.py,
#     reasoning-snapshot.py and loop_exhaustion_fence.py, so the sensor is
#     refreshed repeatedly inside a single precheck window. If it were written
#     only at entry this compare would silently degrade into a no-op.
# The mtime is only the CHEAPNESS gate; the DECISION is made on the file's
# CONTENT (rb-190). Deliberately NOT an unconditional per-check re-read: there
# are 51 `check` calls per iteration and read_zone() spawns a python for each,
# but this runs INSIDE the python process already started for this check, so it
# costs one stat plus at most one small json read and spawns nothing.
#
# FAIL-OPEN, mirroring read_zone() exactly: an absent or unreadable sensor
# yields 'fresh' (read_zone returns "fresh" for both), which is the direction
# that RUNS lanes. Never let a sensor fault manufacture a drop.
# STALENESS BOUND (, defect A). context-budget-status.py is the ONE
# writer and it runs only when the status line renders; a harness that never
# renders one never refreshes the file, and the snapshot taken in `start` (or a
# sensor merely behind start_ms) then governs FOREVER in the restrictive
# direction. Measured 2026-12-11/12 on zeta: a 3h+ old zone=tight reading
# produced zone-drop:tight on every deferrable cadence sweep, starving
# fresh-eyes-review / felt-sense / strategic-scan. The banner already fixed the
# identical problem for the DISPLAY path with STALE_AFTER_S=1800
# (context-budget-banner.sh, ); the meter that CONSUMES the same file
# had no bound. A reading older than the bound is NOT about now, so it fails
# OPEN to 'fresh' (the sensor-absent direction, which RUNS lanes) — never a
# drop manufactured by a dead sensor. A CURRENT reading still governs (guard-
# 7075: a genuinely tight zone still starves by correct policy; guard-6440: a
# run verdict is still not proof the ritual fits — that check stays downstream).
CB_STALE_AFTER_S = 1800
# : resolve THIS session's own budget reading (per-session copy when
# it has one), not the agent-wide file's last-writer reading.
_cb = ''
if _cb_resolve is not None:
    try:
        _p = _cb_resolve(os.environ.get('CB_AGENT_DIR_E', ''), os.environ.get('CB_SID_E', ''))
        _cb = str(_p) if _p else ''
    except Exception:
        _cb = ''
if _cb:
    try:
        _cb_mtime_ms = int(os.path.getmtime(_cb) * 1000)
    except Exception:
        _cb_mtime_ms = None
    if _cb_mtime_ms is None:
        zone = 'fresh'
        state['zone_source'] = 'sensor-absent-fail-open'
    else:
        # STALENESS BOUND (, defect A), applied to BOTH paths: the
        # reading is only about NOW if the file was rewritten within the bound.
        # context-budget-status.py is the ONE writer and it runs only when the
        # status line renders; a harness that never renders one never refreshes
        # the file. Measured 2026-12-11/12 on zeta: a 3h+ old zone=tight reading
        # produced zone-drop:tight on every deferrable cadence sweep, starving
        # fresh-eyes-review / felt-sense / strategic-scan. The banner already
        # fixed the identical problem for the DISPLAY path with STALE_AFTER_S=1800
        # (context-budget-banner.sh, ); the meter that CONSUMES the same
        # file had no bound. A reading older than the bound fails OPEN to 'fresh'
        # (the sensor-absent direction, which RUNS lanes) — never a drop
        # manufactured by a dead sensor. A CURRENT reading still governs
        # (guard-7075: a genuinely tight zone still starves by correct policy;
        # guard-6440: a run verdict is still not proof the ritual fits — that
        # check stays downstream).
        try:
            _cb_age_s = int((cur_ms - _cb_mtime_ms) / 1000.0)
        except Exception:
            _cb_age_s = None
        if _cb_age_s is not None and _cb_age_s > CB_STALE_AFTER_S:
            zone = 'fresh'
            state['zone'] = 'fresh'
            state['zone_source'] = 'sensor-stale-fail-open'
            state['zone_age_s'] = _cb_age_s
            state['zone_refreshed_at_ms'] = cur_ms
        elif _cb_mtime_ms > int(state.get('start_ms', 0)):
            # LIVE-ZONE REFRESH (): the sensor was written DURING this
            # window, so re-read it — the `start` snapshot is behind. (Unchanged
            # semantics; the staleness bound above now gates entry to this path.)
            try:
                with open(_cb) as _cbf:
                    zone = (json.load(_cbf) or {}).get('zone') or 'fresh'
            except Exception:
                zone = 'fresh'
            # Rewrite the snapshot so the precheck-end record reports the zone
            # that actually GOVERNED this window, not the one at minute 0.
            state['zone'] = zone
            state['zone_refreshed_at_ms'] = cur_ms
            state['zone_source'] = 'live-sensor'
        # else: the sensor is behind start_ms AND inside the staleness bound —
        # the `start` snapshot already reflects this exact file, so it governs
        # ('s original behaviour, unchanged for fresh readings).

zone_rules = state.get('zone_drop_rules', {}) or {}
zone_drops = zone_rules.get(zone, []) or []
cap_ms = state.get('cap_ms', 9000)

decision = 'run'
reason = 'within-budget'

# Always-run NEVER drops
if tier == 'always-run':
    decision = 'run'
    reason = 'always-run-tier'
elif tier in zone_drops:
    # --zone-exempt (): a caller that bounds its OWN cost (the deferrable battery
    # self-limits to 100 s and caps its output) is asked about the lane but is not gated by the zone.
    # Measured over 14 days on five reducers: on 360 of 1,095 battery rows the zone was tight and the
    # battery executed 1.5 % of its lane-passes there (75.1 % otherwise) while the 45 BLIND rows it printed
    # instead (4,178 B) cost more context than the finding rows the lanes add (321-1,112 B on
    # three normal-zone passes).
    # Every other caller (the cadence rituals' dispatch-time checks) keeps the drop (guard-7075).
    if os.environ.get('ZONE_EXEMPT_E'):
        decision = 'run'
        reason = f'zone-exempt:{zone}'
    else:
        decision = 'drop'
        reason = f'zone-drop:{zone}'
# NOTE (): the former `elif elapsed > cap_ms and tier == 'deferrable'`
# wall-clock budget-drop path was REMOVED. `elapsed` is wall-clock since
# `meter start` (the FIRST precheck phase), dominated by inter-tool-call
# LLM+daemon latency BETWEEN sweeps, NOT script execution cost. Measured
# 130k-1400k ms vs the 90s cap across ALL six agents at zone=fresh, so it
# dropped EVERY deferrable sweep every iteration — permanently starving the
# fresh-eyes (25-goal), felt-sense (75-goal), and health-regression cadence
# rituals (they could never fire from precheck). A bash meter sampled only at
# discrete `check` points cannot separate script time from LLM latency, so the
# wall-clock proxy is unfixable in-place; a correct script-time meter would
# essentially never drop (sweeps are sub-second) anyway. The zone-drop path
# above is the correct, sufficient protection: drop deferrables only under
# context-tight (zone_drop_rules.tight=[deferrable]). `elapsed`/`cap_ms` are
# retained below for drop-log telemetry only.

# Retrospection-budget reservation (, bravo session-66 #4): override a
# tight-zone DROP of a retrospection-class sweep to RUN when no retrospection
# sweep has run in >= threshold iterations -- so the sweeps that catch boxed-in
# patterns are NOT the first throttled under context pressure. Single-sourced in
# _precheck_budget_reserve.reserve_decision (do NOT inline+duplicate the logic
# here AND in the test -- that is the  duplicate-allowlist rot class).
# guard-784: keyed on a DISCRETE iteration counter (the persistent tracker),
# never wall-clock. Fail-open: any import/IO error leaves the base decision intact.
try:
    import sys as _sys
    _sys.path.insert(0, os.environ.get('SCRIPT_DIR_E', ''))
    from _precheck_budget_reserve import reserve_decision
    _tracker_file = os.environ.get('TRACKER_FILE_E', '')
    try:
        with open(_tracker_file) as _tf:
            _tr = json.load(_tf)
    except Exception:
        _tr = {}
    _cur_iter = int(_tr.get('iter', 0))
    _last_retro = int(_tr.get('last_retrospection_run_iter', 0))
    #  defect B: a --zone-exempt battery run is NOT a dispatch-time
    # retrospection decision and must not advance last_retro_iter, or the
    # per-iteration battery keeps the counter permanently fresh and the 
    # reservation can never fire.
    decision, reason, _new_last = reserve_decision(
        decision, reason, sweep, _cur_iter, _last_retro,
        zone_exempt=bool(os.environ.get('ZONE_EXEMPT_E')))
    if _new_last != _last_retro:
        _tr['last_retrospection_run_iter'] = _new_last
        try:
            with open(_tracker_file, 'w') as _tf:
                json.dump(_tr, _tf)
        except Exception:
            pass
except Exception:
    pass  # fail-open -- the reservation must never break the meter

# Append to state.sweeps (list of {sweep, tier, decision, reason, elapsed_at_decision_ms})
state.setdefault('sweeps', []).append({
    'sweep': sweep,
    'tier': tier,
    'decision': decision,
    'reason': reason,
    'elapsed_ms': elapsed,
})

# Write state back
try:
    with open(state_file, 'w') as f:
        json.dump(state, f)
except Exception:
    pass

# If dropped, append immediately to drop log
if decision == 'drop':
    rec = {
        'ts': cur_ms,
        'sweep': sweep,
        'tier': tier,
        'reason': reason,
        'elapsed_ms': elapsed,
        'cap_ms': cap_ms,
        'zone': zone,
    }
    try:
        os.makedirs(os.path.dirname(drop_log), exist_ok=True)
    except Exception:
        pass
    try:
        with open(drop_log, 'a') as f:
            f.write(json.dumps(rec) + '\n')
    except Exception:
        pass

print(decision)
PYEOF
        ;;

    executed)
        # Record that a lane ACTUALLY RAN. No decision logic, no drop-log write:
        # this op never gates anything, it only witnesses. Fail-open like every
        # other arm — a meter bug must never break the caller that just did real
        # work (and unlike `check`, there is nothing to fall back TO: the work is
        # already done, so the only correct failure is a silent one).
        if [[ -z "$SWEEP_NAME" ]] || [[ ! -f "$STATE_FILE" ]]; then
            exit 0
        fi
        tier=$(sweep_tier "$SWEEP_NAME")
        STATE_FILE_E="$STATE_FILE" SWEEP_E="$SWEEP_NAME" TIER_E="$tier" \
        $PYLAUNCH - <<'PYEOF' 2>/dev/null || true
import os, json
state_file = os.environ['STATE_FILE_E']
try:
    with open(state_file) as f:
        state = json.load(f)
except Exception:
    raise SystemExit(0)
if state.get('disabled'):
    raise SystemExit(0)
state.setdefault('sweeps', []).append({
    'sweep': os.environ['SWEEP_E'],
    'tier': os.environ['TIER_E'],
    'decision': 'executed',
    'reason': 'lane-completed',
})
try:
    with open(state_file, 'w') as f:
        json.dump(state, f)
except Exception:
    pass
PYEOF
        ;;

    end)
        if [[ ! -f "$STATE_FILE" ]]; then
            exit 0
        fi
        # --keep-state (): write the precheck-end SUMMARY but leave
        # the state file in place, so the metering WINDOW stays open for the
        # caller's remaining `check` calls. iteration-open.py passes it; the
        # precheck SKILL.md closing `end` uses the default (summary + unlink).
        #
        # WHY THE SPLIT: iteration-open opens the window at :671 and used to
        # close it 63 lines later, before ANY of the 23 deferrable `meter
        # check` calls in aspirations-precheck-digest*.md execute -- so every
        # one hit the no-state-file fail-open and NOTHING was ever droppable
        # (guard-2832 measured zone=fresh on 92/92 precheck-end records).
        # Deleting that close outright is the obvious fix and is WRONG:
        # precheck-gap-check reads the `end` stamp, and start-without-end is
        # the abbreviated-precheck signature -- `end` fired only 82% of closes
        # before iteration-open guaranteed it. Writing the stamp while KEEPING
        # the window open serves both. A leaked state file self-heals: `start`
        # overwrites it unconditionally.
        KEEP_STATE=""
        [[ "$SWEEP_NAME" == "--keep-state" ]] && KEEP_STATE=1
        cur_ms=$(now_ms)
        STATE_FILE_E="$STATE_FILE" DROP_LOG_E="$DROP_LOG" CUR_E="$cur_ms" \
        KEEP_STATE_E="$KEEP_STATE" UNMETERED_E="$UNMETERED_BY_DESIGN" \
        TIER_TABLE_E="${PRECHECK_TIER_TABLE_MD:-$SCRIPT_DIR/../../.claude/skills/aspirations-precheck/SKILL.md}" \
        $PYLAUNCH - <<'PYEOF' 2>/dev/null || true
import os, json
state_file = os.environ['STATE_FILE_E']
drop_log = os.environ['DROP_LOG_E']
cur_ms = int(os.environ['CUR_E'])
try:
    with open(state_file) as f:
        state = json.load(f)
except Exception:
    pass
else:
    if not state.get('disabled'):
        sweeps = state.get('sweeps', [])
        ran = sum(1 for s in sweeps if s.get('decision') == 'run')
        dropped = sum(1 for s in sweeps if s.get('decision') == 'drop')
        # : EXECUTION, not permission. `ran` counts run DECISIONS and
        # is left exactly as it was — a reader comparing old rows to new ones must
        # see the same quantity. These two are additive and answer the question
        # `ran` cannot: did the medium/deferrable tail actually happen?
        executed = [s for s in sweeps if s.get('decision') == 'executed']
        tail_executed = sum(1 for s in executed if s.get('tier') != 'always-run')
        elapsed = cur_ms - state.get('start_ms', cur_ms)
        # : sweeps_dropped==0 is AMBIGUOUS on its own -- it reads
        # identically whether the medium/deferrable tail ran and fit the budget,
        # or was never invoked at all. tail_considered counts the non-always-run
        # sweeps that ASKED this meter for permission; zero means nothing ever
        # asked, which is a routing gap, not a healthy budget.
        #
        # SCOPED TO DECISION RECORDS ('run'/'drop') WHEN THE TWO SIDES OF
        #  WERE MERGED (), and the scoping is load-bearing,
        # not cosmetic. The sibling implementation added an `executed` op that
        # appends MORE rows to this same `sweeps` list, so the original
        # `len(sweeps) - always` would count one medium lane TWICE -- once when it
        # asked, once when it reported completion -- inflating a metric whose only
        # job is to separate zero from non-zero. Keeping the two orthogonal is why
        # both exist: tail_considered answers "did the tail ASK", tail_executed
        # answers "did the tail RUN", and a lane can do either without the other
        # (that asymmetry is exactly what the `executed` op was added to expose).
        always_checked = sum(1 for s in sweeps
                             if s.get('tier') == 'always-run'
                             and s.get('decision') in ('run', 'drop'))
        tail_considered = sum(1 for s in sweeps
                              if s.get('tier') != 'always-run'
                              and s.get('decision') in ('run', 'drop'))
        # : LANE accounting. Every counter above counts DECISIONS or
        # INVOCATIONS over the sweeps that reached this meter, so a run that covered 18
        # of the tier table's lanes and a run that covered all of them can both print
        # sweeps_dropped:0, and sweeps_executed counts a lane once per REPORT, not once
        # per lane. These fields reconcile the tier table (the lane universe) against
        # the state by DISTINCT lane and name the lanes that never asked (guard-2832:
        # "report the names NOT checked"; the state file is gone after the closing `end`,
        # so the names must be written into this row). Additive: no field above changes
        # and nothing here touches the run/drop decision path.
        #
        # Each metered lane lands in exactly ONE bucket, tested in this order:
        #   executed -> an `executed` witness exists
        #   dropped  -> OFFERED to the meter and refused (a drop decision, no witness)
        #   granted  -> OFFERED, told `run`, and no witness followed
        #   never    -> no decision and no witness: it never reached the meter
        # so lanes_not_executed == dropped + granted + never. A failure to read the
        # table leaves every lanes_* field null and says why in lanes_error; null is
        # "not measured", never zero (guard-4093).
        lanes = dict.fromkeys((
            'lanes_total', 'lanes_unmetered', 'lanes_executed', 'lanes_not_executed',
            'lanes_offered_dropped', 'lanes_granted_not_executed',
            'lanes_never_offered', 'lanes_never_offered_names'))
        try:
            import re
            row_re = re.compile(
                r'^\|([^|]+)\|([^|]+)\|\s*(always-run|medium|deferrable)\s*\|')
            table = []
            with open(os.environ['TIER_TABLE_E'], encoding='utf-8',
                      errors='replace') as fh:
                for line in fh:
                    m = row_re.match(line.strip())
                    if m:
                        table.append(m.group(2).strip())
            table = list(dict.fromkeys(table))
            if not table:
                raise ValueError('tier table parsed to zero rows')

            def lanes_with(*decisions):
                return {s.get('sweep') for s in sweeps
                        if s.get('decision') in decisions and s.get('sweep')}
            offered = lanes_with('run', 'drop')
            refused = lanes_with('drop')
            witnessed = lanes_with('executed')
            unmetered = {n for n in os.environ.get('UNMETERED_E', '').split()
                         if n in table and n not in offered and n not in witnessed}
            metered = [n for n in table if n not in unmetered]
            never = [n for n in metered if n not in offered and n not in witnessed]
            n_exec = sum(1 for n in metered if n in witnessed)
            lanes.update(
                lanes_total=len(table),
                lanes_unmetered=len(unmetered),
                lanes_executed=n_exec,
                lanes_not_executed=len(metered) - n_exec,
                lanes_offered_dropped=sum(1 for n in metered
                                          if n not in witnessed and n in refused),
                lanes_granted_not_executed=sum(
                    1 for n in metered
                    if n not in witnessed and n not in refused and n in offered),
                lanes_never_offered=len(never),
                lanes_never_offered_names=never)
        except Exception as exc:
            lanes['lanes_error'] = '%s: %s' % (type(exc).__name__, exc)
        summary = {
            'ts': cur_ms,
            'event': 'precheck-end',
            'total_elapsed_ms': elapsed,
            'cap_ms': state.get('cap_ms'),
            'zone': state.get('zone'),
            'sweeps_ran': ran,
            'sweeps_dropped': dropped,
            # UNION of both  implementations (merged ).
            # They are complementary, not duplicates: the *_considered/reached
            # pair measures PERMISSION (did the tail ask), the *_executed pair
            # measures EXECUTION (did the tail run). always_run_count keeps the
            # sibling's unscoped expression verbatim so old rows stay comparable.
            'always_run_count': sum(1 for s in sweeps if s.get('tier') == 'always-run'),
            'tail_considered': tail_considered,
            'tail_reached': tail_considered > 0,
            'sweeps_executed': len(executed),
            'tail_executed': tail_executed,
        }
        # Appended AFTER every pre-existing key so an old row and a new row line up.
        summary.update(lanes)
        if tail_considered == 0:
            # stdout, not stderr: the heredoc runs under 2>/dev/null, so a
            # stderr warning here would be discarded -- which is exactly how
            # this gap stayed invisible.
            print('[precheck-meter] TAIL NEVER INVOKED: %d always-run sweeps '
                  'reached the meter and ZERO medium/deferrable ones did. '
                  'sweeps_dropped=%d does NOT mean the budget was fine -- it '
                  'means nothing asked. The medium and deferrable tiers are wired '
                  'into loop entry via precheck-medium-battery and '
                  'precheck-deferrable-battery; if this fires, neither ran. '
                  'Check them, then run the tier-table Invocation of what is '
                  'missing (g-115-7847, g-115-8001).'
                  % (always_checked, dropped))
        # : the coverage count beside the verdict, on stdout for the same
        # reason as the line above (this heredoc runs under 2>/dev/null). Printed on a
        # clean run too: a clean verdict that does not say how much it covered is the
        # failure this line exists to end (guard-3489).
        if lanes['lanes_total'] is None:
            print('[precheck-meter] LANES UNAVAILABLE (%s): the lanes_* fields of this '
                  'precheck-end row are null, so it says nothing about which '
                  'tier-table lanes executed.' % lanes.get('lanes_error'))
        else:
            names = lanes['lanes_never_offered_names']
            named = ''
            if names:
                named = ' Never offered: ' + ', '.join(names[:12])
                if len(names) > 12:
                    named += ' (+%d more, all named in the row)' % (len(names) - 12)
                named += '.'
            print('[precheck-meter] LANES: %d of %d metered tier-table lanes executed; '
                  '%d did not (%d never offered, %d offered and dropped, %d granted '
                  'but not executed); %d unmetered by design.%s'
                  % (lanes['lanes_executed'],
                     lanes['lanes_total'] - lanes['lanes_unmetered'],
                     lanes['lanes_not_executed'], lanes['lanes_never_offered'],
                     lanes['lanes_offered_dropped'], lanes['lanes_granted_not_executed'],
                     lanes['lanes_unmetered'], named))
        try:
            os.makedirs(os.path.dirname(drop_log), exist_ok=True)
        except Exception:
            pass
        try:
            with open(drop_log, 'a') as f:
                f.write(json.dumps(summary) + '\n')
        except Exception:
            pass
# Clean up state file (one-shot per iteration) -- UNLESS the caller passed
# --keep-state, which writes the summary but leaves the window open so the
# caller's remaining `check` calls can still consult the zone ().
if not os.environ.get('KEEP_STATE_E'):
    try:
        os.unlink(state_file)
    except Exception:
        pass
PYEOF
        ;;

    *)
        echo "usage: $0 {start|check <sweep-name> [--zone-exempt]|executed <sweep-name>|end [--keep-state]}" >&2
        exit 2
        ;;
esac

exit 0
