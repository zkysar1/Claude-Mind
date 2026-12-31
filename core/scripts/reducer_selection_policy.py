#!/usr/bin/env python3
"""reducer_selection_policy — should the reducer stop competing for ordinary goals?

OWNER DIRECTIVE 2026-09-03 (g-306-419), after a measured read of the five-worker
run: the reducer runs the SAME goal-selector as every worker and competes with
five of them for ordinary goals it could leave to them, while the work only IT
can do starves. Measured that day: g-001-01 (Reflect and journal, 29.25h cadence,
reducer-only by nature) last ran 2026-08-26; g-306-284 (carrier dispositions)
holds its streak only because it is `intended_agent: alpha`; fleet guardrail
creation fell ~100/day (08-26) to 72/day (09-02) while completions held. rb-8344
already records that MEDIUM recurring sensors starve under a HIGH stream.

PURE BY CONSTRUCTION, and that is the point (guard-2783). This module reads no
files, no env, and no clock — every input is passed in. The defect this whole
class of change produces lives at the CALL SITE, in the population the decision
is applied to, not in the decision function, so the function is kept trivially
testable against BOTH roles and the wiring is what carries the risk.

THE ROLE GUARD RUNS BEFORE THE DECISION, NEVER AFTER. `role_of()` is evaluated
first and a WORKER returns immediately: a worker must select byte-identically to
today. `worker_execute.LIFECYCLE_DISPOSITIONS["select"]` says "A worker selects
exactly like the reducer -- same scorer, same candidate set. There is no
worker-specific selection logic and there must not be one", and nothing here adds
any: the worker branch is a no-op, and the asymmetry is entirely on the reducer
side. That is the direction the directive asks for.

THE PREDICATE IS THE SYSTEM'S OWN, NOT A NEW ONE (guard-2783: "two predicates for
one role is a second bug"). Two established signals, both required:
  * BODY_ROLE == "worker" -- exported by bash-agent-inject.py ONLY when a
    body-WM-file exists, i.e. only for a non-reducer Body. The reducer gets it
    UNSET. Same signal agent-watchdog.is_worker_body() reads.
  * sid == running_sid -- "the reducer is the Body holding running-session-id",
    the definition body-merge.py, health-ledger-append.py and bash-agent-inject.py
    all already use.
BOTH are required because BODY_ROLE-unset alone is not reducer-hood: an OBSERVER
session (reader/assistant) and an ad-hoc CLI run also have it unset, and neither
should get the reducer branch. Requiring the positive identity too makes the
answer UNKNOWN rather than "reducer" for them, and UNKNOWN does nothing.

WHY A FLOOR AND NOT A WEIGHT. The goal says "threshold and weight"; the
implementation is a threshold plus a one-slot floor, and the substitution is
deliberate. `apply_strategic_focus_floor` already measured this exact question on
this exact queue: a +1.5 scalar could not close a 4.41 deficit against an
exploration_noise width of 1.22, and guard-1895 rule (2) names an intervention
sized below the contested band as one that "changes almost nothing WHILE LOOKING
LIKE A FIX", prescribing removal from the competition instead. A weight would
have been the shape the directive's evidence already refutes.
"""
from __future__ import annotations

import collections
import datetime
import re
from typing import Optional

from _dt import parse_naive_iso  # shared tzinfo-stripping naive-ISO parse ()
from pull_signal_producer import live_age_hours  # the ONE liveness rule for a pull_signal ()
import _reopen_stamp  # the ONE reader of a goal's reopen stamp, shared with coordination_merge ()
from gates.net_backoff import named_moments  # the moments a hold in words names ()
from gates.stored_waits import UNMET_AT_STORE  # the writer's mark on a wait that was shut when stored

#: Roles this module distinguishes. UNKNOWN is a first-class answer, not an
#: error: an observer session is genuinely neither, and saying so is what keeps
#: it out of the reducer branch.
ROLE_WORKER = "worker"
ROLE_REDUCER = "reducer"
ROLE_UNKNOWN = "unknown"

#: Branch names, recorded verbatim in the execution diary so the policy is
#: auditable from the record alone (outcome 1).
BRANCH_NOT_REDUCER = "not-reducer"
BRANCH_DISABLED = "disabled"
BRANCH_BELOW_THRESHOLD = "below-threshold"
BRANCH_PREFER_REDUCER_ONLY = "prefer-reducer-only"

DEFAULTS = {
    "enabled": True,
    "worker_threshold": 3,
    "claim_fresh_hours": 6.0,
}

Decision = collections.namedtuple(
    "Decision", "role live_workers branch prefer_reducer_only reason")


