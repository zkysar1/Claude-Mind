"""precheck-always-run-battery — one call running every STANDALONE always-run
precheck lane under the budget meter and printing FINDINGS ONLY (g-115-6466).

WHY THIS EXISTS. aspirations-precheck/SKILL.md is 172,391 B / 2,695 lines / 50
`## Phase` headers (re-measured 2026-08-17; byte-identical to the earlier
measurement in the goal's progress_note). The per-iteration loop spec is larger
than the context window, so the reducer runs it from compaction memory and skips
phases -- and an always-run lane that lives only as an LLM-orchestrated phase is
skippable by construction. This is the g-115-2303 sentinel-battery /
g-115-2984 cadence-battery pattern applied to the always-run tier: post-compaction,
"run the always-run battery" is the ONE line that has to survive summarization,
and the output re-derives the full lane set from LANES so a phase can never
silently fall out of the protocol.

FINDINGS ONLY IS THE POINT, AND IT IS ALSO THE HAZARD. The six lanes emit
tens of kB of JSON between them on a quiet iteration (22,747 B measured when
the set was five -- the denominator is kept rather than silently rescaled). Printing that
every entry is exactly the context cost this goal exists to remove. But a
findings-only battery that stays quiet when a lane FAILED is guard-4093's defect:
"a zero with ANY blind lane is UNREACHABLE, not EMPTY". So this battery keeps two
ORTHOGONAL fields and never collapses them:

    status        did I find anything?      findings | clean
    completeness  did I see everything?     complete | partial

A clean run prints "all N lanes clean" ONLY when completeness == complete. With
any blind lane it prints NO-FINDINGS-REACHED and names the blind lanes, because
"found nothing" and "could not look" must never render identically. The natural
aggregator ("if all lanes blind -> blind") is the wrong one: one reachable lane
returning nothing would outvote every blind lane.

THE LANE SET IS SIX, NOT TEN, AND THE DIFFERENCE IS NOT AN OMISSION. The tier
table carries 10 always-run rows. Four of them (0-pre tree-debt-gate, 0-pre2
experience-archival-gate, 0-pre2.5 evolution-finalize-gate, 0-pre3
fresh-eyes-code-gate) have NO standalone script -- they are already dispatched by
`precheck-sentinel-battery.sh` and their bodies live in SKILL.md phase sections.
Wrapping them here would run them twice. This battery owns the six lanes that
have their own scripts; the report's `uncovered` list (from `_SENTINEL_DISPATCHED`)
names the other four so the split is visible rather than inferred.

METER NAME != SCRIPT NAME, AND THE MISMATCH IS LOAD-BEARING. The 0.5g.7 lane is
registered with the budget meter as `completed-not-closed-drain` while its script
is `completed-not-closed-slate.sh`. A registry that passed the script stem to the
meter would miss `sweep_tier()`'s case arm, hit the WARN-default `medium` tier,
and make an always-run lane DROPPABLE in a tight zone -- which is exactly the
g-115-3124 drift the meter's own comment records for dependency-timeout-check.
`meter_name` is therefore a separate field from `script`, never derived from it.

DRY-RUN IS THE DEFAULT AND THE MODE IS ALWAYS PRINTED. Four of the six lanes
send notifications and post to the board under `--apply`; the tier table calls
them with it. Defaulting to apply would make any manual or test invocation fire
real escalations, and defaulting to dry-run SILENTLY would turn the loop's
escalation lanes into no-ops the day the SKILL.md is rewired to call this. So the
default is dry-run, `--apply` passes through, and every report carries `mode` --
a reader can never mistake one for the other.

Output (guard-424 fail-loud-with-stderr; guard-614 structured on EVERY exit path):
  default -- one human line per lane WITH findings, then a summary:
      > FINDING: <lane> (phase <phase>) <detail>
      [always-run-battery] 2 finding / 6 lanes (mode=dry_run, completeness=complete)
  --json  -- {checked_at, mode, status, completeness, lanes_registered,
             findings:[...], blind:[...], uncovered:[...], error?}

Fail-open: any error prints the structured report (also to stderr) and exits 0.
The battery must never block the loop.

Invocation: `bash core/scripts/precheck-always-run-battery.sh [--apply] [--json]`.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

# handoff-aging-check scanned 2,616 records in the measurement run; 120 s leaves
# headroom without letting one wedged lane hold the loop entry open.
_LANE_TIMEOUT_S = 120

# PER-LANE OVERRIDE (). One uniform cap is wrong for a lane whose
# inner work is O(queue): dependency-timeout-check shells out to
# `goal-selector.sh blocked`, which re-scores the whole queue, and that call
# carries its OWN bound. A wrapper cap must EXCEED the inner window or it kills
# a call that is still legally running (guard-918) — and this one did: the
# uniform 120 s sat BELOW that lane's 180 s inner bound, so on any box slow
# enough to matter the lane was hard-killed with no payload and reported BLIND,
# while the honest `blocked_view_measured: false` it is built to emit could
# never be reached. Measured 2026-09-18 (echo, Linux 6.8.0-139-generic):
# the whole lane runs in 43.1 s here against 740 blocked goals, so this cap does
# not bind on a healthy box — it exists for the slow one, where the same shared
# queue cost foxtrot >180 s on 2026-09-13.
#
# Keyed off the SAME env knob the lane itself reads, so the two cannot drift
# into a fresh inversion; the headroom covers the lane's own non-selector work
# (goal index read, board scan). Lanes without an entry keep _LANE_TIMEOUT_S.
#
# A MALFORMED KNOB MUST NOT RAISE HERE — this import IS the loop-entry
# always-run tier, so a bare int() would let an empty or mistyped tuning value
# crash the whole battery, not just the one lane it tunes. Mirrors the
# identical guard at the lane's own read site; both fall back LOUDLY so a
# silently-ignored knob can never masquerade as an applied one.
_KNOB = os.environ.get("DEP_BLOCKED_VIEW_TIMEOUT_S")
try:
    _BLOCKED_VIEW_TIMEOUT_S = int(_KNOB) if _KNOB and _KNOB.strip() else 300
except ValueError:
    sys.stderr.write(
        "precheck-always-run-battery: DEP_BLOCKED_VIEW_TIMEOUT_S=%r is not an "
        "integer — falling back to 300s\n" % _KNOB)
    _BLOCKED_VIEW_TIMEOUT_S = 300
_LANE_TIMEOUT_OVERRIDE_S = {
    "dependency-timeout-check": _BLOCKED_VIEW_TIMEOUT_S + 60,
}
_METER = "aspirations-precheck-budget-meter.sh"


def _user_blocker_fp_view(payload):
    """What user-blocker-escalation-check SAYS, as against the list it scanned to say it
    (g-115-12270). Its finding is `all_clear == False`, which is its state for the whole
    of every digest window, so a reader dispositions the schedule verdict and what the
    sweep did -- not WHICH goals are waiting: that list gains a member each time any goal
    is routed to the user, and its per-goal ages are clocks. `results` therefore reduces
    to the SET of per-goal actions: one goal turning to would_escalate / escalated /
    failed changes the set, one more goal that would wait does not. Everything else
    (schedule verdict, stall findings, delivery, skip counters, the degraded-sweep
    flags) stays whole. A payload of any other shape comes back unchanged."""
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return payload
    view = dict(payload)
    view["results"] = sorted({str(r.get("action")) if isinstance(r, dict) else "?"
                              for r in results})
    return view


# --- HOLDING predicates () ----------------------------------------
# A lane's optional `holding` key is a function payload -> str | None. It returns a
# one-line reason when EVERY finding the lane raised is a mechanism working as designed,
# with nothing left for a reader to decide now, and None otherwise. The finding is still
# reported (iteration-open lists it under HOLDING every entry, so a change shows); it is
# only counted out of the findings that need a disposition. Each predicate reads fields
# the lane computed to say exactly this (a cooldown flag, a schedule verdict, a route)
# and never re-derives the lane's own rule (guard-2676). A doubt counts the finding: a
# missing key, a short list, a non-bool flag, a raise, or a lane that recorded a failure
# is None (`_holding_for`). Narrowing what alerts is the silent direction, so every
# predicate has a test that hands it one genuine action and expects the finding to count
# (guard-3351). Why this class exists: core/config/rationale/iteration-open-ledger.md.


def _every_candidate_on_cooldown(payload):
    """How many candidates the lane listed, when every one of them is in its escalation
    backoff, else None. The list must be the whole population (`candidate_count`) and a
    row without `on_cooldown` is not a yes."""
    cands = payload.get("candidates")
    if not isinstance(cands, list) or not cands:
        return None
    count = payload.get("candidate_count")
    if isinstance(count, int) and count != len(cands):
        return None
    if not all(isinstance(c, dict) and c.get("on_cooldown") is True for c in cands):
        return None
    return len(cands)


def _handoff_aging_holding(payload):
    n = _every_candidate_on_cooldown(payload)
    if n is None or payload.get("fired") or payload.get("rerouted"):
        return None
    split = payload.get("lane_split")
    if isinstance(split, dict) and split.get("mis_routed_count"):
        return None
    if any(c.get("mis_routed") for c in payload["candidates"]):
        return None
    return "%d aged handoff(s), every one already escalated and in its cooldown" % n


def _inbox_alert_age_holding(payload):
    n = _every_candidate_on_cooldown(payload)
    if n is None or payload.get("fired"):
        return None
    return "%d aged alert(s), every one already escalated and in its cooldown" % n


def _user_blocker_holding(payload):
    """`all_clear` is `due and not batch`, so it reads False for the whole of every window
    in which no digest is owed (guard-4620). Holding when the schedule was read, says no
    digest is due, and no row would escalate or has failed. A scan failure
    (`population_complete` is False) is a finding needing disposition, so it
    never counts as a design holding (g-353-103)."""
    if payload.get("population_complete") is False:
        return None
    sched = payload.get("schedule")
    if (not isinstance(sched, dict) or sched.get("read_ok") is not True
            or sched.get("due") is not False):
        return None
    results = payload.get("results")
    if not isinstance(results, list) or any(
            not isinstance(r, dict) or r.get("action") in ("would_escalate", "escalated", "failed")
            for r in results):
        return None
    until = sched.get("hours_until_next")
    return "no digest is due (%s%s)" % (
        sched.get("reason"), "" if until is None else "; next in %s h" % until)


def _dependency_timeout_holding(payload):
    """Every candidate sits under a declared owner-decided park: the lane records it and,
    by design, posts and routes nothing for it (route == skip_owner_decided)."""
    cands = payload.get("candidates")
    if not isinstance(cands, list) or not cands:
        return None
    if (payload.get("blocked_view_measured") is not True or payload.get("escalated")
            or payload.get("needs_user_notification")):
        return None
    if not all(isinstance(c, dict) and c.get("route") == "skip_owner_decided" for c in cands):
        return None
    return "%d dependency candidate(s), every one under a declared owner-decided park" % len(cands)


def _booked_run_holding(payload):
    """A queued step or a written note is the booking working as designed
    (core/config/conventions/booked-run.md). A dead end ("stuck"), a recorded failure
    or an unexpected payload still needs a reader."""
    if (payload.get("status") not in ("active", "ending") or payload.get("stuck") != ""
            or payload.get("failed") != []):
        return None
    return "the booked run queued its next work or wrote its progress note"


def _holding_for(lane, payload):
    """The reason this lane's finding is a mechanism holding as designed, or None. None is
    the default and the safe answer: no `holding` key, a lane that recorded a failure, a
    predicate that raises, or one that returns anything but a non-empty string."""
    fn = lane.get("holding")
    if fn is None:
        return None
    failed = payload.get("failed")
    if isinstance(failed, list) and failed:
        return None
    try:
        reason = fn(payload)
    except Exception as exc:
        sys.stderr.write("[always-run-battery] holding predicate of %s raised %s: %s -- the "
                         "finding counts\n" % (lane["name"], type(exc).__name__, str(exc)[:120]))
        return None
    return reason if isinstance(reason, str) and reason else None


# --- the registry -----------------------------------------------------------
# INLINE ON PURPOSE. `_cadence_registry` is a module because six scripts import
# it; this set has exactly one consumer, and a single-use registry module would
# be the abstraction implementation-discipline.md rule 3 forbids. The sibling
# precheck-sentinel-battery.py holds its registry inline for the same reason.
#
# `finds` is declarative rather than a per-lane function so that adding a lane is
# a data edit. Semantics:
#   counts  -- int key, >0 is a finding
#   lists   -- list key, non-empty is a finding
#   false   -- bool key, FALSE is a finding (an all_clear-style flag)
# Every lane additionally treats a non-empty `failed` list as BOTH a finding and
# an error, so a lane that half-worked is never reported as clean.
# `holding` (optional, ) is the one per-lane FUNCTION: see the HOLDING
# predicates above. It never changes what is a finding, only whether anything is left
# for the reader to decide about it.
#
# COUNTS IN THE PROSE ABOVE ARE PROSE. `len(LANES)` is the only authority for
# how many lanes this battery owns, and the report prints it at runtime. Seven
# hardcoded "five lanes" claims went stale the moment a sixth was registered
# ( fresh-eyes) -- the three ENFORCED registration sites (this tuple,
# the meter's always-run arm, the SKILL.md tier table) are pinned by
# test_budget_meter_sweep_tier_parity, but no test can pin a sentence. If you
# add a lane, re-grep this file for a spelled-out count before you commit.
LANES = (
    {
        "name": "inbox-alert-age-check",
        "phase": "0.5b.1b",
        "meter_name": "inbox-alert-age-check",
        "script": "inbox-alert-age-check.sh",
        "apply_flag": True,
        "finds": {"counts": ("candidate_count",), "lists": (), "false": ()},
        "holding": _inbox_alert_age_holding,
        # `scanned` counts alerts looked at, a population the payload does not list
        # (: a fingerprint key must define the finding, not the scan).
        "fp_ignore": ("scanned",),
    },
    {
        "name": "user-blocker-escalation-check",
        "phase": "0.5b.1c",
        "meter_name": "user-blocker-escalation-check",
        "script": "user-blocker-escalation-check.sh",
        "apply_flag": True,
        # This lane reports health as a POSITIVE flag rather than a count, so the
        # finding is all_clear == False. Reading `eligible` instead would fire on
        # every iteration: eligible counts rows in scope, not rows needing action.
        "finds": {"counts": (), "lists": (), "false": ("all_clear", "population_complete")},
        "holding": _user_blocker_holding,
        # . The verdict stands for a whole digest window, so what the next
        # entry must tell apart is the schedule and the sweep's actions: `fp_view` keeps
        # `results` as the set of per-goal actions. The population counters, `scanned` /
        # `eligible` and the schedule's two hour counters are the scan and the clock;
        # each moved over 31 minutes on a lane whose verdict did not (measured, see
        # core/config/rationale/iteration-open-ledger.md).
        "fp_view": _user_blocker_fp_view,
        "fp_ignore": ("scanned", "eligible", "user_participant", "human_blocked_defer",
                      "human_blocked_only", "hours_since_last_digest", "hours_until_next"),
    },
    {
        "name": "dependency-timeout-check",
        "phase": "0.5b.2",
        "meter_name": "dependency-timeout-check",
        "script": "dependency-timeout-check.sh",
        "apply_flag": True,
        "finds": {
            "counts": (),
            "lists": ("candidates", "escalated", "needs_user_notification"),
            # : the lane's inner goal-selector call can time out and
            # fail open, which used to render as scanned:0/eligible:0 with all
            # three lists empty -- byte-indistinguishable from a clean sweep on
            # the tier whose signal is not optional. The lane now reports
            # blocked_view_measured=False in that case; reading it here is what
            # turns the silent zero into a finding.
            "false": ("blocked_view_measured",),
        },
        "holding": _dependency_timeout_holding,
        # . `scanned` and `prose_only_dependencies` count populations the
        # payload does not list; the two `skipped_*` lists name goals that were
        # considered and are NOT findings (a goal that crosses the threshold moves
        # into `candidates`, which stays in the fingerprint).
        "fp_ignore": ("scanned", "prose_only_dependencies", "skipped_below_threshold",
                      "skipped_cooldown"),
    },
    {
        "name": "directive-mix-check",
        "phase": "0.5b.1d",
        "meter_name": "directive-mix-check",
        "script": "directive-mix-check.sh",
        # Read-only lane: it computes a mix and reports it. --apply is accepted
        # by the script for battery uniformity but changes nothing, so there is
        # no reason to pass it.
        "apply_flag": False,
        # Reports health as a POSITIVE flag, same idiom as
        # user-blocker-escalation-check above: the finding is
        # on_directive_ok == False. A COUNT would be exactly wrong here --
        # closes_on_directive reads healthiest at zero. (_findings_for only
        # consults lane["finds"], so a bespoke key would be silently ignored
        # and the lane would have a name but never report: guard-3531.)
        "finds": {"counts": (), "lists": (), "false": ("on_directive_ok",)},
        # . The closes counters, their percentage and the per-aspiration
        # tally are a rolling window: they move with every close anywhere in the fleet.
        # The verdict (`on_directive_ok`, `finding`, `finding_suppressed_reason`,
        # `floor_pct`) and the focus set stay in, so a flip is still a change.
        "fp_ignore": ("closes_on_directive", "closes_total", "excluded_no_stamp",
                      "on_directive_pct", "top_aspirations"),
    },
    {
        "name": "handoff-aging-check",
        "phase": "0.5b.2b",
        "meter_name": "handoff-aging-check",
        "script": "handoff-aging-check.sh",
        "apply_flag": True,
        "finds": {"counts": ("candidate_count",), "lists": (), "false": ()},
        "holding": _handoff_aging_holding,
        # Payload keys that move without the lane's state moving (; why
        # each is safe to leave out of the fingerprint:
        # core/config/rationale/iteration-open-ledger.md). Scan-volume counters
        # only (`scanned` is every goal looked at, which grows with any filing):
        # the handoffs that make a candidate stay in the fingerprint.
        "fp_ignore": ("scanned", "scanned_pending", "matched_count", "age_basis_breakdown"),
    },
    {
        "name": "board-ask-age-check",
        "phase": "0.5b.2c",
        # Explicit, per the meter-name trap above: sweep_tier()'s always-run arm
        # knows this exact string (-d), and a stem-derived name would
        # WARN-default to `medium` and make the ask clock droppable.
        "meter_name": "board-ask-age-check",
        "script": "board-ask-age-check.sh",
        # --apply posts the shared, cooldown-guarded `ask-aged` digest to the
        # coordination board (the fleet-manager check-in is pointed at it by a goal
        # note, see board-ask-age-check.py); without it the lane reports only.
        "apply_flag": True,
        # TOP-LEVEL keys only (guard-3531, guard-6374: _findings_for reads
        # nothing nested). own_aging_count is this agent's own backlog;
        # takeover_eligible_count is what any agent may take. The standing
        # backlog past the 72 h window is beyond_reach_count and is NOT a
        # finding: 267 of 452 unhandled pairs measured 2026-10-21 sat there, and
        # a count that never clears teaches every reader to skip the line.
        # wedge_unanswered_count and wedge_bumped are the merge-wedge pass
        # (, merge_wedge_aging.py): worker escalations nobody answered.
        "finds": {"counts": ("own_aging_count", "takeover_eligible_count",
                             "wedge_unanswered_count"),
                  "lists": ("wedge_bumped",), "false": ()},
        # `posts_read` and `asks_assessed` are how much of the board the scan covered:
        # they grow with the board, not with the aging asks (; both moved over
        # 31 minutes). Measured on a clean run, so the first entry that carries a finding
        # from this lane may refine the list. The wedge rows carry ages and the tally
        # moves with the board; `wedge_unanswered_ids` stays in the fingerprint.
        "fp_ignore": ("posts_read", "asks_assessed", "wedge_unanswered", "wedge_tally",
                      "wedge_thresholds"),
    },
    {
        "name": "inbound-drain",
        "phase": "0.5b.1e",
        # Explicit, per the meter-name trap above: sweep_tier()'s always-run arm
        # knows this exact string, and a stem-derived name would WARN-default to
        # `medium` -- which on this lane means a member's queued instruction sits
        # undrained on whichever iterations the budget is tight.
        "meter_name": "inbound-drain",
        # The audited entry point for the `inbound-drain` Pattern B executable
        # hook slot -- NOT the domain drain itself. Core names the slot, never a
        # world artifact (core/config/conventions/domain-hooks.md). A world that
        # does not fill the slot reports `no-slot` and this lane is a silent
        # no-op, which is the supported fresh-world configuration.
        "script": "inbound-drain-run.sh",
        # --apply IS the lane. A report-only registration would leave the drain
        # with no call site, which at rest is indistinguishable from a drain that
        # runs and finds nothing -- the defect this wiring exists to close.
        "apply_flag": True,
        "extra_args": ("--json",),
        # `drained` is a finding because it is NEWS: goals just entered the queue
        # from outside the loop. `quarantined` flags residue a human should look
        # at. Per-environment failure counts are folded into the universal
        # `failed` list by the runner -- nested counts are invisible to
        # _findings_for, which reads TOP-LEVEL keys only (guard-3531).
        "finds": {"counts": ("drained", "rejected", "quarantined"), "lists": (), "false": ()},
    },
    {
        "name": "pending-questions-migrate",
        "phase": "0.5b.1f",
        "meter_name": "pending-questions-migrate",
        "script": "pending-questions-migrate.sh",
        # --apply IS the lane ( u5): without it the script only plans. `filed` is NEWS
        # (questions just became goals); `left_behind` counts entries it could not move, named in
        # `problems`. Top-level keys, because _findings_for reads nothing nested (guard-3531).
        "apply_flag": True,
        "finds": {"counts": ("filed", "left_behind"), "lists": (), "false": ()},
    },
    {
        "name": "completed-not-closed-drain",
        "phase": "0.5g.7",
        # NOT derived from `script` -- see the module docstring. The meter's
        # sweep_tier() case arm knows this name; the script stem would WARN-default
        # to `medium` and make an always-run lane droppable.
        "meter_name": "completed-not-closed-drain",
        "script": "completed-not-closed-slate.sh",
        # Report-only by contract: it has no --apply and must never be handed one.
        "apply_flag": False,
        "extra_args": ("--json",),
        "finds": {"counts": (), "lists": ("slate",), "false": ()},
        # . `population` tallies every completed-but-open goal by holder;
        # only the slate is listed, so the tally moves with each claim anywhere. The
        # slate members (goal id, holder, claim) stay in the fingerprint.
        "fp_ignore": ("population",),
    },
    {
        "name": "world-script-crlf-check",
        "phase": "0.5g.8",
        # Registered in sweep_tier()'s always-run arm under this exact name. See
        # the meter-name trap above: the script stem happens to match here, but
        # the field stays explicit so a future rename cannot silently demote an
        # always-run lane to droppable.
        "meter_name": "world-script-crlf-check",
        "script": "world-script-crlf-check.sh",
        # Report-only by contract: it has no --apply and must never be handed one.
        # Repairing a *.sh under world/ writes into a live own-cloud-synced store
        # and can race the sync; the 2026-08-22 repair needed a content-
        # preservation assertion to be safe ().
        "apply_flag": False,
        "finds": {"counts": (), "lists": ("offenders",), "false": ()},
    },
    {
        "name": "close-phase-skip-check",
        "phase": "0.5g.9",
        # Explicit, per the meter-name trap above: sweep_tier()'s always-run arm
        # knows this exact string, and a stem-derived name would WARN-default to
        # `medium` and make an always-run lane droppable.
        "meter_name": "close-phase-skip-check",
        "script": "close-phase-skip-check.sh",
        # Report-only by contract: there is no --apply and there must never be
        # one. The remedy for a detected skip is a judgment call, and an
        # automatic re-fire would write loop_state off a heuristic population.
        "apply_flag": False,
        "extra_args": ("--json",),
        # `skipped` ONLY. `bump_noop` is deliberately NOT a finding: it is the
        # already-self-healed cause (iteration-close.sh detects it, ledgers it and
        # re-fires), so alarming on it would re-raise something handled. And
        # `indeterminate` is not a finding either -- it means the lane was BLIND,
        # which the payload reports through `completeness`, never through status.
        "finds": {"counts": (), "lists": ("skipped",), "false": ()},
    },
    {
        "name": "tree-write-conflict-check",
        "phase": "0.5g.10",
        # Explicit, per the meter-name trap above: sweep_tier()'s always-run arm
        # knows this exact string, and a stem-derived name would WARN-default to
        # `medium` and make an always-run lane droppable.
        "meter_name": "tree-write-conflict-check",
        "script": "tree-write-conflict-check.sh",
        # --apply IS the lane: it remembers the rows it reported. Without it every
        # iteration would report the same conflict again ( outcome 2).
        "apply_flag": True,
        # `new_diverged` is NEWS: a tree node changed under a session about to write
        # it. `legacy_unverified` and the fence liveness counts are informational
        # and deliberately NOT findings (a fresh box has no baselines).
        "finds": {"counts": ("new_diverged",), "lists": (), "false": ()},
    },
    {
        "name": "booked-run",
        "phase": "0.5b.1g",
        # In sweep_tier()'s always-run arm by this exact name: a booked run's next step must
        # not wait for an iteration with budget to spare.
        "meter_name": "booked-run",
        "script": "booked-run.sh",
        # --apply IS the lane: without it the tick only plans, so nothing would queue the next
        # learning step or write the day's note. With no booking the wrapper answers from bash
        # alone and reports zero (core/config/conventions/booked-run.md).
        "apply_flag": True,
        "extra_args": ("tick", "--json"),
        "finds": {"counts": ("filed", "notes_written"), "lists": (), "false": ()},
        "holding": _booked_run_holding,
    },
)

# The always-run rows this battery deliberately does NOT run, because they have no
# standalone script and are already dispatched by precheck-sentinel-battery.sh.
# Named in the report so "6 lanes" is never read as "the whole always-run tier".
_SENTINEL_DISPATCHED = (
    ("0-pre", "tree-debt-gate"),
    ("0-pre2", "experience-archival-gate"),
    ("0-pre2.5", "evolution-finalize-gate"),
    ("0-pre3", "fresh-eyes-code-gate"),
)


def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _run_bash(argv, timeout):
    """Run a core/scripts bash script. Return (rc, stdout, err_or_None).

    err set == the lane could not be RUN at all (timeout / spawn failure). That
    is a BLIND lane, not a clean one -- the caller must not fold it into a zero.
    """
    from _runtime_bash import bash_cmd  # guard-580 + guard-581

    full = bash_cmd(SCRIPT_DIR / argv[0], *argv[1:])
    try:
        r = subprocess.run(
            full, cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=timeout,
        )
        return r.returncode, r.stdout, None
    except Exception as exc:
        return None, "", f"{argv[0]}: {exc}"


def _meter_check(lane_name, runner):
    """Log this lane's meter decision. Always-run lanes never drop, so the return
    is telemetry, not a gate -- but skipping the call would lose the per-sweep
    elapsed-ms record the drop-log is built from."""
    rc, out, err = runner([_METER, "check", lane_name], 30)
    if err is not None:
        return None
    return (out or "").strip() or None


def _findings_for(lane, payload):
    """Return a list of human detail strings for whatever this lane reported.

    Empty list == this lane is genuinely clean. A lane whose payload could not be
    parsed never reaches here; that is a BLIND lane, handled by the caller.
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
    for k in f.get("false", ()):
        if payload.get(k) is False:
            out.append(f"{k}=False")
    # Universal: a lane that recorded its own failures is never clean.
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
        print(f"[always-run-battery] {report['error']}", file=sys.stderr)
    if as_json:
        print(json.dumps(report, ensure_ascii=False))
        return

    for e in report.get("findings", []):
        if e.get("holding"):
            print(f"▸ HOLDING: {e['name']} (phase {e['phase']}) "
                  f"{', '.join(e['detail'])} -- {e['holding']}")
            continue
        print(
            f"▸ FINDING: {e['name']} (phase {e['phase']}) {', '.join(e['detail'])}"
        )
    for b in report.get("blind", []):
        print(f"▸ BLIND: {b['name']} (phase {b['phase']}) — {b['reason']}")

    # A HOLDING finding () is reported and needs no disposition: n_find counts the rest.
    n_hold = sum(1 for e in report.get("findings", []) if e.get("holding"))
    n_find = len(report.get("findings", [])) - n_hold
    n_reg = report.get("lanes_registered", 0)
    mode = report.get("mode")
    comp = report.get("completeness")

    if n_find == 0 and n_hold == 0 and comp == "complete":
        print(f"[always-run-battery] all {n_reg} lanes clean (mode={mode})")
    elif n_find == 0 and n_hold == 0:
        # guard-4093: this is the sentence that must NOT read like "all clear".
        print(
            f"[always-run-battery] NO FINDINGS REACHED — {len(report.get('blind', []))} "
            f"of {n_reg} lanes blind, so this is UNREACHABLE, not clean "
            f"(mode={mode})"
        )
    elif n_find == 0:
        print(
            f"[always-run-battery] no finding needs disposition; {n_hold} holding "
            f"(no action available now) / {n_reg} lanes "
            f"(mode={mode}, completeness={comp})"
        )
    else:
        print(
            f"[always-run-battery] {n_find} finding / {n_reg} lanes "
            f"(mode={mode}, completeness={comp})"
            + (f"; {n_hold} holding (no action available now)" if n_hold else "")
        )


