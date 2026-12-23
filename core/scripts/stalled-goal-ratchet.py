#!/usr/bin/env python3
"""Stalled-goal ratchet — how many goals have been NON-EXECUTABLE too long.

THE GAP THIS FILLS. The fleet has a rich family of per-class escape hatches:
the 120h `defer_reason_timeout_hours` fall-through, `handoff-aging-check`
(72h), `dependency-timeout-check`, `blocked-signal-resolution-check`,
`user-blocker-escalation-check`, `precondition-defer-recheck`. Each one asks
"is THIS class of block still valid?" and each answers correctly. None of them
asks the question a human asks: **this goal has not been runnable for three
weeks — is it still worth carrying?**

Measured on the live corpus 2026-09-04 (alpha, desktop-host), 129 deferred
goals: median current-defer age 3.6d (healthy), p90 14.2d, max 40.1d. Sixteen
goals were past the 120h TTL with no time gate, not human_blocked, and absent
from the scored set. Their causes spanned FIVE classes — handoff-gated (4),
routed-but-owner-busy (4), dependency chains (4), preconditions (1), plain
defer (1) — plus two carrying `status=blocked` with a NULL clock. Every one was
correctly blocked by its own class's rules. That is the point: correctness per
class does not bound total time, so "forever" is nobody's alarm.

WHY A RATCHET AND NOT A GATE (rb-8533: fixable-danger detectors hard-alarm,
unfixable-debt detectors ratchet). These goals are blocked for real reasons the
fleet cannot dissolve on demand — a human approval, a peer Body's queue, an
unshipped dependency. A gate here would refuse legitimate writes and be
overridden into irrelevance, which is how `post-recovery-edit-gate` nearly
died. A ratchet instead makes the debt VISIBLE and MONOTONE: the count may
shrink freely and never grow silently. That also serves the standing operator
directive to prefer time-to-detection over explanation (`learning-philosophy.md`
§ "Detection outranks attribution").

═══ THE ANTI-LAUNDERING PROPERTY — the load-bearing design choice ═══

Every existing clock ages on a field that the act of re-blocking RESETS:
`cmd_update_goal` re-stamps `defer_reason_set_at` on each new defer_reason. So
a goal re-deferred every four days is permanently young to every sweep, with
no dishonesty required by anyone — each individual defer is fresh and true.

`stall_age_days` therefore takes the **MAXIMUM** age over every available
clock, never the most recent one. `blocked_since` is set once and not
re-stamped, so when a re-defer resets `defer_reason_set_at`, the older
`blocked_since` still wins and the measured stall does not shorten. Rewriting
the reason cannot buy time. `test_rewriting_the_defer_reason_cannot_reset_the_clock`
pins this; it is the reason this module exists rather than another age check.

═══ POPULATION: the selector's own `blocked[]`, never "absent from scored" ═══

The population is exactly the set `goal-selector.sh blocked` reports. It is NOT
"every non-terminal goal missing from the scored set" — that was this module's
first predicate and it was wrong by 66 goals, because the scored set is ONE
agent's vantage and legitimately omits goals that are claimed, routed to
another Body, or recurring-but-not-due. Measured while seeding: 2,418
non-terminal goals, 1,852 scored, 499 in `blocked[]`; the naive predicate put
423 goals in the drift bucket of which only 357 were blocked at all, and the
other 66 were healthy recurring goals like "Check agent email inbox".

The selector owns the definition of non-executable, so this reads it rather
than re-deriving a second one that would drift silently — the guard-1802 class
(a predicate wider or narrower than the gate that creates its population).

═══ `no_clock` — reported, NOT counted, and why that is not a dodge ═══

357 of the 499 blocked goals have no usable timestamp: a goal blocked by an
unmet `blocked_by` while `status` stays `pending` never receives
`blocked_since`, since `cmd_update_goal` sets that field only on a
`status→blocked` write. For those, stall duration is not long or short — it is
UNKNOWN, and folding an unmeasurable 357 into a measurable 22 would swamp the
signal 16:1 and make every future reading unreadable.

So `drift_total` counts only what is measured, and `no_clock` rides in the
breakdown as a COVERAGE figure: how blind the instrument currently is. It is
real drift with a real remedy (give those goals a clock), but it is a different
metric with a different fix, and mixing them would hide both. Worth its own
baseline key once someone owns that backfill; deliberately not claimed here.

═══ THE `no_clock` FIGURE IS SPLIT BY REASON (g-115-9632, guard-6445) ═══

The population is the selector's `blocked[]`, and that list answers "which goals
cannot run FOR THIS CALLER", not "which goals are stuck". Three block_reason
values are runner-relative (`routed_to_agent`, `not_my_lane`,
`fresh_session_only`) and `candidate_tier` is a goal that is not active yet. A
goal blocked only for one of those has no clock because nothing ever blocked it,
so counting it as a coverage gap was the defect, not the missing stamp.

Measured 2026-10-02 from one caller's vantage (the canonical dry run joined by
goal id to `goal-selector.sh blocked`, 691 blocked rows): the 578 no_clock goals
were routed_to_agent 442, candidate_tier 75, precondition_unmet 27,
hypothesis_gate 23, deferred 6, not_my_lane 5. That is 522 (90%) caller-relative
or not yet active, and 56 intrinsic. All 448 routed rows named a peer and none
named the caller, which is why the figure swings by hundreds between callers. No
no_clock goal was status=blocked, and none was dependency-blocked (the 24
dependency goals all carried a clock), so the account of what no_clock holds in
the previous section is a 2026-09-04 reading, not a standing fact.

So an UNCLOCKED goal is reported under its reason class: `runner_relative`,
`candidate`, or `no_clock`, which now means "blocked for a reason true for
everyone, age unknown" and also holds any reason this module does not know (a
new selector reason must land in the old reported-not-counted bucket, never
vanish). A CLOCKED goal is aged exactly as before, whatever its reason, so
routing a stalled goal to a peer cannot lift it out of `stalled_goals`.
`drift_total` and `human_blocked_total`, the two baseline keys, are unchanged by
construction (as of that change; OWNER QUESTIONS below moves the second key). Only the
unmeasured remainder is named, and the printed
"of N blocked" no longer counts the first two buckets.

═══ `scheduled` — a wait with a KNOWN END is not an unknown age (g-115-9259) ═══

What stamps a clock: `cmd_update_goal` writes `blocked_since` on a status→blocked write and
`defer_reason_set_at` on a defer_reason write, so a block that goes through a write carries one. Measured
2026-10-03 over the selector's 722 blocked rows (the ratchet's own loaders, one snapshot): explicit_status
10 of 10 clocked, dependency 24 of 24, deferred 67 of 72. Every other unclocked goal is blocked by a pure
function of its own fields at read time, so there is no block EVENT to recover: caller routing (449),
candidate tier (105), a future `deferred_until` (5), a future `resolves_no_earlier_than` (21), and
`verification.preconditions` (28 goals, 36 predicates: command_succeeds 18, after_time 7,
goal_completed_after 5, pr_merged 4, metric_threshold 1, file_check 1).

No stored field carries a blocked-since for them either. A complete key survey of the 54 goals that were
unclocked then found `created_at` (all), `last_modified` (36), `deferred_until` (the 5 dated waits) and
bookkeeping stamps that record the LAST claim, shelve, abstention or rehome, never when a wait began.
The per-write `.history` is a partial stand-in at best. Measured the same day over this box's 14721
goal-queue manifests (58 days): 7 of the 54 are named at all (6 of them first by a `claim`), and a
gate-related write is named for at most 4 (one add-goal, and `verification` or `status` updates whose
values the summary does not carry). That history is machine-local (the store backend calls it so, and the
shared store holds 0 keys under `.history/`), so another box's writes are out of reach from here.

Backfilling a `blocked_since` onto them was considered and REJECTED, for three reasons that do not depend
on each other. It would invent a moment (the creation date is not when the goal became blocked, and
`blocked_since` is set once, by a status write). It would turn waits that end by themselves into
`stalled_goals` debt the fleet cannot clear before the date, the permanent-regression shape the
human_blocked key was split out to avoid. And the history cannot supply it evenly: it reaches at most 4 of
the 54, and only where this box wrote the gate, so a clock built from it would age a goal or not by where
its gate happened to be written. The remedy therefore stays reporting, and the 26 goals whose end
is dated are named `scheduled`: "blocked too long" has no answer until the date passes, and the selector
stops blocking them by itself when it does. `hypothesis_gate` is emitted only while the date is ahead
(goal-selector.py, the resolves_no_earlier_than branch), so that reason alone proves it. `deferred` has
several doors (a defer_reason, a handoff, a never-expiring prefix, a dated `deferred_until`), so it counts
only when the goal's own `deferred_until` is still ahead (the deferred_until branch). A CLOCKED goal is
aged first, whatever its date, so a date cannot lift a stall out of `stalled_goals`.

What stays in `no_clock` is the precondition-gated 28: a probe or an event, except that 7 of them carry an
`after_time` predicate, a window whose end is kept inside the precondition object, which this module does
not parse. Some are gates on the caller's own machine (7 of the 28 have a predicate id naming a platform,
host, box or desktop), which the selector evaluates where it runs. Their wait had no recorded start; the
next section ages and counts them (g-115-15099).

═══ STORED WAITS — the `no_clock` goals an unmet wait holds are aged and counted (g-115-15099) ═══

The remainder above grew 28 -> 36 -> 48 -> 68 while nothing aged or counted it, and a re-gate could walk a
stalled goal into it unseen: g-374-297 left `stalled_goals` on 2026-11-13 when its defer became a stored wait,
which carries no clock. Three things close that:

1. COUNT. Every `no_clock` goal's stored waits are evaluated with predicate.py (command probes that declare a
   cache are answered from the cache the selector just filled). A goal with at least one unmet wait counts
   under its OWN key (`no_clock_unmet_wait_goals`); one whose waits all pass, or that stores none, does not.
   `stalled_goals` is untouched, so no series break. A goal whose waits could not be evaluated at all is
   listed as unreadable and the key is not recorded that run, so a broken evaluator cannot set a low floor.
   Every not-due release fills this count, so a rise is queue growth: it ratchets and prints, but it never
   fails the opt-in hard gate.
2. AGE. Each such goal carries a number of days and the basis for it: the `held_since` stamp that
   goal-precondition-set.py writes on a wait (the oldest start it knows, so a re-key keeps the first date;
   none when the goal already holds an unstamped wait),
   or the stall start remembered from before a re-gate, whichever is older. With neither, `created_at`,
   reported as the upper bound it is. A recurring goal is floored at its last run.
3. REMEMBER. The `stalled_goals` entry stores `stalled_since` for every stalled goal. A goal in it that is
   still blocked, no longer stalled, and held by an unmet wait is reported as re-gated, with the old age, on
   every run until it stops being blocked that way.

═══ `human_blocked:` gets its OWN ratchet — the second anti-laundering move ═══

A `human_blocked:` defer is by design un-clearable by any agent
(`STRUCTURED_DEFER_PREFIXES`, g-115-1646), so folding it into `stalled_goals`
would produce a floor the fleet cannot ratchet down — a permanent `regressed`
verdict that trains readers to ignore the metric.

But simply EXCLUDING it opens the laundering vector this module was built to
close, one level up: rewriting a stalled goal's `defer_reason` to start
`human_blocked:` would drop it out of `drift_total` at no cost, and nothing
would notice. The MAX-clock defends the age; nothing would defend the bucket.

So the human_blocked count is a SECOND baseline key (`human_blocked_work_goals`;
the next section says why it is no longer `human_blocked_goals`), ratcheting
independently in the same file under the same lock. Relabeling now MOVES debt
rather than deleting it — one counter falls, the other rises, and the rise is a
visible `regressed`. Read the second key as a QUEUE DEPTH for the operator, not a
defect count: a rise means the human's queue grew, which is worth seeing and is
nobody's bug. That is why neither key hard-gates by default.

═══ OWNER QUESTIONS — counted apart, reported, never ratcheted (g-115-13265) ═══

A pending question is a goal (g-115-13149): it carries a `human_blocked:` defer and
NO stall clock field, only `created_at`. When questions became goals the human_blocked
count jumped (11 -> 24 on 2026-10-24) by a population change, not by new stalls, and the
key read REGRESSED on every run after. The decision, and why it is not an exit:

1. CONSERVATION. Every `human_blocked:` goal lands in exactly one visible figure:
   `human_blocked` (keyed) or `owner_question` (reported). The pair sums to what the single
   key counted, so the split cannot lower the total
   (`test_a_question_goal_is_counted_apart_and_never_dropped`).
2. THE CARVE-OUT IS NOT AN EXIT. A question's identity is two registered goal fields
   (`origin_signal` and the writer's description marker; `pqg.is_question_goal` wants both)
   that an update can rewrite after filing, so identity alone cannot earn it. The goal must
   also carry NO stall clock. The filer stamps none (all 10 live questions had created_at
   only on 2026-11-09), and every sanctioned defer or block write stamps
   `defer_reason_set_at` or `blocked_since` (`cmd_update_goal`). So a stalled goal
   re-labelled as a question keeps its clock, stays on the keyed `human_blocked` figure, and
   the relabel moves debt between two KEYED counters, exactly as it did before questions
   were goals (`test_relabelling_a_stalled_goal_as_a_question_stays_on_the_keyed_figure`).
   Erasing the clock first is a further write, and a goal with no clock is the `no_clock`
   blind spot this module already prints, so the question carve-out is no softer than that.
   If a filer ever starts stamping a clock, `owner_questions_open` falls to 0 and the keyed
   figure jumps: loud, and the safe direction. A question that is not
   `human_blocked:`-deferred ages like any goal, and a non-question `human_blocked:` goal
   still counts on the key.
3. WHY THE QUESTION FIGURE HAS NO BASELINE KEY. A one-way ratchet needs a count that
   improves as items are fixed. The open-question depth is filled by agents and drained
   by the owner every few days (13 open on 2026-10-24, 10 on 2026-11-09), so a floor at
   its all-time low reads REGRESSED on every refill: the dead-detector shape (rb-10903,
   guard-6519). Keying it would rebuild this defect under a new name.
   The keyed work count (`human_blocked_work_goals`) is fed by inflow too, and stays keyed
   for a different reason: a relabel has to land on a counter. Read its REGRESSED against the
   `since last reading` line: REGRESSED with `stalled_goals` unchanged is queue growth, and
   REGRESSED in the run `stalled_goals` fell is a relabel suspect (a lead, not a verdict).
   Take its REGRESSED rate after about three days before deciding whether it too becomes
   report-only (g-115-12469).
4. THE FILING'S PREMISE, CORRECTED. "The 72 h eviction already bounds them" read two
   different 72 h figures as one. `_pending_question_goal.EVICTION_WINDOW_HOURS` is the
   shelf life of a CLOSED goal and bounds nothing still open: 8 of the 10 open questions
   were older than 72 h on 2026-11-09, the oldest 12.4 days. What reaches the owner is the
   72 h DIGEST cadence (`user-blocker-escalation-check`), which lists every open question.
   This ratchet's job here is accounting, not visibility.

SERIES BREAK. The old key `human_blocked_goals` carried a floor of 9, seeded before
questions were goals. The cross-box merge keeps the MIN, so that floor cannot be raised
(audit-baselines.md, Correcting a baseline), and both populations sit above it (10
questions and 16 others on 2026-11-09): the key was pinned REGRESSED. A pinned key also
cannot show a relabel, since a rise on a key already `regressed` changes no verdict. The
sanctioned exit is a NEW key named for the predicate generation, seeded on its first run,
with the old one left in the file as history and no longer written (precedent:
g-115-8691). Rollout is order-independent: nothing records below an existing floor, so
guard-6633 does not apply, and a box still on the old code keeps recording the old key
with the questions inside it. `stalled_goals` is untouched; its own floor is a separate
matter.

Read-only with respect to the goal queues: this module never writes a goal. Its
only write is the baseline file, through `locked_modify_yaml`.

Convention: `core/config/conventions/audit-baselines.md`. Population owner:
`reason-less-blocked-check._read_goals` — reused rather than re-derived, so a
second definition cannot drift from it silently (the same rule
`self-blocked-defer-sweep` follows for `audit-deferred-defers.load_deferred`).
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _pending_question_goal as pqg  # noqa: E402  (the one place that knows a question goal's shape)
from _dt import parse_naive_iso  # noqa: E402  (shared tzinfo-stripping naive-ISO parse, )
from _ratchet_delta import box_name, describe, since_last_reading  # noqa: E402

METRIC_KEY = "stalled_goals"
# Second key, same file, same lock — see the human_blocked section of the module
# docstring. Its existence is what stops a relabel from erasing debt. The NAME is a
# generation: the first one, `human_blocked_goals`, stays in the file as history (see
# OWNER QUESTIONS, "SERIES BREAK"). Open question goals have no key, on purpose.
HUMAN_METRIC_KEY = "human_blocked_work_goals"
# Third key: the `no_clock` goals an unmet stored wait holds (STORED WAITS in the docstring).
WAIT_METRIC_KEY = "no_clock_unmet_wait_goals"
# The stamp goal-precondition-set.py writes on a stored wait: when the goal's hold began.
WAIT_STAMP_FIELD = "held_since"
DEFAULT_THRESHOLD_DAYS = 14.0

# Terminal statuses never count: a closed goal is not stalled, it is done.
TERMINAL_STATUSES = {
    "completed", "skipped", "expired", "archived", "decomposed", "superseded",
}

# Clocks, in no particular order — every one is consulted and the OLDEST wins.
# Adding a field here can only ever make a stall look LONGER, never shorter,
# which is the safe direction for this metric.
# `defer_first_set_at` (): the sticky first-defer stamp — written once
# by cmd_update_goal when a goal first gets a defer_reason and cleared only when
# the defer clears. It closes the restate hole: `defer_reason_set_at` re-stamps
# on every defer write (the 120 h expiry reads it), so on a row whose ONLY clock
# was defer_reason_set_at, a re-affirmation or a reason rewrite reset the age to
# ~0 and dropped the row out of drift_total with the block unchanged (12 of 23
# counted rows on 2026-11-08). With this field consulted, the re-affirmation
# cannot shorten a measured stall. Rows deferred before the fix carry no stamp
# here — their defer_reason_set_at is still read, exactly as before.
STALL_CLOCK_FIELDS = ("blocked_since", "defer_reason_set_at", "deferred_at",
                      "defer_first_set_at")

_HUMAN_BLOCKED_PREFIX = "human_blocked:"

# The selector's block_reason values that describe the CALLER or intake state
# rather than a goal being stuck (guard-6445; goal-selector.py collect_blocked).
# An UNCLOCKED goal with one of these reasons was never blocked in the sense a
# clock measures, so it is named apart from `no_clock` (see the module
# docstring). Exact names: an unknown or absent reason stays `no_clock`.
RUNNER_RELATIVE_REASONS = ("routed_to_agent", "not_my_lane", "fresh_session_only")
NOT_ACTIVE_REASONS = ("candidate_tier",)
# An UNCLOCKED goal waiting on a future-dated gate has a known end, so it is not an
# unknown age (). The selector emits `hypothesis_gate` only while
# `now < resolves_no_earlier_than`, so the reason alone proves the date is ahead.
# `deferred` has several doors and only one is dated: see `_waits_for_future_date`.
SCHEDULED_REASONS = ("hypothesis_gate",)


# ─────────────────────────────── pure core ────────────────────────────────
# Everything below to `census()` is pure: no I/O, no clock reads, no globals.
# `now` is always injected so tests pin time exactly.

def _parse_ts(value):
    """Parse an ISO-ish timestamp, tolerating a trailing Z. None on anything else."""
    if not value:
        return None
    return parse_naive_iso(value)


def stall_age_days(goal, now):
    """(age_days, basis) for the OLDEST evidence that this goal stopped running.

    MAX, not most-recent — see the anti-laundering section in the module
    docstring. `basis` names which field produced the age so a reader can tell
    a re-stamped defer from a durable block without re-deriving it.

    Returns (None, "no_clock") when no field yields a usable timestamp: that is
    a finding in its own right, not a missing measurement to paper over.
    """
    best_age = None
    best_basis = "no_clock"
    for field in STALL_CLOCK_FIELDS:
        ts = _parse_ts(goal.get(field))
        if ts is None:
            continue
        age = (now - ts).total_seconds() / 86400.0
        if best_age is None or age > best_age:
            best_age, best_basis = age, field
    return best_age, best_basis


def is_human_blocked(goal):
    return str(goal.get("defer_reason") or "").lstrip().lower().startswith(
        _HUMAN_BLOCKED_PREFIX)


def _waits_for_future_date(goal, now):
    """Is this goal's own `deferred_until` still ahead? The selector's dated door for the
    `deferred` reason; a defer_reason, a handoff or a never-expiring prefix reach the same
    reason with no date, and those stay `no_clock`."""
    until = _parse_ts(goal.get("deferred_until"))
    return until is not None and until > now


def classify(goal, blocked_ids, now, threshold_days=DEFAULT_THRESHOLD_DAYS):
    """One goal -> one bucket. Order of the checks is the semantics.

    `blocked_ids` is the selector's own `blocked[]` id set — NOT the complement
    of the scored set. See the POPULATION section of the module docstring for
    the 66-goal error that distinction cost on the first draft.

    terminal      — closed; never stalled
    executable    — the selector does not consider it blocked
    human_blocked — non-executable by operator design, and not an unclocked question; not
                    in `stalled`, counted on its own key
    owner_question — a `human_blocked:` goal that IS an open pending question and carries
                    no stall clock; reported apart with NO baseline key (OWNER QUESTIONS in
                    the module docstring)
    runner_relative — no clock, and blocked only for THIS caller (routed to a peer,
                    lane pin, fresh-session gate); reported, not counted
    candidate     — no clock, and not an active goal yet; reported, not counted
    scheduled     — no clock, and waiting on a gate with a known FUTURE end (a
                    hypothesis not resolvable before its date, or a future
                    `deferred_until`); reported, not counted
    no_clock      — blocked for a reason true for everyone, stall duration UNKNOWN
                    (also any reason this module does not know); reported, not counted
    stalled       — blocked, measurably, for longer than the threshold
    young         — blocked, measurably, but not yet long enough to be debt

    `blocked_ids` is either a plain id set (reasons unknown: every unclocked goal
    is `no_clock`) or a mapping of id -> the selector's block_reason, which names
    the unclocked remainder. The clock is tested FIRST: a goal that carries one is
    aged whatever its reason, so routing a stalled goal to a peer cannot lift it
    out of `stalled`.
    """
    if str(goal.get("status") or "").lower() in TERMINAL_STATUSES:
        return "terminal"
    gid = goal.get("id") or goal.get("goal_id")
    if gid not in blocked_ids:
        return "executable"
    if is_human_blocked(goal):
        # An open question rides the same prefix. It is named apart and never dropped, but only
        # while it carries no stall clock: the filer stamps none, and every sanctioned defer or
        # block write does, so a stalled goal re-labelled as a question stays on the keyed figure
        # (OWNER QUESTIONS, point 2). A clock beats a reason here as it does for every other bucket.
        clocked = any(goal.get(f) for f in STALL_CLOCK_FIELDS)
        return ("owner_question" if pqg.is_question_goal(goal) and not clocked
                else "human_blocked")
    age, basis = stall_age_days(goal, now)
    if age is None or basis == "no_clock":
        reason = blocked_ids.get(gid) if isinstance(blocked_ids, Mapping) else None
        if reason in RUNNER_RELATIVE_REASONS:
            return "runner_relative"
        if reason in NOT_ACTIVE_REASONS:
            return "candidate"
        if reason in SCHEDULED_REASONS or (
                reason == "deferred" and _waits_for_future_date(goal, now)):
            return "scheduled"
        return "no_clock"
    return "stalled" if age > threshold_days else "young"


def census(goals, blocked_ids, now, threshold_days=DEFAULT_THRESHOLD_DAYS):
    """Bucket every goal and return the ratchet payload.

    `drift_total = stalled` — ONLY the measured, agent-clearable bucket.
    `no_clock` is unmeasurable (357 of 499 blocked goals; folding it in would
    swamp the signal 16:1) and rides in `breakdown` as a coverage figure.
    `runner_relative`, `candidate` and `scheduled` name the unclocked goals that are
    not a coverage gap at all (see the module docstring); they are counts only, with
    no `rows`, since nothing consumes them.
    `human_blocked_total` is returned SEPARATELY and ratchets under its own
    baseline key, so relabeling a stall as `human_blocked:` moves debt between
    two visible counters instead of deleting it.
    `owner_questions_total` counts the `human_blocked:` goals that ARE open pending
    questions and carry no stall clock. It is reported with rows and has NO baseline key
    (OWNER QUESTIONS in the module docstring); the two totals sum to every `human_blocked:`
    goal.

    The two keyed counts satisfy the audit-baselines admission rule: non-negative
    integer counts that monotonically improve as items are fixed. A stalled goal leaves
    its bucket when it is unblocked, closed, or re-scoped — never by rewording its
    defer_reason.
    """
    buckets = {k: [] for k in
               ("terminal", "executable", "human_blocked", "owner_question",
                "runner_relative", "candidate", "scheduled", "no_clock", "stalled",
                "young")}
    for g in goals:
        if not isinstance(g, dict):
            continue
        bucket = classify(g, blocked_ids, now, threshold_days)
        age, basis = stall_age_days(g, now)
        buckets[bucket].append({
            "goal_id": g.get("id") or g.get("goal_id"),
            "age_days": None if age is None else round(age, 1),
            "basis": basis,
            "status": g.get("status"),
            "source": g.get("_source"),
            "title": (g.get("title") or "")[:90],
        })
    # Oldest first — a reader triaging this list wants the worst case first.
    for rows in buckets.values():
        rows.sort(key=lambda r: (r["age_days"] is None, -(r["age_days"] or 0.0)))
    return {
        "drift_total": len(buckets["stalled"]),
        "human_blocked_total": len(buckets["human_blocked"]),
        "owner_questions_total": len(buckets["owner_question"]),
        "threshold_days": threshold_days,
        "breakdown": {k: len(v) for k, v in buckets.items()},
        "rows": {"stalled": buckets["stalled"], "no_clock": buckets["no_clock"],
                 "human_blocked": buckets["human_blocked"],
                 "owner_question": buckets["owner_question"]},
        "scanned": sum(len(v) for v in buckets.values()),
    }


def stored_waits(goal):
    """The stored waits the selector gates this goal on (goal-selector.py collect_blocked):
    the structured `verification.preconditions` and `fire_when`, minus `selector_skip`."""
    verification = goal.get("verification")
    waits = verification.get("preconditions") if isinstance(verification, dict) else None
    waits = (waits if isinstance(waits, list) else []) + [goal.get("fire_when")]
    return [w for w in waits
            if isinstance(w, dict) and "type" in w and not w.get("selector_skip")]


def wait_hold_age(goal, waits, now, carried=None):
    """(age_days, basis, why) of a hold that a stored wait explains.

    The oldest known start wins (the module's MAX rule): a `held_since` stamp on a wait,
    or `carried`, the stall start remembered from before a re-gate. With neither,
    `created_at` stands in, named as the upper bound it is. A recurring goal that ran
    after that start was not held then, so its last run is the floor.
    """
    known = []
    for wait in waits:
        start = _parse_ts(wait.get(WAIT_STAMP_FIELD))
        if start is not None:
            known.append((start, "wait_stamp", "held_since on stored wait %s" % wait.get("id")))
    start = _parse_ts(carried)
    if start is not None:
        known.append((start, "carried_from_stalled",
                      "the start of its stall before a re-gate removed the clock"))
    if known:
        start, basis, why = min(known, key=lambda k: k[0])
    else:
        start, basis, why = (_parse_ts(goal.get("created_at")), "created_at",
                             "no stamp on any stored wait, so creation is an upper bound on the hold")
    if goal.get("recurring"):
        ran = _parse_ts(goal.get("lastAchievedAt"))
        if ran is not None and (start is None or ran > start):
            start, basis, why = ran, "last_run", "a recurring goal was not held before its last run"
    if start is None:
        return None, "no_clock", "no stamp and no creation date"
    return max(0.0, (now - start).total_seconds() / 86400.0), basis, why


def _by_id(goals):
    return {g.get("id") or g.get("goal_id"): g for g in goals if isinstance(g, dict)}


def wait_census(goals, blocked_ids, result, evaluate, now, carried):
    """Evaluate the stored waits of every `no_clock` goal, and of every re-gated one.

    `evaluate(waits)` returns predicate.py result dicts. A goal is held when a wait did
    not pass; one whose waits all pass, or that stores none, is not counted. A goal whose
    evaluation raised is listed as unreadable and counted neither way. `carried` is the
    remembered {goal id: stall start}; a goal in it that is still blocked, no longer
    stalled and held by a wait is returned in `regated`.
    """
    by_id = _by_id(goals)
    no_clock = [r["goal_id"] for r in result["rows"]["no_clock"]]
    stalled = {r["goal_id"] for r in result["rows"]["stalled"]}
    moved = [gid for gid in carried
             if gid in blocked_ids and gid in by_id and gid not in stalled
             and str(by_id[gid].get("status") or "").lower() not in TERMINAL_STATUSES]
    rows, regated, unreadable = [], [], []
    passing = no_stored_wait = 0
    for gid in dict.fromkeys(no_clock + moved):
        goal = by_id[gid]
        waits = stored_waits(goal)
        if not waits:
            no_stored_wait += 1 if gid in no_clock else 0
            continue
        try:
            unmet = [r for r in evaluate(waits) if not r.get("passed")]
        except Exception:  # noqa: BLE001 — one broken probe must not blank the census
            unreadable.append(gid)
            continue
        if not unmet:
            passing += 1 if gid in no_clock else 0
            continue
        age, basis, why = wait_hold_age(goal, waits, now, carried.get(gid))
        row = {
            "goal_id": gid,
            "age_days": None if age is None else round(age, 1),
            "basis": basis,
            "basis_reason": why,
            "unmet_waits": [r.get("predicate_id") for r in unmet],
            # The selector withholds the goal either way, but when every unmet verdict is
            # one the probe could not reach, nothing was measured.
            "probe_could_not_run": all(not r.get("evaluable", True) or r.get("launch_failed")
                                       for r in unmet),
            "status": goal.get("status"),
            "source": goal.get("_source"),
            "title": (goal.get("title") or "")[:90],
        }
        if gid in no_clock:
            rows.append(row)
        if gid in moved:
            regated.append(row)
    for found in (rows, regated):
        found.sort(key=lambda r: (r["age_days"] is None, -(r["age_days"] or 0.0)))
    return {"rows": rows, "regated": regated, "passing": passing,
            "no_stored_wait": no_stored_wait, "unreadable": unreadable}


def next_stalled_since(goals, result, waits, carried):
    """{goal id: when its stall began} for every stalled goal and every re-gated one.

    A stalled goal keeps the OLDER of its clocks and what was remembered. A goal drops out
    once it is neither stalled nor re-gated (closed, unblocked, runnable again); one whose
    waits could not be read this run is kept as it was.
    """
    by_id = _by_id(goals)
    out = {}
    for row in result["rows"]["stalled"]:
        gid = row["goal_id"]
        goal = by_id.get(gid) or {}
        starts = [_parse_ts(goal.get(f)) for f in STALL_CLOCK_FIELDS]
        starts = [s for s in starts + [_parse_ts(carried.get(gid))] if s is not None]
        if starts:
            out[gid] = min(starts).isoformat(timespec="seconds")
    for gid in [r["goal_id"] for r in waits["regated"]] + waits["unreadable"]:
        if gid in carried:
            out[gid] = carried[gid]
    return out


# ──────────────────────────────── I/O half ─────────────────────────────────

def _read_baselines():
    """meta/audit-baselines.yaml as a dict, {} when it cannot be read. Writes go
    through locked_modify_yaml in main()."""
    try:
        import yaml  # noqa: WPS433
        from _paths import META_DIR  # noqa: WPS433
        stored = yaml.safe_load(
            (Path(META_DIR) / "audit-baselines.yaml").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no readable baseline file means nothing remembered
        return {}
    return stored if isinstance(stored, dict) else {}


def _stalled_since(baselines):
    found = (baselines.get(METRIC_KEY) or {}).get("stalled_since")
    return found if isinstance(found, dict) else {}


def _evaluate_waits(waits):
    """predicate.py's verdicts, evaluated the way the selector does (stop at the first
    unmet wait), so a command wait that declares `cache_ttl_minutes` is answered from
    the cache `_blocked_ids` just filled."""
    import predicate  # noqa: WPS433 — heavy; only a measuring run needs it
    return [r.to_dict() for r in predicate.evaluate_all(waits, mode="fail_fast",
                                                        include_skippable=False)]


def _load_population():
    """Reuse reason-less-blocked-check._read_goals — do NOT re-derive it.

    That function owns "all active goals in a source", routes through the
    daemon, and is guard-383 fatal on a per-source read error (a silent
    `return []` in an N>=2 aggregator writes a complete-looking lie). A second
    definition here would drift from it with nothing to say which was right —
    the rule self-blocked-defer-sweep follows for audit-deferred-defers.
    Hyphenated filename, hence importlib.
    """
    path = SCRIPT_DIR / "reason-less-blocked-check.py"
    spec = importlib.util.spec_from_file_location("_rlbc", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    goals = []
    for source in ("world", "agent"):
        goals.extend(mod._read_goals(source))
    return goals


def _blocked_ids():
    """Ids the SELECTOR calls blocked — the population owner.

    Deliberately NOT the complement of `goal-selector.sh select`: that set is
    one agent's vantage and legitimately omits claimed, cross-routed and
    not-yet-due recurring goals (the 66-goal error in the POPULATION section).
    `blocked` is the selector's own answer to "which goals cannot run", so
    reading it keeps this module's predicate identical to the one that creates
    its population instead of a second definition free to drift (guard-1802).

    Returns {goal id: block_reason}, the reason being None when a row carries
    none, so classify() can name the unclocked remainder. Membership tests
    behave as they did on the id set this used to return.

    An empty result is NOT a valid reading — see the refuse-to-seed guard in
    main(). A live fleet always has some blocked goals; zero means the probe
    failed, and seeding a 0 baseline off a failed probe would mark every future
    real reading `regressed` forever.
    """
    from _runtime_bash import bash_cmd  # noqa: WPS433 — local, mirrors siblings
    proc = subprocess.run(
        bash_cmd("core/scripts/goal-selector.sh", "blocked"),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=600,
    )
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {}
    rows = data if isinstance(data, list) else (
        data.get("blocked_goals") or data.get("goals") or [])
    return {r.get("goal_id") or r.get("id"): r.get("block_reason")
            for r in rows if isinstance(r, dict)}


def _hours_since_last_reading(now):
    """Hours since the last RECORDED reading of METRIC_KEY, or None when there is no usable
    one (no baseline file, no key, an unparseable stamp). `last_recorded` is the cadence
    authority at fleet scope (guard-2585): every apply run stamps it whichever box ran, so a
    gate keyed on it counts a peer's reading. A local mirror older than the store reads OLDER
    than the truth, which can only make a tick measure early, never skip a due reading."""
    try:
        import yaml  # noqa: WPS433
        from _paths import META_DIR  # noqa: WPS433
        stored = yaml.safe_load(
            (Path(META_DIR) / "audit-baselines.yaml").read_text(encoding="utf-8"))
        stamp = parse_naive_iso((stored.get(METRIC_KEY) or {}).get("last_recorded"))
        return None if stamp is None else (now - stamp).total_seconds() / 3600.0
    except Exception:  # noqa: BLE001 — no readable reading means measure, never skip
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="Compute and report without touching the baseline file")
    ap.add_argument("--json", action="store_true", help="Emit the full census as JSON")
    ap.add_argument("--threshold-days", type=float, default=DEFAULT_THRESHOLD_DAYS)
    ap.add_argument("--if-older-than-hours", type=float, default=None, metavar="H",
                    help="Measure only when the last recorded %s reading is H hours old or "
                         "older, or unreadable or dated in the future; otherwise print one "
                         "FRESH line and exit 0 before any census. The cadence gate of "
                         "stalled-goal-ratchet-tick.sh" % METRIC_KEY)
    args = ap.parse_args(argv)

    hard_gate = str(__import__("os").environ.get(
        "VERIFY_LEARNING_DRIFT_HARD_GATE", "")).strip() == "1"

    if args.if_older_than_hours is not None:
        age = _hours_since_last_reading(dt.datetime.now())
        if age is not None and 0 <= age < args.if_older_than_hours:
            print("FRESH: the last %s reading is %.1fh old (< %gh); nothing measured"
                  % (METRIC_KEY, age, args.if_older_than_hours),
                  file=sys.stderr if args.json else sys.stdout)
            return 0

    goals = _load_population()
    blocked = _blocked_ids()

    # REFUSE TO SEED FROM AN UNREADABLE WORLD (the sibling ratchets' guard).
    # Both emptinesses mean "the instrument is broken", never "the drift
    # changed" — and they fail in OPPOSITE directions, which is why each needs
    # its own refusal rather than one shared check. An empty population would
    # report drift 0 (a floor nothing can beat); an empty blocked[] would too,
    # by making every goal read `executable`. Seeding either would poison the
    # baseline permanently, since the baseline only ever shrinks.
    if not goals:
        print("REFUSED: goal population empty — the store is unreachable or "
              "empty; refusing to compute a baseline against it", file=sys.stderr)
        return 1 if hard_gate else 0
    if not blocked:
        print("REFUSED: goal-selector reported ZERO blocked goals — on a live "
              "fleet that is a probe failure, not a clean queue. Refusing to "
              "seed a 0 baseline from it.", file=sys.stderr)
        return 1 if hard_gate else 0

    now = dt.datetime.now()
    result = census(goals, blocked, now, args.threshold_days)
    stored = _read_baselines()
    carried = _stalled_since(stored)
    waits = wait_census(goals, blocked, result, _evaluate_waits, now, carried)
    result["no_clock_unmet_wait_total"] = len(waits["rows"])
    result["rows"]["no_clock_unmet_wait"] = waits["rows"]
    result["rows"]["regated_from_stalled"] = waits["regated"]
    result["no_clock_waits"] = {
        "unmet": len(waits["rows"]), "passing": waits["passing"],
        "no_stored_wait": waits["no_stored_wait"], "unreadable": waits["unreadable"]}

    if args.json:
        print(json.dumps(result, indent=2))

    verdicts = {METRIC_KEY: "dry-run", HUMAN_METRIC_KEY: "dry-run", WAIT_METRIC_KEY: "dry-run"}
    stamp = now.isoformat(timespec="seconds")
    counts = {METRIC_KEY: result["drift_total"],
              HUMAN_METRIC_KEY: result["human_blocked_total"]}
    if waits["unreadable"]:
        # A partial count would set a floor the full count can never reach.
        verdicts[WAIT_METRIC_KEY] = "not recorded"
    else:
        counts[WAIT_METRIC_KEY] = len(waits["rows"])
    breakdowns = {WAIT_METRIC_KEY: {k: v for k, v in result["no_clock_waits"].items()
                                    if k != "unreadable"}}
    host = box_name()
    since = {}
    if args.dry_run:
        # A dry run records nothing, but its reading can still be set against this
        # box's last recorded one, so --dry-run answers "did it move" as well.
        for key, current in counts.items():
            since[key] = since_last_reading(
                (stored.get(key) or {}).get("history"), current, host, stamp)
    if not args.dry_run:
        from _fileops import locked_modify_yaml  # noqa: WPS433
        from _paths import META_DIR  # noqa: WPS433
        baselines_path = Path(META_DIR) / "audit-baselines.yaml"
        box = {}

        def _ratchet_one(baselines, key, current):
            """One metric's read-compare-write. Shared so the two keys cannot
            drift apart in their verdict semantics."""
            entry = baselines.get(key) or {}
            prior = entry.get("baseline")
            if prior is None:
                v = "seeded"
                entry["baseline"] = current
            elif current < prior:
                v = "ratcheted"
                entry["baseline"] = current      # one-way: shrink only
            elif current == prior:
                v = "stable"
            else:
                v = "regressed"                  # baseline deliberately NOT raised
            entry["last_recorded"] = stamp
            entry["last_verdict"] = v
            history = list(entry.get("history") or [])
            # This box's previous reading, read BEFORE the new row is appended.
            since[key] = since_last_reading(history, current, host, stamp)
            history.append({"recorded_at": stamp, "drift_total": current,
                            "verdict": v, "hostname": host,
                            "breakdown": breakdowns.get(key, result["breakdown"])})
            entry["history"] = history[-50:]     # bounded, per the convention
            baselines[key] = entry
            box[key] = v

        def _modify(baselines):
            # Read the prior baselines INSIDE the lock: sibling ratchets share
            # this file, so a read outside would race and one writer's update
            # would revert the other's. Both keys are written in ONE pass so a
            # relabel can never land as half a move (stalled down, human_blocked
            # not yet up) — which is exactly the window the laundering vector
            # would need.
            if not isinstance(baselines, dict):
                baselines = {}
            remembered = {**carried, **_stalled_since(baselines)}
            for key, current in counts.items():
                _ratchet_one(baselines, key, current)
            baselines[METRIC_KEY]["stalled_since"] = next_stalled_since(
                goals, result, waits, remembered)
            return baselines

        locked_modify_yaml(baselines_path, _modify)
        verdicts.update(box)

    # The denominator is printed on purpose: `stalled=22` alone is unreadable
    # without knowing how many goals were even eligible, and `no_clock` is the
    # instrument's blind spot — a reader who cannot see it cannot tell a real
    # improvement from a coverage collapse. The denominator leaves out the
    # unclocked runner_relative, candidate and scheduled goals (guard-6445,
    # ): they are blocked for the caller, not active yet, or waiting on a
    # known date, and counting them made "of N blocked" read as stuck work. They
    # are named in the bracket instead. An open question IS a blocked goal, so it stays
    # in the denominator and the headline keeps its meaning across the split.
    b = result["breakdown"]
    blocked_pop = (b["stalled"] + b["young"] + b["no_clock"] + b["human_blocked"]
                   + b["owner_question"])
    # Under --json the summary goes to STDERR: stdout must stay parseable JSON
    # or the flag is a trap for every caller that pipes it.
    print("%s: %s=%d (blocked >%.0fd, of %d blocked) | %s: %s=%d "
          "owner_questions_open=%d "
          "[not counted: no_clock=%d, young=%d, runner_relative=%d, "
          "candidate=%d, scheduled=%d] scanned=%d"
          % (str(verdicts[METRIC_KEY]).upper(), METRIC_KEY,
             result["drift_total"], result["threshold_days"], blocked_pop,
             str(verdicts[HUMAN_METRIC_KEY]).upper(), HUMAN_METRIC_KEY,
             result["human_blocked_total"], result["owner_questions_total"],
             b["no_clock"], b["young"], b["runner_relative"], b["candidate"],
             b["scheduled"], result["scanned"]),
          file=sys.stderr if args.json else sys.stdout)
    rows = waits["rows"]
    bases = Counter(r["basis"] for r in rows)
    line = ("%s: %s=%d (held >%.0fd: %d; aged from a wait stamp %d, a carried stall %d, "
            "a last run %d, creation %d; probe could not run %d) "
            "[no_clock not counted: waits all pass=%d, no stored wait=%d]"
            % (str(verdicts[WAIT_METRIC_KEY]).upper(), WAIT_METRIC_KEY, len(rows),
               args.threshold_days,
               sum(1 for r in rows if (r["age_days"] or 0.0) > args.threshold_days),
               bases["wait_stamp"], bases["carried_from_stalled"], bases["last_run"],
               bases["created_at"], sum(1 for r in rows if r["probe_could_not_run"]),
               waits["passing"], waits["no_stored_wait"]))
    if waits["unreadable"]:
        line += " unreadable=%d (%s)" % (len(waits["unreadable"]),
                                        ", ".join(waits["unreadable"][:5]))
    if waits["regated"]:
        line += " | re-gated out of %s onto an unmet wait: %s" % (METRIC_KEY, ", ".join(
            "%s (held %.1fd)" % (r["goal_id"], r["age_days"] or 0.0)
            for r in waits["regated"][:5]))
        if len(waits["regated"]) > 5:
            line += " and %d more" % (len(waits["regated"]) - 5)
    print(line, file=sys.stderr if args.json else sys.stdout)
    if since:
        # One line, every metric: a reader asks "did it move" of each count in turn.
        print("since last reading: " + "; ".join(
                  "%s %s" % (key, describe(line)) for key, line in since.items()),
              file=sys.stderr if args.json else sys.stdout)
    # The wait count is filled by every not-due release, so its rise is queue growth: it
    # ratchets and is printed, but never fails the opt-in hard gate.
    if hard_gate and "regressed" in (verdicts[METRIC_KEY], verdicts[HUMAN_METRIC_KEY]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