def role_of(body_role: Optional[str], sid: Optional[str],
            running_sid: Optional[str]) -> str:
    """WORKER / REDUCER / UNKNOWN from the two established signals.

    Order matters: the worker test comes FIRST and is decisive. A Body carrying
    BODY_ROLE=worker is never the reducer whatever else is true, and resolving
    that first means no later branch can reach a worker.
    """
    if (body_role or "").strip().lower() == ROLE_WORKER:
        return ROLE_WORKER
    s, r = (sid or "").strip(), (running_sid or "").strip()
    if s and r and s == r:
        return ROLE_REDUCER
    return ROLE_UNKNOWN


def _parse_ts(value) -> Optional[datetime.datetime]:
    """Naive ISO-8601, the fleet's one timestamp format. Unparseable -> None."""
    if not isinstance(value, str) or not value.strip():
        return None
    return parse_naive_iso(value)


def live_worker_count(team_state: dict, now: datetime.datetime,
                      fresh_hours: float, exclude_sid: Optional[str] = None,
                      agent: Optional[str] = None) -> dict:
    """Count in_flight_bodies rows across ALL agents with a FRESH claim.

    ALL agents, not just this one: every Body in the fleet selects from the same
    `world/aspirations.jsonl`, so every live Body is competition for an ordinary
    goal regardless of which agent it belongs to. `agent` narrows the count to
    that agent's own Bodies, the only workers that can take a row only it may
    claim (g-115-16562).

    FRESHNESS IS LOAD-BEARING AND THE GOAL SAYS SO -- "minus stale rows for
    terminal goals". Measured 2026-09-03 on the live board: bravo carried an
    in_flight_bodies row claimed 2026-08-07, 27 DAYS stale, for a goal long since
    terminal. Counting rows without an age test would report phantom workers and
    stand the reducer down against a fleet that is not there. g-306-412 owns
    CLEARING those rows; this function must be correct while they are still
    present, so it filters rather than assuming a clean store.

    A row with an unparseable or missing `claimed_at` is NOT counted. That is the
    fail-safe direction: an uncountable row makes the count SMALLER, which makes
    the reducer LESS likely to step back, which preserves today's behaviour. The
    opposite default would stand the reducer down on unreadable data.

    Returns a detail dict rather than a bare int so the diary record can explain
    itself (guard-3743: a decision record reproduces its verdict from its inputs).
    """
    counted, stale, undated, excluded = 0, 0, 0, 0
    try:
        agents = (team_state or {}).get("agent_status") or {}
        if not isinstance(agents, dict):
            agents = {}
    except Exception:  # pragma: no cover - fail-open guard
        agents = {}
    cutoff = None
    if isinstance(fresh_hours, (int, float)) and fresh_hours > 0:
        cutoff = now - datetime.timedelta(hours=float(fresh_hours))
    for name, row in sorted(agents.items()):
        if agent is not None and name != agent:
            continue
        bodies = (row or {}).get("in_flight_bodies")
        if not isinstance(bodies, dict):
            continue
        for sid, entry in sorted(bodies.items()):
            if exclude_sid and sid == exclude_sid:
                excluded += 1
                continue
            ts = _parse_ts((entry or {}).get("claimed_at")
                           if isinstance(entry, dict) else None)
            if ts is None:
                undated += 1
                continue
            if cutoff is not None and ts < cutoff:
                stale += 1
                continue
            counted += 1
    return {"live": counted, "stale": stale, "undated": undated,
            "excluded_self": excluded, "fresh_hours": fresh_hours}


def decide(*, role: str, live_workers: int, config: Optional[dict] = None) -> Decision:
    """The whole policy, in one pure function.

    Every branch returns prefer_reducer_only=False except the last, so a caller
    that ignores the branch name still cannot change behaviour by accident.
    """
    cfg = dict(DEFAULTS)
    if isinstance(config, dict):
        cfg.update({k: v for k, v in config.items() if k in DEFAULTS})
    try:
        threshold = int(cfg["worker_threshold"])
    except (TypeError, ValueError):
        threshold = DEFAULTS["worker_threshold"]

    if role != ROLE_REDUCER:
        return Decision(role, live_workers, BRANCH_NOT_REDUCER, False,
                        f"role={role}: the policy applies to the reducer only; "
                        f"selection is byte-identical to pre-policy behaviour")
    if not cfg.get("enabled"):
        return Decision(role, live_workers, BRANCH_DISABLED, False,
                        "reducer_selection_policy.enabled is false")
    if live_workers < threshold:
        return Decision(role, live_workers, BRANCH_BELOW_THRESHOLD, False,
                        f"{live_workers} live worker Bodies < threshold {threshold}: "
                        f"the reducer keeps competing for ordinary goals")
    return Decision(role, live_workers, BRANCH_PREFER_REDUCER_ONLY, True,
                    f"{live_workers} live worker Bodies >= threshold {threshold}: "
                    f"prefer reducer-only work and leave ordinary goals claimable")