def run(as_json=False, apply=False, lane_runner=None) -> int:
    """Run every registered always-run lane; report findings and blindness.

    lane_runner: injectable (argv, timeout) -> (rc, stdout, err) for tests.
    """
    runner = lane_runner or _run_bash
    report = {
        "checked_at": _now_iso(),
        "mode": "apply" if apply else "dry_run",
        "lanes_registered": len(LANES),
        "findings": [],
        "blind": [],
        "uncovered": [
            {"phase": p, "name": n, "dispatched_by": "precheck-sentinel-battery.sh"}
            for p, n in _SENTINEL_DISPATCHED
        ],
    }
    errors = []

    for lane in LANES:
        _meter_check(lane["meter_name"], runner)

        argv = [lane["script"]]
        argv.extend(lane.get("extra_args", ()))
        if apply and lane["apply_flag"]:
            argv.append("--apply")

        rc, out, err = runner(
            argv, _LANE_TIMEOUT_OVERRIDE_S.get(lane["name"], _LANE_TIMEOUT_S))
        if err is not None:
            report["blind"].append(
                {"name": lane["name"], "phase": lane["phase"], "reason": err}
            )
            errors.append(err)
            continue
        try:
            payload = json.loads(out)
            if not isinstance(payload, dict):
                raise ValueError(f"expected a JSON object, got {type(payload).__name__}")
        except Exception as exc:
            # Unparseable output is BLIND, never clean. All six lanes emit JSON
            # on stdout by default (measured); a non-JSON body means the lane
            # broke or changed shape, and either way we did not see its findings.
            reason = f"unparseable output (rc={rc}): {exc}"
            report["blind"].append(
                {"name": lane["name"], "phase": lane["phase"], "reason": reason}
            )
            errors.append(f"{lane['name']}: {reason}")
            continue

        detail = _findings_for(lane, payload)
        if detail:
            item = {"name": lane["name"], "phase": lane["phase"], "detail": detail}
            fp = _lane_fp(lane, payload)
            if fp:
                item["fp"] = fp
            holding = _holding_for(lane, payload)
            if holding:
                item["holding"] = holding
            report["findings"].append(item)

    # guard-4093: two ORTHOGONAL fields. ANY blind lane -> partial; never "if all
    # blind", which lets one reachable empty lane outvote every blind one.
    report["completeness"] = "partial" if report["blind"] else "complete"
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
        help="pass --apply to the four notification lanes (default: dry-run). "
             "The loop entry path uses this; manual invocation usually should not.",
    )
    args = p.parse_args()
    try:
        return run(as_json=args.json, apply=args.apply)
    except Exception as exc:  # fail-open: the battery must never block the loop
        rep = {
            "checked_at": _now_iso(), "mode": "apply" if args.apply else "dry_run",
            "lanes_registered": len(LANES), "findings": [], "blind": [],
            "uncovered": [], "completeness": "partial", "status": "clean",
            "error": f"battery_failed: {exc}",
        }
        _emit(rep, args.json)
        return 0


if __name__ == "__main__":
    sys.exit(main())
