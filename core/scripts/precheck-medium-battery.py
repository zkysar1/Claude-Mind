"""precheck-medium-battery — one call running every MEDIUM-tier precheck lane
under the budget meter, printing FINDINGS ONLY (g-115-7847).

WHY THIS EXISTS, AND WHY IT IS A SCRIPT RATHER THAN A BETTER SENTENCE.
`iteration-open.sh` (2026-08-17, g-115-6468) took over loop entry and dispatches
the always-run tier. Its terminal line -- the LAST thing the reducer reads before
acting -- says "dispose the findings above, then claim from SELECTION and enter
execution". It never mentions the medium/deferrable tail, and the tail's own
phase bodies live ~2,700 lines below in a SKILL.md larger than the context
window. So from the day that script landed, the tail stopped running:

    box A (alpha): last precheck with sweeps_ran > 6 was 2026-08-17T11:34 -- the
                   SAME DAY iteration-open.py landed. 208h dark.
    box B (zeta):  last was 2026-08-22T05:32. 94.3h dark. Over the final 24h,
                   sweeps_ran == always_run_count on EVERY one of 35 rows.

Two agents, two boxes, one cause: fleet-wide, on evidence.

THE FIX THAT WAS PROPOSED AND WHY IT WOULD NOT HAVE WORKED. The originating goal
read "the fix is one line in iteration-open.sh's imperative, not a rewiring."
guard-399 amendment (2) falsifies that, measured: "MECHANIZING PROSE INTO A
`Bash:` LINE IS NOT A FIX ... prose and a `Bash:` line are the SAME ENFORCEMENT
CLASS: both require the model to elect to run them. Changing the FORM of an
instruction does not change WHO executes it." aspirations-precheck/SKILL.md
Step 0-open ALREADY says "resume at the first medium/deferrable sweep", and that
sentence is what was being skipped. A second sentence in a different file would
have been the same sentence. The operative test is not "is the invocation a
command?" but "WHO executes it -- a script, or a model reading a file?", and the
remedy guard-399 names is to move the call into a script the flow already runs.
That is this battery: iteration-open.sh runs it unconditionally, so no election
happens anywhere.

WHAT IT COSTS. A snapshot, and it has ROTTED -- keep it dated, never treat it
as current. All seven lanes as then registered, measured end-to-end on a fleet box
2026-08-26: ~16.1 s (monitor-stale 0.1, precheck-eval 9.0, blocker-recheck 0.6,
defer-recheck 2.2, precondition-defer-recheck 2.3, starvation 1.9), comfortably
inside iteration-open's 180 s per-stage budget AT THAT TIME. The corpus-scaling
lanes have since grown with the goal corpus (~5,000 goals now): measured on
2026-10-20 the full battery is 112.8 s end-to-end, with
precondition-defer-recheck 64.7 s standalone as the new slowest lane
(precheck-eval 27.4 s; 74-180 s on the fleet's slow boxes as the queue grew).
Inside the 180 s stage cap here with 63% headroom, but NOT comfortably: on a
slow or loaded box the battery crosses the cap and the lanes report BLIND,
which is the defect the per-lane override below exists to absorb for the
corpus-scaling lane without moving the uniform cap.

THE DROP DECISION IS HONORED HERE, UNLIKE THE ALWAYS-RUN BATTERY. Always-run
lanes never drop, so its `_meter_check` return is pure telemetry. Medium lanes
CAN drop (`zone_drop_rules`), so this battery must obey the answer it gets. It
does not hardcode "medium never drops today" -- that is true of the current
config and is exactly the assumption that rots. A dropped lane is reported in
`dropped[]`, never silently omitted (guard-1760).

WHY MEDIUM ONLY, AND WHY THAT IS A BOUNDARY RATHER THAN AN OMISSION. The
deferrable tier contains 0.5b.6 parent-supersession-sweep, 0.5b.7
unblock-parent-status-sweep and 0.5b.8 routing-audit-target-status-sweep, which
guard-4033 measured destroying a 5,748 B outcome_note. TWO SEPARATE DEFENSES ARE
AT ISSUE AND THEY HAVE DIFFERENT STATUSES. The first draft of this paragraph
conflated them and reached the right exclusion via two false reasons -- caught by
fresh-eyes review 2026-08-26 under guard-1685 (a TRUE measurement of the WRONG
object refutes a TRUE claim about the right one, and reads exactly like staleness):

  * LOST-UPDATE (do not write to a goal another agent just closed) -- SHIPPED.
    All three route through `_shared_stale_candidate_reason`, re-asserting the
    candidate predicate against the STORE OF RECORD, and
    tests/test_unblock_parent_lost_update_guard.py pins it. So "they bare-replace
    WITHOUT CHECKING claimed_by / in-progress" is FALSE as measured, and
    g-115-6332 is NOT an open blocker -- it is the goal that shipped this guard.
  * NOTE-PRESERVATION (when the write DOES proceed, keep the existing note) --
    ABSENT in 0.5b.6 and 0.5b.8; 0.5b.7 keeps it since g-391-421. Measured
    before that: `_compose_note` occurrences 0 / 0 / 0 against
    monitor-stale-check's 2; parent-supersession-sweep.py still builds a
    ~50-char f-string and hands it straight to `update-goal ... outcome_note`,
    which REPLACES (guard-1691 / guard-3626). THIS is guard-4033's actual claim
    and it STANDS.

The exclusion therefore holds on the second bullet alone: wiring three
bare-replacing sweeps to fire unconditionally from every agent's loop entry
would multiply that blast radius. Medium excludes all three.

MEDIUM IS NOT OUTCOME_NOTE-FREE -- do not read it that way when adding a lane.
`monitor-stale-check`, registered below, writes outcome_note. It is safe because
g-115-6415 gave it BOTH defenses (store-of-record re-read AND `_compose_note`
preservation), not because the medium tier excludes writers. The admission
predicate for a new lane is "does it bare-replace a field another agent owns?",
never "is it in the medium tier?".

`_NOT_COVERED` names the deferrable tier in every report so "7 lanes" is never
read as "the whole tail".

Output (guard-424 fail-loud-on-stderr; guard-614 structured on EVERY exit path):
  default -- one human line per lane WITH findings, then a summary:
      > FINDING: <lane> (phase <phase>) <detail>
      [medium-battery] 2 finding / 7 lanes (mode=apply, completeness=complete)
  --json  -- {checked_at, mode, status, completeness, lanes_registered,
              findings:[...], blind:[...], dropped:[...], uncovered:[...],
              executed:[...], error?}

Fail-open: any error prints the structured report (also to stderr) and exits 0.
The battery must never block the loop -- an entry gate that can refuse entry is
worse than the drift it corrects.

Invocation: `bash core/scripts/precheck-medium-battery.sh [--apply] [--json]`.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

# 120 s is the UNIFORM per-lane bound: it leaves headroom for a cold daemon
# without letting one wedged lane hold loop entry open. Mirrors the always-run
# battery deliberately. The "precheck-eval run-all is the slowest registered
# lane at 9.0 s measured" claim that sized it is STALE (): measured
# 2026-10-20 on a fleet box, precondition-defer-recheck is now the slowest lane at
# 64.7 s standalone (corpus-scaled: 74-180 s across the fleet's boxes as the
# goal corpus grew to ~5,000) and precheck-eval is 27.4 s, so the slowest lane
# has ~1.85x headroom, not the 16x the 9.0 s figure implied -- which does not
# survive in-battery load on a slow box. Lanes that scale with the corpus carry
# a per-lane override below INSTEAD of a blanket raise: a larger GLOBAL bound
# would let ANY wedged lane hold loop entry open for the longer window -- the
# exact cost the uniform 120 s was chosen to bound (the always-run sibling's
# test_other_lanes_keep_the_uniform_default pins that a blanket raise is the
# wrong fix for this defect class, ).
_LANE_TIMEOUT_S = 120

# PER-LANE OVERRIDE (), mirroring precheck-always-run-battery._LANE_
# TIMEOUT_OVERRIDE_S () for the same defect class. One uniform cap is
# wrong for a lane whose cost scales with the shared goal corpus:
# precondition-defer-recheck re-derives the deferred-goal population every pass,
# so it grows with the queue while the 120 s cap does not. On a loaded or slow
# box the in-battery run crosses 120 s (74-90 s standalone, >120 s in-battery,
# measured on two fleet boxes; 180.1 s standalone under 16 live worker bodies on
# foxtrot 2026-10-19), and the lane reports BLIND -- a truncation artifact of
# the bound, not a wrapper break, that reads like an unwired lane (guard-1641 /
# 2421 / 4093). The override gives the lane enough headroom to finish its worst
# measured standalone run (180 s) with margin, without moving the uniform cap
# every other lane keeps.
#
# The value is a MEASURED CEILING (180 s) plus margin, not an independent inner
# bound keyed off an env knob: unlike the always-run sibling's lane, this one
# has no inner call it must EXCEED (guard-918 has no analog here) -- its cost
# IS the lane itself, so the headroom is measured, not derived. This is NOT a
# scope error against the 180 s iteration-open stage cap: the stage cap is the
# OUTER bound that kills the whole battery and it stays the real guard on entry
# time, so a per-lane override cannot let one lane hold entry open past it. On
# the slowest boxes the stage cap fires first and the per-lane number is
# redundant (see the outcome note + the relayed follow-up) -- that is why the
# override is sized to the lane's own worst case, not to the stage cap.
_LANE_TIMEOUT_OVERRIDE_S = {
    "precondition-defer-recheck": 240,
}
# How many ids an `ids` finding prints before it says "(+N more)".
_IDS_SHOWN = 8
_METER = "aspirations-precheck-budget-meter.sh"


# --- the registry -----------------------------------------------------------
# INLINE ON PURPOSE, same reasoning as the sibling always-run battery: exactly
# one consumer, so a registry module would be the single-use abstraction
# implementation-discipline.md rule 3 forbids.
#
# `finds` semantics are inherited from precheck-always-run-battery.py so a reader
# of one can read the other -- counts, lists and false verbatim, plus one kind of
# this battery's own:
#   counts -- int key, >0 is a finding
#   lists  -- list key, non-empty is a finding
#   false  -- bool key, FALSE is a finding
#   ids    -- list key, non-empty is a finding AND the first ids are printed with
#             the count, because a bare count names nothing a reader can act on
#             (; the always-run sibling has no lane that needs it)
# Every lane additionally treats a non-empty `failed` list as BOTH finding and
# error, so a lane that half-worked is never reported clean.
#
# `meter_name` is a SEPARATE FIELD, never derived from `script`. The meter's
# sweep_tier() case arm keys on these exact strings; a script stem that missed an
# arm would WARN-default to `medium` -- which happens to be right for this
# battery and catastrophically wrong for the always-run one (). Keeping
# the field explicit means the two batteries stay readable against each other.
#
# `variants` exists for ONE lane: aspirations-recover-recurring takes --source
# and the tier table calls it twice (world, then agent). Modelling that as two
# registry rows would double-count the lane in `lanes_registered` and meter it
# twice under one name; modelling it as an arg list keeps one lane, one meter
# decision, and both invocations.
LANES = (
    {
        "name": "aspirations-recover-recurring",
        "phase": "0",
        "meter_name": "aspirations-recover-recurring",
        "script": "aspirations-recover-recurring.sh",
        "variants": (("--source", "world"), ("--source", "agent")),
        "apply_flag": False,   # no --apply; it recovers unconditionally
        "finds": {"counts": ("recovered",), "lists": (), "false": ()},
    },
    {
        "name": "monitor-stale-check",
        "phase": "0",
        "meter_name": "monitor-stale-check",
        "script": "monitor-stale-check.sh",
        "apply_flag": True,
        # `skipped` is NOT a finding: "no_current_run_id" is this lane's normal
        # quiet state on a box with no active monitor run, and firing on it would
        # make the battery noisy every iteration. completed_count/candidates are
        # the keys that mean work happened or is waiting.
        "finds": {
            "counts": ("completed_count",),
            "lists": ("candidates",),
            "false": (),
        },
    },
    {
        "name": "precheck-eval",
        "phase": "0.5.0",
        "meter_name": "precheck-eval",
        "script": "precheck-eval.sh",
        # Subcommand REQUIRED -- a bare call exits 2 (tier table, ).
        "extra_args": ("run-all",),
        # --apply arms pipeline-depth's §4 starvation fail-safe promote (B3,
        # ) -- run-all's only side effect, a no-op while
        # candidate_tier is OFF.
        "apply_flag": True,
        # `ids`, not `lists` (): the finding NAMES its flags. A bare `flags=N` printed a
        # mandated flag (`temp-pressure:temp_drain_stalled` = invoke /drain-temp THIS iteration)
        # byte-identically to a report-only one, and the mandated one was disposed as a standing
        # no-op in at least two recorded entries while its drain goal sat 55.8 h past a 48 h
        # bound (guard-7335).
        "finds": {"counts": (), "lists": (), "ids": ("flags",), "false": ()},
        # : NEVER fingerprinted, which is the pre-ledger behaviour (the finding
        # prints in full every entry). Its `flags` carry per-flag mandated actions, and a
        # no-op disposition made once would read as settled on every entry after it while the
        # flag stands -- the measured failure of guard-7335, which naming the flags above does
        # not remove. What would change this is  classifying the flags into ones
        # that hold and ones that call for action.
        "fp_off": "flags can mandate an action and a no-op recorded once would read as settled "
                  "while the flag stands (guard-7335); collapse waits for g-115-7285's flag "
                  "classification",
    },
    {
        "name": "blocker-recheck",
        "phase": "0.5b.0.5",
        "meter_name": "blocker-recheck",
        "script": "blocker-recheck.sh",
        # Resolved from config, not pinned -- see _blocker_age_hours().
        "dynamic_args": lambda: ("--max-age-hours", _blocker_age_hours()),
        "apply_flag": True,
        # NOT total_blockers: that counts rows in scope, not rows needing action,
        # so it fires every iteration (the guard-4093 lesson the always-run
        # battery learned on user-blocker-escalation-check's `eligible`).
        "finds": {"counts": ("matches_found", "cleared"), "lists": (), "false": ()},
    },
    {
        "name": "defer-recheck",
        "phase": "0.5b.4",
        "meter_name": "defer-recheck",
        "script": "defer-recheck.sh",
        "extra_args": ("--max-age-hours", "2"),
        "apply_flag": True,
        # NOT `details`: measured 20,170 B and always non-empty -- it is the
        # per-goal working set, not a finding. `would_clear` is the actionable
        # half; `eligible` is scope.
        "finds": {"counts": ("cleared",), "lists": ("would_clear",), "false": ()},
    },
    {
        "name": "precondition-defer-recheck",
        "phase": "0.5b.3",
        "meter_name": "precondition-defer-recheck",
        "script": "precondition-defer-recheck.sh",
        "extra_args": ("--max-age-hours", "2"),
        "apply_flag": True,
        # Same shape as defer-recheck, same reason for excluding `details`
        # (29,983 B measured). NOTE: this lane skips ~97% of its own eligible
        # population as free-form prose defers (measured 102 of 105 on a fleet box).
        # That is L2 evaluability, owned by  -- running the lane does
        # not fix it, and a green report here must not be read as "defers clear".
        # `uncovered_gate_goals` is the other skipped population: goals whose
        # predicates ALL pass while the defer text names a gate none of them
        # tests. The sweep counted them and nothing printed them, so a freeze
        # (up to the 120 h fail-open) was silent. Each is now a finding that names
        # the goals, so a reader tells a true protection from a misparse at a
        # glance (). `uncovered_gate_would_clear` is the part with no
        # opened safety net, held by the extra reference alone ().
        "finds": {"counts": ("cleared",), "lists": ("would_clear",),
                  "ids": ("uncovered_gate_goals", "uncovered_gate_would_clear"), "false": ()},
        # . `reason` is a failing predicate's own text and gains a "(cached
        # from <ts>, ttl N m)" suffix on a re-read, so it moves with the cache and not
        # the world; `scanned` / `skipped_free_form` count populations the payload does
        # not list. `details` is the per-goal working set the comment above already
        # keeps out of what counts as a finding, and `eligible` / `evaluated` count it:
        # all three moved over 31 minutes while only `would_clear` changed what the lane
        # had to say. The finding (`would_clear`, `cleared`, `uncovered_gate_goals`,
        # `uncovered_gate_would_clear`) stays in the fingerprint with its members.
        "fp_ignore": ("reason", "scanned", "skipped_free_form", "details", "eligible",
                      "evaluated"),
    },
    {
        # Sits beside defer-recheck deliberately: it reports the population
        # that lane SKIPS. defer-recheck clears a defer when the goal ids it
        # extracts have completed and records "no recognized dependency
        # pattern" otherwise — a bucket holding both "names no dependency"
        # (fine) and "names one the regex cannot see" (frozen until the
        # fail-open TTL, then re-derived by a Body, forever). Report-only;
        # guard-7217. Measured at wiring: 12 candidates over 3,035 goals.
        "name": "defer-citation-parity-check",
        "phase": "0.5b.4a",
        "meter_name": "defer-citation-parity-check",
        "script": "defer-citation-parity-check.sh",
        "apply_flag": False,   # report-only BY DESIGN — none may be added
        "finds": {"counts": ("flagged",), "lists": (), "false": ()},
        # . The four counters measure the corpus scanned and move whenever a
        # defer is written or cleared anywhere; the flagged goals (`no_capture`,
        # `partial_capture`) are enumerated and stay in the fingerprint. The rows
        # the precondition lane covers are not findings ().
        "fp_ignore": ("goals_scanned", "defers_total", "defers_naming_an_id",
                      "defers_asserting_a_dependency",
                      "covered_by_structured_predicates",
                      "covered_by_structured_predicates_count"),
    },
    {
        # The OTHER population precondition-defer-recheck skips, and the one
        # its own lane comment above calls out: `skipped_free_form`. The
        # consumer for it has existed since 2026-08-09 () —
        # defer-scope-coverage.py, with a shared vocabulary SSOT in
        # gates/defer_scope.py, a test file, and prose in defer-routing.md —
        # and until now it had ZERO call sites, in any battery, tier-table row
        # or skill. Its own docstring opens "Four recheck sweeps each PRINT an
        # exclusion count and nothing reads it"; that sentence described
        # itself. Wiring it is , which had asked for a reader to be
        # BUILT; one grep for the output class found the built one first.
        #
        # `--output json` is REQUIRED — this lane's default is human text,
        # which json.loads would classify BLIND (same trap, same fix, as
        # recurring-starvation-check below).
        #
        # total_keyable, NOT total_unkeyable, is the finding: keyable means
        # "the shared vocabulary recognizes this defer TODAY, so a scope could
        # be backfilled and the lane's own sweep would then reach it" — i.e.
        # reclaimable work. total_unkeyable is the floor and would fire every
        # iteration forever (the guard-4093 lesson blocker-recheck records
        # above: pick the key that means work, never the key that means scope).
        #
        # MEASURED AT WIRING (echo, 2026-09-22, 0.14s over three runs —
        # it is the cheapest lane in this battery): 134 excluded defers across
        # 5 lanes; precondition 100/13 keyable/87 unkeyable, credential
        # 20/13/7, unrouted 14/0/14, grant reports UNEXAMINED rather than a
        # misleading 0, user-leg measured empty.
        #
        # ONE DIVERGENCE, RECORDED NOT FIXED (out of this goal's scope): its
        # sibling precondition-defer-recheck.py reads the queue through the
        # daemon (_rt), while this consumer reads Path(WORLD_DIR)/
        # aspirations.jsonl off the filesystem — under STORAGE_BACKEND=
        # own-cloud that is the local read-through mirror (guard-980 /
        # guard-3864 / rb-7918). The wrapper was verified to produce output
        # byte-identical to a bare `py -3` run on this box, so nothing is
        # broken here today; the two lanes simply do not draw from the same
        # source, and a standing finding deserves the stronger one.
        "name": "defer-scope-coverage",
        "phase": "0.5b.4b",
        "meter_name": "defer-scope-coverage",
        "script": "defer-scope-coverage.sh",
        "extra_args": ("--output", "json"),
        "apply_flag": False,   # report-only BY DESIGN — none may be added
        "finds": {"counts": ("total_keyable",), "lists": (), "false": ()},
        # . This lane's finding is a COUNT with no member list, so the
        # per-lane `keyable` / `by_token` breakdown stays in the fingerprint: it is the
        # only thing that tells a changed keyable set from an unchanged one at an equal
        # total. The unkeyable floor moves whenever a defer is written, and is left out.
        "fp_ignore": ("total_excluded", "total_unkeyable", "unkeyable", "unkeyable_samples",
                      "total"),
    },
    {
        "name": "recurring-starvation-check",
        "phase": "0.5c.1",
        "meter_name": "recurring-starvation-check",
        "script": "recurring-starvation-check.sh",
        # --output json is REQUIRED: this lane's default is human text, which the
        # json.loads below would classify BLIND. Deliberately NOT tier `deferrable`
        # despite sitting among them -- it exists because a 5-day recurring blind
        # spot went unnoticed ().
        "extra_args": ("--output", "json", "--max-file", "1"),
        "apply_flag": True,
        "finds": {
            "counts": ("file_failures",),
            "lists": ("starved",),
            "false": (),
        },
        # . `ratio`, `declared_ratio` and `selector_excess_ratio` are
        # age_hours divided by an interval (454.6 / 64.04 = 7.1, measured), so they
        # move with the clock exactly as the age does; `stats` counts the scan. The
        # starved goals themselves (id, anchor, basis, interval) stay in.
        "fp_ignore": ("stats", "ratio", "declared_ratio", "selector_excess_ratio"),
    },
)

# The tail rows this battery deliberately does NOT run. Named in every report so
# "7 lanes" is never read as "the medium/deferrable tail is covered".
# NO SPELLED-OUT COUNT HERE. The first draft of this tuple said "20 lanes" when
# the tier table held 26 — stale before it was ever committed, which is precisely
# the failure precheck-always-run-battery.py's docstring records ("seven hardcoded
# 'five lanes' claims went stale the moment a sixth was registered ... no test can
# pin a sentence"). `iteration-open.sh --dry-run` prints the live number.
_NOT_COVERED = (
    ("deferrable tier", "dispatched by precheck-deferrable-battery.sh (g-115-8001), not by this battery"),
    (
        "0.5b.6 / 0.5b.7 / 0.5b.8",
        "outcome_note clobber risk under unconditional dispatch (guard-4033; the "
        "deferrable battery dispatches them DRY, never --apply; 0.5b.7 with "
        "--apply-healed, which closes false alarms only); "
        "0.5b.6 and 0.5b.8 bare-REPLACE outcome_note with no `_compose_note` "
        "preservation (measured 0/0, 2026-08-26), 0.5b.7 keeps it since "
        "g-391-421. The lost-update half shipped under g-115-6332; the "
        "preservation half of the other two has no owner yet",
    ),
)


def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _blocker_age_hours() -> str:
    """`proactive_escalation.blocker_age_hours` from aspirations.yaml.

    Read rather than hardcoded because the tier table's invocation for this lane
    is literally `--max-age-hours <config.proactive_escalation.blocker_age_hours>`
    -- a battery that pinned its own number would silently diverge from the
    documented behaviour the moment anyone tuned the config, and in the wrong
    direction: the config is 2, so a hardcoded 24 would have re-checked only
    blockers twelve times older than intended while every doc still said 2.
    Caught pre-merge 2026-08-26 by diffing the row against the config
    (communication-clarity rule 5, single source of truth).

    Fail-safe to the config's own default on any read error -- this runs at loop
    entry and must never raise.
    """
    try:
        from _yaml_load import safe_load as _safe_load

        cfg = _safe_load(
            (PROJECT_ROOT / "core" / "config" / "aspirations.yaml").read_text(
                encoding="utf-8"
            )
        ) or {}
        v = (cfg.get("proactive_escalation") or {}).get("blocker_age_hours")
        if isinstance(v, (int, float)) and v > 0:
            return str(int(v))
    except Exception:
        pass
    return "2"


def _run_bash(argv, timeout):
    """Run a core/scripts bash script. Return (rc, stdout, err_or_None, lane_stderr).

    err set == the lane could not be RUN at all (timeout / spawn failure). That
    is a BLIND lane, not a clean one -- the caller must not fold it into a zero.

    The 4th slot is the LANE's OWN stderr, and it is load-bearing for triage.
    Most lanes here are daemon-only wrappers whose entire failure path is
    `rt_no_daemon_error`: a diagnostic on STDERR, NOTHING on stdout, rc=1. With
    stderr dropped, every such blip reported as `unparseable output (rc=1):
    Expecting value: line 1 column 1 (char 0)` -- a string that names the JSON
    parser and never the cause, so a daemon outage and a genuine wrapper-API
    break are byte-identical in the report (guard-2586: a fallback path and a
    failure path must not emit the same message). Measured 2026-09-06:
    aspirations-recover-recurring came back BLIND with exactly that reason while
    the same lane, re-run through this same invocation shape, returned rc=0 and
    clean JSON -- so the blindness was transient and its one diagnostic was
    discarded here. Sibling instance of the same class, different file:
    g-115-7946 (deploy-hold-check queue fetch).

    Injected runners (tests, lane_runner=) may still return 3-tuples; the caller
    unpacks defensively, so this stays backward-compatible.
    """
    from _runtime_bash import bash_cmd  # guard-580 + guard-581

    full = bash_cmd(SCRIPT_DIR / argv[0], *argv[1:])
    try:
        r = subprocess.run(
            full, cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=timeout,
        )
        return r.returncode, r.stdout, None, r.stderr
    except Exception as exc:
        return None, "", f"{argv[0]}: {exc}", ""


def _is_worker_body(env=None):
    """True when this process is a worker Body rather than the reducer.

    Same predicate and same signal as iteration-open._is_worker_body and
    agent-watchdog.is_worker_body -- BODY_ROLE, injected by the PreToolUse bash
    hook. A one-line env read of an established signal, not a third definition of
    the role.
    """
    import os

    e = env if env is not None else os.environ
    return (e.get("BODY_ROLE") or "").strip().lower() == "worker"


def _meter(action, runner, sweep=None):
    """Call the budget meter. REFUSED ON A WORKER BODY -- inherited verbatim from
    iteration-open._meter, whose docstring carries the measurement: the state file
    `agents/<agent>/session/precheck-budget-state.json` is agent-wide and MEASURED
    SYNCABLE (owncloud_sync._is_machine_local returns False for it,
    2026-08-17). Its ruling is that "the LANES are safe to run from either role,
    the agent-wide METER WRITE is not", and that applies with EXTRA force to the
    `executed` records this battery writes: a worker's lane runs appended into the
    reducer's in-flight session would inflate the reducer's `tail_executed`, and
    two boxes doing read-modify-write on one syncable file can lose records
    outright. So a worker still runs every lane and still gets every finding; only
    the agent-wide write is withheld.

    Returning None here is load-bearing on the CHECK path: the caller treats None
    as RUN, so withholding the meter never withholds the work.
    """
    if _is_worker_body():
        return None
    argv = [_METER, action] + ([sweep] if sweep else [])
    # Same defensive unpack as the lane loop: _run_bash returns 4 slots, injected
    # runners may return 3. This is the SECOND call site of `runner` and it is
    # easy to miss -- a 3-only unpack here raises `too many values to unpack`
    # on the real runner and takes down every meter decision.
    _res = runner(argv, 30)
    rc, out, err = _res[0], _res[1], _res[2]
    if err is not None:
        return None
    return (out or "").strip() or None


def _findings_for(lane, payload):
    """Human detail strings for whatever this lane reported. Empty == clean.

    Same semantics as precheck-always-run-battery._findings_for for counts, lists
    and false (`ids` is this battery's own addition); kept as a sibling copy
    rather than a shared import because the two batteries are independently
    fail-open and a shared helper would couple their blast radii for a few lines
    of arithmetic.
    """
    out = []
    f = lane["finds"]
    for k in f.get("counts", ()):
        v = payload.get(k)
        if isinstance(v, int) and v > 0:
            out.append(f"{k}={v}")
    for k in f.get("lists", ()):
        v = payload.get(k)
        if isinstance(v, list) and v:
            out.append(f"{k}={len(v)}")
    for k in f.get("ids", ()):
        v = payload.get(k)
        if isinstance(v, list) and v:
            shown = ", ".join(str(x) for x in v[:_IDS_SHOWN])
            more = f" (+{len(v) - _IDS_SHOWN} more)" if len(v) > _IDS_SHOWN else ""
            out.append(f"{k}={len(v)}: {shown}{more}")
    for k in f.get("false", ()):
        if payload.get(k) is False:
            out.append(f"{k}=False")
    failed = payload.get("failed")
    if isinstance(failed, list) and failed:
        out.append(f"failed={len(failed)}")
    return out


def _lane_fp(lane, payload):
    """Content fingerprint of everything this lane reported, or None ().

    The import is guarded because the batteries are independently fail-open: a ledger
    helper that cannot load costs only the fingerprint, and a finding without one
    prints in full, exactly as it did before the ledger existed. iteration-open prints
    how many findings carried one, so a dead helper is visible there rather than here.
    The lane's `fp_view` narrows the payload to what defines its finding and its
    `fp_ignore` names keys measured to move on every run of an unchanged lane.
    """
    try:
        import finding_ledger
        return finding_ledger.lane_fingerprint(lane, payload)
    except Exception:
        return None


def _emit(report, as_json):
    if report.get("error"):
        # guard-424: precheck/gate scripts fail LOUD on stderr, never silent.
        print(f"[medium-battery] {report['error']}", file=sys.stderr)
    if as_json:
        print(json.dumps(report, ensure_ascii=False))
        return

    for e in report.get("findings", []):
        print(f"▸ FINDING: {e['name']} (phase {e['phase']}) {', '.join(e['detail'])}")
    for b in report.get("blind", []):
        print(f"▸ BLIND: {b['name']} (phase {b['phase']}) — {b['reason']}")
    for d in report.get("dropped", []):
        print(f"▸ DROPPED: {d['name']} (phase {d['phase']}) — {d['reason']}")

    n_find = len(report.get("findings", []))
    n_reg = report.get("lanes_registered", 0)
    mode = report.get("mode")
    comp = report.get("completeness")

    if n_find == 0 and comp == "complete":
        print(f"[medium-battery] all {n_reg} lanes clean (mode={mode})")
    elif n_find == 0:
        # guard-4093: this sentence must NOT read like "all clear".
        print(
            f"[medium-battery] NO FINDINGS REACHED — "
            f"{len(report.get('blind', []))} blind + "
            f"{len(report.get('dropped', []))} dropped of {n_reg} lanes, so this "
            f"is UNREACHABLE, not clean (mode={mode})"
        )
    else:
        print(
            f"[medium-battery] {n_find} finding / {n_reg} lanes "
            f"(mode={mode}, completeness={comp})"
        )


def run(as_json=False, apply=False, lane_runner=None) -> int:
    """Run every registered medium lane the meter allows; report what happened.

    lane_runner: injectable (argv, timeout) -> (rc, stdout, err) for tests.
    """
    runner = lane_runner or _run_bash
    report = {
        "checked_at": _now_iso(),
        "mode": "apply" if apply else "dry_run",
        "lanes_registered": len(LANES),
        "findings": [],
        "blind": [],
        "dropped": [],
        "executed": [],
        "uncovered": [
            {"name": n, "reason": r} for n, r in _NOT_COVERED
        ],
    }
    errors = []

    for lane in LANES:
        # HONORED, not telemetry -- see the module docstring. A meter that cannot
        # be reached returns None, which must mean RUN: the meter is a velocity
        # optimization and a meter bug must never silently disable a lane.
        decision = _meter("check", runner, lane["meter_name"])
        if decision == "drop":
            report["dropped"].append({
                "name": lane["name"], "phase": lane["phase"],
                "reason": "budget meter returned drop",
            })
            continue

        variants = lane.get("variants") or ((),)
        for variant in variants:
            argv = [lane["script"]]
            argv.extend(lane.get("extra_args", ()))
            dyn = lane.get("dynamic_args")
            if dyn is not None:
                argv.extend(dyn())
            argv.extend(variant)
            if apply and lane["apply_flag"]:
                argv.append("--apply")

            label = lane["name"] + (f" {' '.join(variant)}" if variant else "")
            # Defensive unpack: _run_bash yields 4 slots (the 4th is the lane's
            # own stderr, see its docstring), while injected runners in tests
            # return the historical 3. Never index [3] unconditionally.
            # PER-LANE OVERRIDE (): a corpus-scaling lane may carry a
            # larger cap than the uniform _LANE_TIMEOUT_S; every other lane keeps
            # the uniform 120 s, so one wedged lane elsewhere still dies at the
            # bound and cannot hold loop entry open (see the dict's comment).
            _lane_timeout = _LANE_TIMEOUT_OVERRIDE_S.get(lane["name"],
                                                         _LANE_TIMEOUT_S)
            _res = runner(argv, _lane_timeout)
            rc, out, err = _res[0], _res[1], _res[2]
            lane_err = _res[3] if len(_res) > 3 else ""
            if err is not None:
                report["blind"].append(
                    {"name": label, "phase": lane["phase"], "reason": err}
                )
                errors.append(err)
                continue
            try:
                payload = json.loads(out)
                if not isinstance(payload, dict):
                    raise ValueError(
                        f"expected a JSON object, got {type(payload).__name__}"
                    )
            except Exception as exc:
                # Unparseable output is BLIND, never clean.
                reason = f"unparseable output (rc={rc}): {exc}"
                # Name the CAUSE, not just the parser. Empty stdout + rc=1 is the
                # daemon-only wrappers' signature and their diagnostic lives on
                # stderr; without this the report cannot distinguish a daemon
                # blip from a wrapper-API break (guard-2586).
                if lane_err and lane_err.strip():
                    reason += f" | lane stderr: {lane_err.strip()[-300:]}"
                report["blind"].append(
                    {"name": label, "phase": lane["phase"], "reason": reason}
                )
                errors.append(f"{label}: {reason}")
                continue

            # The lane ran to completion and we parsed it. THIS is the moment the
            # execution record is earned -- emitted by this script, never by an
            # LLM reading a protocol file (guard-399 witness corollary). Recorded
            # only on the success path: a blind or dropped lane did NOT execute,
            # and a witness that fires for them would be the decoration
            # guard-5163 exists to refuse.
            # FIRES PER VARIANT, so `executed[]` and the meter's `tail_executed`
            # count INVOCATIONS, not lanes: aspirations-recover-recurring runs
            # twice (--source world, then agent) under ONE meter_name, so a clean
            # 7-lane run reports tail_executed=8. Verified live (ran:7 /
            # executed:8). Do NOT close the 7-vs-8 gap by hoisting this out of
            # the variant loop -- one record per invocation is what makes a
            # half-failed multi-variant lane visible instead of averaged away.
            _meter("executed", runner, lane["meter_name"])
            report["executed"].append(label)

            detail = _findings_for(lane, payload)
            if detail:
                item = {"name": label, "phase": lane["phase"], "detail": detail}
                fp = _lane_fp(lane, payload)
                if fp:
                    item["fp"] = fp
                report["findings"].append(item)

    # guard-4093: two ORTHOGONAL fields, never collapsed. A DROPPED lane is also
    # a lane we did not see, so it degrades completeness exactly as blindness
    # does -- the drop was deliberate, but the ignorance it produces is not.
    report["completeness"] = (
        "partial" if (report["blind"] or report["dropped"]) else "complete"
    )
    report["status"] = "findings" if report["findings"] else "clean"
    if errors:
        report["error"] = "lane_errors: " + "; ".join(errors)

    _emit(report, as_json)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--json", action="store_true", help="emit one JSON object")
    p.add_argument(
        "--apply", action="store_true",
        help="pass --apply to the lanes that take one (default: dry-run). "
             "The loop entry path uses this; manual invocation usually should not.",
    )
    args = p.parse_args()
    try:
        return run(as_json=args.json, apply=args.apply)
    except Exception as exc:  # fail-open: the battery must never block the loop
        rep = {
            "checked_at": _now_iso(), "mode": "apply" if args.apply else "dry_run",
            "lanes_registered": len(LANES), "findings": [], "blind": [],
            "dropped": [], "executed": [], "uncovered": [],
            "completeness": "partial", "status": "clean",
            "error": f"battery_failed: {exc}",
        }
        _emit(rep, args.json)
        return 0


if __name__ == "__main__":
    sys.exit(main())