def is_reducer_only_row(row: dict, skill_is_reducer_only: bool = False) -> bool:
    """Is this scored candidate work ONLY the reducer can do?

    ONE routing implementation, not two (the goal's own words, and why it was
    filed blocked_by g-115-7372). Two sources, checked in this order:

      1. `executable_by_role == "reducer"` -- the goal-level declaration
         g-115-7372 added. Checked FIRST because it is a deliberate assertion by
         the goal's author, where the skill bridge is an inference.
      2. `skill_is_reducer_only` -- the shared skill bridge's verdict for this
         row's skill, resolved by the CALLER via
         `worker_execute.skill_eligibility(skill).eligible is False`. Passed in
         as a plain bool so this module stays pure and there is no second copy
         of the bridge here; the caller owns the import and the caching.

    `executable_by_role` IS ON main AS OF 2026-09-03, superseding this
    paragraph's earlier claim that it was not. Verified in-turn (echo):
    `git merge-base --is-ancestor e62c24033 origin/main` rc=0, `origin/main` is in
    `git branch -a --contains e62c24033`, `origin/main:core/scripts/_goal_fields.py`
    line 116 registers the field, a tree grep finds it in 6 files, and 60 goals
    carry `executable_by_role=reducer`. Clause 1 is LIVE.

    THE INERTNESS OUTLASTED BOTH PRECONDITIONS THIS PARAGRAPH NAMED, AND THAT IS
    THE PART WORTH KEEPING. Commit-on-main and goals-stamped were both satisfied
    while the floor stayed inert on every box, because a THIRD precondition nobody
    wrote down was false: this predicate reads the field off the SCORED ROW, and
    `goal-selector.py score_goal` never copied it out of the goal into its
    emission. `grep -n executable_by_role goal-selector.py` returned exactly two
    hits, BOTH comments -- documented, not populated. Fixed in 7d9e30945
    (g-306-427) and pinned by
    tests/test_reducer_selection_policy.py::test_score_goal_emits_executable_by_role,
    which drives the real emitter instead of hand-building a row. Encoded as
    guard-5921; guard-3871 is its wiring-side sibling.

    guard-4638 still stands as the lesson that a CLOSED goal does not mean its
    code is on main, and this note stays here rather than in a commit message
    because the next reader will otherwise conclude clause 1 is dead code and
    delete it.
    """
    if not isinstance(row, dict):
        return False
    if str(row.get("executable_by_role") or "").strip().lower() == ROLE_REDUCER:
        return True
    return bool(skill_is_reducer_only)


def is_agent_only_row(row: dict, agent_name: str) -> bool:
    """Is this a row only `agent_name`'s own Bodies can claim, and not just let go?

    True for a row routed to that agent by name and for a row in that agent's own
    queue, which peers' workers do not normally see. The caller still applies the
    claim path's routing test. When the agent runs no live Body of its own the reducer
    is the only taker, so the floor lets such a row compete for its slot
    (g-115-16562: five HIGH rows routed only to such a reducer had waited 24-35 h
    while the floor promoted reducer-only rows over them).

    A row with a recent not-due, locus or other release is excluded: promoting it
    would hand the reducer straight back a row that was just let go.
    """
    if not isinstance(row, dict) or not agent_name:
        return False
    if _recently_let_go(row):
        return False
    return (str(row.get("intended_agent") or "").strip() == agent_name
            or row.get("source") == "agent")


def _recently_let_go(row: dict) -> bool:
    """Does the row carry a recent not-due, locus or other release?

    The floor's nominee tests leave such a row out: promoting it would hand the
    reducer straight back a row a Body just let go for a reason that is not role.
    """
    return bool(row.get("not_due_release_at") or row.get("locus_release_boxes")
                or row.get("other_release_boxes"))


#: How long a role release keeps a goal out of the selector's hoists, in hours.
#: Read off two goals' release_negatives and recorded in 's notes (both
#: goals are archived since):  took four role releases in 1.6 h and
#:  four in 4.5 h before the reducer closed each one. A day covers both
#: with margin and bounds what a WRONG release can cost: one day of not being
#: promoted to a worker, never a lasting mark on the goal.
ROLE_RELEASE_WINDOW_HOURS = 24.0


#: Role values that count as a WORKER's role release for the hold. A legacy entry
#: (no `role` key) reads None and counts; an explicit non-worker value (e.g.
#: "reducer") does NOT, so a reducer's decline creates no worker hold ().
#: Absence is "unknown" and stays worker-equivalent: the wrapper sends the header
#: only for a worker today, so a headerless release must not silently drop its hold.
ROLE_RELEASE_WORKER_EQUIVALENT = frozenset({"worker", "unknown", ""})

#: The acts a worker Body leaves to the reducer, by the token a role release names one with
#: (`aspirations-release.sh --reason-kind role --role-act <token>`, ). The daemon
#: records a worker's role release that names none, on a goal whose own record does not reserve
#: it, as `other` (aspirations_write._unnamed_role_release_kind). Of the 146 role releases of
#: 2026-12-08..22, 53 rested on none of these acts, and each hid its goal from every worker.
#: The claim-time role line prints the same tokens, and _ROLE_ACTS in aspirations-release.sh
#: mirrors them (both pinned by tests/test_release_reason_kind.py). Counts:
#: core/config/rationale/worker-role-gate.md.
ROLE_RELEASE_ACTS = {
    "store-write": "encoding to the tree, reasoning bank or guardrails, or another store write "
                   "worker_execute.py deliverable-write refuses",
    "hypothesis": "resolving a hypothesis",
    "capture-drain": "draining a capture lane",
    "worker-refs": "consuming worker refs",
    "push-main": "pushing the Mind repository's own main",
    "agent-memory": "writing the agent-wide working-memory.yaml",
}


def _releaser_is_worker(entry) -> bool:
    """True when a `kind: role` entry was written by a worker (or by an older writer
    that recorded no role). Only an explicit non-worker role excludes it (g-378-17388).
    """
    role = entry.get("role") if isinstance(entry, dict) else None
    return str(role if role is not None else "").strip().lower() in ROLE_RELEASE_WORKER_EQUIVALENT


def latest_role_release_at(release_negatives, now: datetime.datetime,
                           window_hours: float = ROLE_RELEASE_WINDOW_HOURS, *,
                           recurring: bool = False, completed_by_role=None,
                           last_modified=None
                           ) -> Optional[str]:
    """The `at` of the newest `kind: role` release inside the window, else None.

    A Body that claims a goal and finds it is not worker work releases it with
    `--reason-kind role --role-act <act>` (worker-loop Phase 2.9), which appends
    `{box, agent, kind, reason, at}` to the goal's `release_negatives`. The
    hoists key on `executable_by_role`, and a goal whose author never stamped it
    is invisible to them: g-376-239 took four role releases in under two hours
    and each next select walk promoted it again. This reads the release record
    itself, so a goal declined on role grounds stops being promoted without
    anyone having to stamp it.

    DERIVED, NOT STAMPED, ON PURPOSE. A stamp is permanent and one Body's
    judgement can be wrong: g-115-13107's own first two role releases were
    misreads of closed instance g-376-239's work, and a stamp written on the
    first would have hidden a worker-eligible framework fix from every worker.
    A dated read ages out.

    Only an entry whose `kind` is exactly `role` counts: an untyped, `progress`
    or `not-due` release says nothing about who may run the goal. An entry whose
    `at` does not parse is skipped, never counted -- a release we cannot date
    cannot be shown to be recent, and the consumer of this answer is the gate
    that EXCLUDES. Returned as the entry's own string so the row says WHEN.
    `now` is passed in: this module reads no clock.

    A RECURRING goal that a worker has closed has no role release (g-115-15118).
    Every occurrence is the same work, so a worker close shows workers can run it.
    g-115-105 held two role releases ("reducer-only: ... fully closed") while
    worker Bodies closed occurrence after occurrence; each release hid it from
    every worker for a day. `completed_by_role` is sticky: iteration-close.sh
    stamps it only on a worker close and a reducer close writes nothing, so it
    reads "a worker closed some occurrence". That is the evidence wanted here.
    """
    if recurring and str(completed_by_role or "").strip().lower() == "worker":
        return None
    if not isinstance(release_negatives, list):
        return None
    # Collect every parseable `kind: role` entry, newest first, splitting worker
    # releases (count toward the hold) from an explicit non-worker releaser's
    # (: a reducer's decline says nothing about workers, so it never
    # holds one). The window read and the durable count read the SAME filtered list.
    role_entries = []
    for entry in release_negatives:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("kind") or "").strip().lower() != "role":
            continue
        ts = _parse_ts(entry.get("at"))
        if ts is None:
            continue
        role_entries.append((ts, entry))
    role_entries.sort(key=lambda pair: pair[0], reverse=True)

    worker_ts = [ts for ts, entry in role_entries if _releaser_is_worker(entry)]
    if not worker_ts:
        return None
    newest_worker_ts = worker_ts[0]
    newest_worker_at = next(entry.get("at") for ts, entry in role_entries
                            if _releaser_is_worker(entry))

    # : a goal a worker has declined on role grounds TWICE stays out of
    # the worker walk until its record changes -- the 24 h window alone re-offered a
    # reducer-only goal forever (: gaps of 24.3/24.1/25.6/27.6 h between
    # consecutive role releases). "Record changed" is the goal's own `last_modified`
    # strictly NEWER than the newest worker role release: the release write bumps
    # last_modified to the same instant as its own `at`, so it does NOT lift the hold,
    # while any later substantive edit does. FAIL OPEN: an absent or unparseable
    # last_modified never holds durably -- it degrades to the window read below, so a
    # broken changed-signal strands nothing (every failure lands on "goal visible").
    if len(worker_ts) >= 2:
        changed_ts = _parse_ts(last_modified)
        record_changed = changed_ts is not None and changed_ts > newest_worker_ts
        if not record_changed:
            return newest_worker_at

    cutoff = now - datetime.timedelta(hours=float(window_hours))
    newest_ts, newest_at = None, None
    for ts, entry in role_entries:
        if ts < cutoff:
            continue
        if newest_ts is None or ts > newest_ts:
            newest_ts, newest_at = ts, entry.get("at")
    return newest_at


def is_role_released_row(row: dict) -> bool:
    """Did a Body recently decline this scored candidate on role grounds?

    Reads the `role_release_at` key goal-selector's `score_goal` sets from
    `latest_role_release_at`. The key is sparse by construction -- it exists
    only on a goal with an in-window role release -- so every other row keeps
    the exact shape it had before g-115-13107.
    """
    return isinstance(row, dict) and bool(row.get("role_release_at"))


def is_role_released_nominee(row: dict) -> bool:
    """May the reducer-only floor promote this row as reducer work? ()

    True for a row a worker Body declined on role grounds inside the window and
    did not also let go as not-due, locus or other. Every worker walk drops such a
    row (worker_execute `_walk_drop` returns "role"), and while the floor
    nominated only declared reducer-only rows it had no taker on either side:
    g-378-18064 took one worker role release on 2026-12-13 ("the deliverable is
    governed store writes") and sat pending and unclaimed into 2026-12-15 while
    worker Bodies parked for want of work. `split_reducer_bound` already keeps
    these rows for a reducer as its work; this makes the floor agree.
    """
    return is_role_released_row(row) and not _recently_let_go(row)


#: The same day as a role release: it bounds what a WRONG locus release costs (one
#: day of the goal not being offered to that one box) and lets a box that gains
#: the tool see the goal again.
LOCUS_RELEASE_WINDOW_HOURS = ROLE_RELEASE_WINDOW_HOURS


def locus_release_boxes(release_negatives, now: datetime.datetime,
                        window_hours: float = LOCUS_RELEASE_WINDOW_HOURS
                        ) -> "list[str]":
    """The boxes that released this goal with `kind: locus` inside the window.

    g-115-11081: a Body that claims a goal its box cannot serve (a host or tool
    the goal needs is missing) releases it with `--reason-kind locus`, which
    appends `{box, agent, kind, reason, at}` to `release_negatives`, `box` being
    the releasing box's socket.gethostname(). Nothing read that record, so the
    next select walk on the SAME box offered the goal straight back: on
    2026-11-09 two Bodies each re-claimed g-374-1729 18 and 6 minutes after
    releasing it for locus.

    PER BOX, NOT PER CLASS. One box's release says nothing about another box,
    which may hold the tool; a class of boxes is `requires_capability`'s job.
    Derived and dated like latest_role_release_at, so it ages out. Only `kind`
    exactly `locus` counts. An entry with no usable `box` (missing, blank or
    'unknown', the writer's fallback) or an `at` that does not parse is skipped,
    never counted. Sorted and de-duplicated; [] when there is none. `now` is
    passed in: this module reads no clock.
    """
    return _release_boxes(release_negatives, now, window_hours, "locus")


def locus_release_boxes_durable(release_negatives, now: datetime.datetime,
                                last_modified=None) -> "list[str]":
    """The boxes whose LATEST locus release is the goal's newest release entry, for a
    one-box-per-pass goal whose record has not changed since.

    g-115-16293. locus_release_boxes holds a box out for LOCUS_RELEASE_WINDOW_HOURS
    only, so a box whose unit is DONE is offered the goal straight back every 24 h —
    measured on g-115-13788 (the uv-install one-box-per-pass goal): re-claim gaps of
    26-32 h after each box's own locus release, five no-change re-read passes between
    2026-11-25T02:00Z, while the boxes whose unit was still open were reached by none
    of them. A done unit does not stop being done at 24 h.

    THE SIGNAL, the same one g-378-17388 gave the role hold. A locus entry whose `at`
    is the NEWEST timestamp across ALL of the goal's release entries says the release
    happened after every other hand-back — the box's own exit was the goal's last word,
    which for a one-box-per-pass goal means the box's unit is done. One entry per box:
    a box with an OLDER locus entry behind a newer one is a box that came back and let
    go again for a different reason, and keeps only the windowed hold. The hold LIFTS
    when the goal's record changes: `last_modified` strictly NEWER than that entry's
    `at` is a substantive edit (the goal's text changed, a defer was written), which is
    exactly when a box that was done should see the goal again. An absent or
    unparseable `last_modified` FAILS OPEN to the windowed read alone, so a broken
    changed-signal strands nothing (every failure lands on "goal visible"), the same
    contract latest_role_release_at's durable branch carries.

    Sorted and de-duplicated; [] when there is none. `now` is accepted for call-shape
    parity with locus_release_boxes and is not read: a durable hold has no expiry."""
    if not isinstance(release_negatives, list):
        return []
    newest = None
    for entry in release_negatives:
        if not isinstance(entry, dict):
            continue
        ts = _parse_ts(entry.get("at"))
        if ts is not None and (newest is None or ts > newest[0]):
            newest = (ts, entry)
    if newest is None:
        return []
    newest_ts, newest_entry = newest
    if str(newest_entry.get("kind") or "").strip().lower() != "locus":
        return []
    changed_ts = _parse_ts(last_modified)
    if changed_ts is not None and changed_ts > newest_ts:
        return []
    box = str(newest_entry.get("box") or "").strip()
    if not box or box.lower() == "unknown":
        return []
    return [box]


def _release_boxes(release_negatives, now, window_hours, kind) -> "list[str]":
    """The boxes behind in-window `release_negatives` entries of exactly `kind`; the entry
    rules are the ones locus_release_boxes documents, shared with other_release_boxes."""
    if not isinstance(release_negatives, list):
        return []
    cutoff = now - datetime.timedelta(hours=float(window_hours))
    boxes = set()
    for entry in release_negatives:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("kind") or "").strip().lower() != kind:
            continue
        box = str(entry.get("box") or "").strip()
        if not box or box.lower() == "unknown":
            continue
        ts = _parse_ts(entry.get("at"))
        if ts is None or ts < cutoff:
            continue
        boxes.add(box)
    return sorted(boxes)


#: How long a not-due release keeps a goal out of a worker's walk, in hours. Measured
#: 2026-11-24 over 7 days of release_negatives (411 not-due releases of non-recurring
#: goals): 72 were followed by another claim within 2 h and 53 of those ended not-due
#: again. Two hours dropped those 53 claims and delayed 19 productive pick-ups and 4
#: completions by at most 2 h; six hours would have dropped 39 more and delayed 12.
#: Raised to 12 h on 2026-11-29: that count weighed every dropped claim alike, and a claim
#: is not cheap on a slow Body. From 11-26 to 11-29 the zakcode Bodies held each goal they
#: then released not-due for a median 3.8 h (144 of their 959 active hours), and 27 of
#: those 31 goals had been released not-due before. A 12 h hold would have spared them 11
#: such re-claims (61 h) and 8 more claims of the same goals that ended in a hand-back or
#: a partial release (54 h), against 4 of their closes held back by at most 12 h; over the
#: whole fleet, by release time, 177 not-due re-releases against 43 closes. A held-back
#: close still lands; the hours of a claim that would end not-due go to another goal.
NOT_DUE_RELEASE_WINDOW_HOURS = 12.0

#: : the time anchor of a stored wait inside a command, as the worker-loop recipe writes it
#: (`--after 2026-12-07T11:58:03`). Only this flag: it is what the measured waits carried ().
_AFTER_FLAG = re.compile(r"--after[=\s]+['\"]?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?)")


def wait_anchors(preconditions) -> list:
    """The parsed time anchors of a goal's STRUCTURED waits (dicts carrying a `type`): an
    after_time's `anchor`, and each `--after <ISO>` in a command_succeeds `command`. A wait with
    no anchor (a PR-merge gate) adds nothing, and an anchor that does not parse is skipped."""
    out = []
    if not isinstance(preconditions, list):
        return out
    for p in preconditions:
        if not isinstance(p, dict) or "type" not in p:
            continue
        if p.get("type") == "after_time":
            found = [p.get("anchor")]
        elif p.get("type") == "command_succeeds" and isinstance(p.get("command"), str):
            found = [m.group(1) for m in _AFTER_FLAG.finditer(p["command"])]
        else:
            continue
        out.extend(ts for ts in (_parse_ts(v) for v in found) if ts is not None)
    return out


def latest_not_due_release_at(release_negatives, now: datetime.datetime,
                              window_hours: float = NOT_DUE_RELEASE_WINDOW_HOURS, *,
                              recurring: bool = False, deferred_until=None, preconditions=None,
                              pull_signal_set_at: Optional[datetime.datetime] = None,
                              reopened_at: Optional[datetime.datetime] = None
                              ) -> Optional[str]:
    """The `at` of the newest `kind: not-due` release inside the window, else None.

    A Body that finds a goal's gate still holds releases it with `--reason-kind
    not-due`. The worker-loop recipe writes a structured defer in the same step, and a
    goal that carries one never reaches a walk: the selector's defer arm skips it and
    the release renews its clock (g-115-12257). Nothing read the not-due entry itself,
    so a release with no defer beside it left the goal as offerable as before, and the
    next Body found the same gate again: g-374-137-d was released at 21:24 and claimed
    and released again at 21:28 (2026-11-23); g-382-314 passed through three Bodies
    that way before a fourth wrote the defer. Derived and dated like
    latest_role_release_at, so it ages out, and read for EVERY box: whether a goal is
    due does not depend on the box asking.

    Not for a RECURRING goal while its schedule decides when it is due: a 12 h hold could
    skip an occurrence of a short-interval one. A live pull_signal ends that. It bypasses
    the schedule (the selector's hour gate and _recurring_due.not_due_yet both let the goal
    through), so nothing held the goal between hand-backs: g-370-09 was claimed 15 times in
    24 h while its signal was live, and each pass re-measured the same gates and handed it
    back not-due (g-353-13714). `pull_signal_set_at` is the `set_at` of that LIVE signal,
    given for a recurring goal only; None means no live signal and the goal keeps the
    exemption. A signal stamped at or after the release is the event the Body waited for,
    which is what a pull signal exists to act on, so it lifts the hold the way a wait
    anchored after the release does; the next not-due release is newer than the stamp and
    holds the goal again, so a stamp costs one claim. Not when `deferred_until` is at or
    after the release: that is the releaser's own time gate, which the selector's time
    gate keeps while it is ahead and gives up the moment it passes. A deferred_until
    from before the release is a lapsed gate, not a choice, and does not count. A defer clear
    writes exactly such a time: the update-goal writers set deferred_until to the clear's own
    moment when goal_not_due_release_at reads a hold, because the clear says the wait is over
    (g-391-49).

    Not when a stored wait is anchored at or after the release (g-378-17382, wait_anchors):
    the releasing Body stored a wait for an event after it (a review verdict, a CI result, a
    later time), and the selector's own precondition check keeps the goal out while that wait
    fails. Once it passes, what the Body waited for has come, so the goal is offered at once,
    not at release + 12 h. A wait anchored BEFORE the release keeps the hold: it could already
    pass when the Body found the goal not due, which is how 13 of the 15 pass-now goals of
    g-378-17146's census were spent; the anchored rule read all 15 right. A wait that carries no
    time keeps the hold too (g-383-112's, a script): nothing says it was failing at the release.
    One false wake costs one claim, since the next not-due release is newer than the anchor; an
    exemption with no such bound was reverted on 2026-11-30 (rb-102269).

    Nor when a stored `review_verdict` wait was shut at store time (g-378-19061). It carries no
    anchor, but the Body stored it for a verdict it did not have: the precondition check holds the
    goal while that fails, and a pass means the verdict is in. A hand-stored wait before a release
    (the worker-loop's gate-first order) would otherwise keep a rejected goal out for the full 12 h.

    Not when the goal was reopened at or after the release (`reopened_at`, its reopen stamp as a
    time). The release judged the goal before it closed, and a reopen out of a terminal status (the
    rework a close review's REJECT asks for) starts a new epoch. The hold used to outlive it:
    g-391-254 was released not-due at 13:12 on 2026-12-16, reopened by its REJECT at 18:46, and
    offered to no walk until a Body took it by hand at 21:55. A not-due release written after the
    reopen is newer than the stamp and holds the goal again, so a reopen costs at most one claim.

    Only `kind` exactly `not-due` counts. An entry whose `at` does not parse is
    skipped, never counted. guard-487 asks a suppression gate to fail closed, but a
    window cannot be bounded without its date: holding the goal on an undated entry
    would hold it for good, the lasting mark these readers refuse to leave (see
    latest_role_release_at). The open side costs one claim. `now` is passed in.
    """
    if not isinstance(release_negatives, list):
        return None
    if recurring and pull_signal_set_at is None:
        return None
    cutoff = now - datetime.timedelta(hours=float(window_hours))
    newest_ts, newest_at = None, None
    for entry in release_negatives:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("kind") or "").strip().lower() != "not-due":
            continue
        ts = _parse_ts(entry.get("at"))
        if ts is None or ts < cutoff:
            continue
        if newest_ts is None or ts > newest_ts:
            newest_ts, newest_at = ts, entry.get("at")
    if newest_ts is None:
        return None
    chosen = _parse_ts(deferred_until)
    if chosen is not None and chosen >= newest_ts:
        return None
    if any(anchor >= newest_ts for anchor in wait_anchors(preconditions)):
        return None
    if any(isinstance(p, dict) and p.get("type") == "review_verdict" and p.get(UNMET_AT_STORE)
           for p in (preconditions if isinstance(preconditions, list) else [])):
        return None
    if recurring and pull_signal_set_at >= newest_ts:
        return None
    if reopened_at is not None and reopened_at >= newest_ts:
        return None
    return newest_at


def goal_not_due_release_at(goal, now: datetime.datetime, *, pull_enabled: bool = True,
                            pull_max_age_hours: float = 24.0) -> Optional[str]:
    """latest_not_due_release_at over a goal RECORD: the hold the selector reads, as one call.

    Two kinds of site ask whether a goal sits inside a not-due release's hold: the selector, when it
    scores the goal, and the update-goal writers, when a defer clear is about to end that hold
    (g-391-49) or a deferred_until clear would bring back one its old date had ended (g-378-18689).
    One reader keeps their inputs from drifting apart: a copy that read fewer of them
    would end holds the selector keeps, or leave ones it would end. A record with no verification
    block, or one that is not a dict, reads as having no stored waits, because the daemon calls this
    inside the write lock and a raise there would fail the clear.

    A moment that the goal's hold in words names (`precondition_unmet: ... net <time>`) is the
    releaser's own time gate too, so it is read beside deferred_until (g-353-13847): the selector's
    defer arm keeps the goal while it is ahead. A clear takes the words away before it asks here, so
    it still finds the hold and ends it with its stamp.

    A recurring goal reads as carrying a live pull_signal when `pull_enabled` and
    pull_signal_producer.live_age_hours find its own signal live within `pull_max_age_hours`:
    the one liveness rule, on the two inputs the selector's hour gate and
    _recurring_due.not_due_yet take from the config's pull_boost block. The defaults are the
    shipped values (test_worker_walk_not_due_release pins them). The selector passes its loaded
    config; the update-goal writers run inside the write lock, read no config and pass nothing.
    """
    verification = goal.get("verification")
    pull_set_at = None
    if goal.get("recurring") and pull_enabled:
        sig = goal.get("pull_signal")
        if live_age_hours(sig, now, pull_max_age_hours) is not None:
            pull_set_at = _parse_ts(sig.get("set_at"))
    until = [t for t in (_parse_ts(goal.get("deferred_until")), *named_moments(goal.get("defer_reason"))) if t]
    return latest_not_due_release_at(
        goal.get("release_negatives"), now,
        recurring=bool(goal.get("recurring")),
        deferred_until=max(until).isoformat() if until else None,
        preconditions=verification.get("preconditions") if isinstance(verification, dict) else None,
        pull_signal_set_at=pull_set_at,
        reopened_at=_parse_ts(_reopen_stamp.read(goal)))


#: How long a box's own `other` release keeps that goal out of the SAME box's walk, in
#: hours. The case it exists for is a Body letting go of a goal it cannot fit before its
#: compaction, and that Body is past the compaction well inside the hour.
OTHER_RELEASE_WINDOW_HOURS = 1.0


def other_release_boxes(release_negatives, now: datetime.datetime,
                        window_hours: float = OTHER_RELEASE_WINDOW_HOURS
                        ) -> "list[str]":
    """The boxes that released this goal with `kind: other` inside the window.

    The worker loop tells a Body whose goal will not fit to release it unstarted with
    `--reason-kind other` and keep looping. Nothing read that kind, so the next walk on
    the same box offered the same goal straight back. One Body worked around it by
    releasing `not-due` with a defer instead, which hides the goal from EVERY box: on
    2026-11-24 a single box released 204 goals that way, 151 for its own context budget,
    and held 38 of the 40 budget defers then pending. Per box, like locus: the reason is
    this Body's, and any other Body may take the goal at once. Entry rules as locus.
    """
    return _release_boxes(release_negatives, now, window_hours, "other")
