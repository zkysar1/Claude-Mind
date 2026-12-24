#!/usr/bin/env python3
"""goal-store-resolve.py — which queue holds a goal, and does it carry blocker evidence?

Called by iteration-close.sh at every phase entry so `--source` is DERIVED from the
goal id instead of demanded from the caller, and by do_verify before a
`--status blocked` write so the refusal comes with a shell-level remedy.

WHY (measured 2026-08-30, coach, small-model Bodies): a Body that had
correctly diagnosed a human-gated block (a third-party API returning 403 until
the operator re-authorizes the app) tried `iteration-close.sh --phase verify
--status blocked` FOUR times — with `--source external` (not a store), then
`--source agent` (the wrong store), then `--source world` (right store, but the
daemon refused `blocker_ref_required_for_blocked_status` with a remedy that
names an HTTP header). Every recovery hint parroted the Body's own invalid
`--source` back as the retry command. The goal never recorded its block.

SECOND DEFECT (measured 2026-10-14, alpha, closing g-115-11911): the probe reads the
aspiration the id's `g-<n>-` prefix names, but a groom rehome (g-353-65) moves a goal to
another aspiration under the SAME id. 24 pending goals rehomed asp-115 -> asp-378 had no row
left in asp-115, so `iteration-close.sh --phase verify --source world` refused each with
"found in neither queue" and the goal could not close. probe() asks the per-goal query, which
is keyed on the id. It asks it FIRST: the aspiration read by id went to both queues, and the
queue that does not hold the aspiration answered 404 at every phase of every close.

    goal-store-resolve.py --goal <id> [--source <given>] [--sid <session>]
        stdout line 1: the resolved store (world|agent); line 2 (optional): a
        note when the resolved store differs from the given one.
        rc 0 resolved | 1 refused (stderr says why) | 2 unknown (probe
        unavailable — daemon down or an id with no derivable aspiration): the
        caller keeps its own value. An id that both queues hold is refused too
        unless --source names one of them: those are two goals (aspirations.md,
        Dual-Scope Bootstrap IDs), and only the caller knows which one is meant.
        With --sid also rc 3: --source names the one <session> never took, and its
        claim is on the other (stderr names the queue the claim is in).
    goal-store-resolve.py --goal <id> --source <store> --blocker-evidence
        rc 0 the goal carries blocker_ref or a non-empty blocked_by |
        1 it carries neither | 2 unknown.
    goal-store-resolve.py --goal <id> --source <store> --sid <session> --completed-elsewhere
        Did a session OTHER than <session> already COMPLETE this goal? (g-115-12671)
        stdout: one JSON line {goal, sid, verdict, status, completed_by_sid, completed_at}.
        rc 0 completed-elsewhere (STOP working it; a close would sit on that session's
        record) | 1 not completed, or completed by <session> itself | 2 unknown (no
        clean read of the record, no <session>, or completed with no completed_by_sid
        to compare). Read through the single-goal query, not the whole aspiration.
        A RECURRING goal reads pending again after its close, so a repeat close from the session
        that landed the first one reads not-completed by status alone (g-115-14548). With no claim
        time known (the checkpoint does not name this goal) the record answers instead: pending,
        no claim stamp, `completed_by_sid` this session, `outcome_class` stamped (the landed-close
        fingerprint) and `lastAchievedAt` younger than the goal's interval is completed-by-self,
        with `repeat_close: true` in the line. Only this entry point asks; still_mine() does not.
    goal-store-resolve.py --goal <id> --source <store> --sid <session> --still-mine
        Is this goal still <session>'s to work? (g-115-12828) The one question worker-loop
        Phase 3.4 asks: the completed-elsewhere verdict above, plus whether the record still
        carries <session>'s claim. stdout: one JSON line {goal, sid, verdict, branch, ...evidence}.
        verdict: completed-elsewhere | held | completed-by-self | cleared | overwritten | taken |
        closed | unknown. branch (what the verdict asks of the Body, worker-loop-rare-branches.md
        "Claim lost mid-unit"): stop | continue | re-assert | contest | salvage.
        rc 0 NOT yours any more (completed-elsewhere, cleared, overwritten, taken, closed) |
        1 still yours (held, completed-by-self) | 2 unknown. A cleared, overwritten or taken
        verdict is confirmed by a reverse lookup on the claim stamp (`confirmed`); a lookup that
        contradicts it makes the answer unknown, because a loss is a negative conclusion.
    goal-store-resolve.py --sid <session> --stranded-unit
        The deadman wake text's question (g-115-12828): was this Body's unit in flight and is it
        still its own? Reads the Body's iteration checkpoint for the goal and asks the --still-mine
        question about it. No checkpoint, or one whose phase_completed is verify (the close
        landed), is {verdict: no-unit}, rc 1.
    goal-store-resolve.py --goal <id> --source <store> --sid <session> --agent <agent> --cross-lane-close
        Did <session>, a session of <agent>, close a goal routed AWAY from <agent> without ever having
        touched it? (g-115-8442) The audit-only question iteration-close verify asks AFTER its status
        write: a cross-lane-close verdict appends one capability-route-gate row to
        override-bypass-ledger.jsonl (context.via "iteration-close verify") and says so on stderr. The
        close is never refused (core/config/rationale/close-without-claim-audit.md). stdout: one JSON
        line {goal, sid, agent, verdict, ...evidence, audited}. verdict: cross-lane-close | ok | unknown.
        rc 0 cross-lane-close | 1 ok | 2 unknown (no clean read of the goal, no <session> or <agent>,
        or the routing predicate or the ledger helper could not load).
    goal-store-resolve.py --goal <id> --source <store> --routine-label [--override "<why>"]
        May a COMPLETED close of this goal carry outcome_class routine? (g-115-16497) Only a recurring
        goal's may: routine is a recurring occurrence that found nothing to act on, and every other close
        is deep (execute-protocol digest, Outcome Classification). stdout: one JSON line {goal, verdict}.
        verdict: recurring | one-off | unknown. rc 0 one-off (iteration-close verify refuses the close) |
        1 recurring, or a one-off with --override, which appends one routine-nonrecurring-close row to
        override-bypass-ledger.jsonl (`audited` says whether it landed) | 2 unknown (no clean read).

`decide()`, `completed_elsewhere()`, `claim_state()`, `still_mine()`, `claimed_in_other_queue()`, `cross_lane_close()` and `routine_label()` are pure and branch-tested;
the probe is the daemon-only aspirations-read.sh wrapper (never a direct store read — guard-996).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _runtime_bash import bash_cmd  # noqa: E402  guard-580/581: never a bare "bash" argv[0]
from _dependency_graph import norm_blocked_by  # noqa: E402  pure shared normalizer (guard-4622)

STORES = ("world", "agent")


def decide(goal_id: str, given: str | None, holders: list[str] | None):
    """(store, note, error). `holders` = stores that hold the goal, or None when the
    probe was unavailable (unknown, not absent)."""
    given = (given or "").strip()
    known = holders is not None
    holders = [s for s in STORES if holders and s in holders]
    if given in STORES:
        if not known or given in holders:
            return given, None, None
        if holders:
            return (holders[0],
                    f"--source {given} does not hold {goal_id}; it lives in the "
                    f"{holders[0]} queue — using --source {holders[0]}", None)
        return None, None, f"{goal_id} was found in neither queue (probed world and agent)"
    if len(holders) > 1:
        lead = f"--source must be world or agent (got '{given}'), and" if given else "--source omitted and"
        return None, None, f"{lead} both queues hold a goal {goal_id} (two different goals)"
    if holders:
        why = f"('{given}' is not a store — only world|agent are)" if given else "(--source omitted)"
        return holders[0], f"resolved --source {holders[0]} from the goal id {why}", None
    if given:
        tail = ("could not resolve it from the goal id either" if not known
                else f"{goal_id} was found in neither queue")
        return None, None, f"--source must be world or agent (got '{given}'), and {tail}"
    if not known:
        return None, None, "--source omitted and it could not be resolved from the goal id"
    return None, None, f"--source omitted and {goal_id} was found in neither queue"


def has_blocker_evidence(record: dict) -> bool:
    if str(record.get("blocker_ref") or "").strip():
        return True
    # blocked_by is POLYMORPHIC in the live store: measured 2026-09-01 (zeta,
    # Linux 6.8.0-137-generic) across 2751 goals -> 160 list, 2 bare str
    # ( -> '',  -> ''). A bare-string
    # dependency IS blocker evidence; a list-only test reads it as ABSENT, so
    # iteration-close.sh's blocked-status gate refuses the write and prints
    # "it has none (no blocker_ref, no blocked_by)" about a goal that has one,
    # then steers the caller toward filing a redundant blocker. Fails closed,
    # so nothing unsafe shipped -- but the refusal reason is false. guard-5479
    # (blocked_by polymorphism) + guard-4622 (the non-adopter of a shared
    # normalizer keeps a quietly narrower predicate): the shared normalizer is
    # the one reader of this shape, so evidence means "at least one non-blank
    # dependency id" here exactly as it does for every sibling consumer.
    return bool(norm_blocked_by(record.get("blocked_by")))


def _same_sid(a: str, b: str) -> bool:
    """Session ids compare without dashes or case: a sid is a UUID that some writers
    stamp bare (32 hex) and others dashed."""
    return a.replace("-", "").lower() == b.replace("-", "").lower()


def _ts(value) -> "datetime | None":
    """Naive-UTC ISO timestamp -> datetime, or None when absent or unparseable."""
    try:
        return datetime.fromisoformat(str(value).strip()) if value else None
    except ValueError:
        return None


def _interval_hours(record: dict) -> float | None:
    """The goal's recurring interval as the selector reads it (interval_hours, else remind_days x 24,
    else 24). cadence_signals holds the one mirror of goal-selector.get_interval_hours that a light
    module can import; None when it cannot be read, so the caller fails open."""
    try:
        from cadence_signals import _interval_hours as read
        return float(read(record))
    except Exception:  # noqa: BLE001 - no interval, no repeat verdict
        return None


def _repeat_close(record: dict, sid: str, closed: "datetime | None", now: datetime) -> dict | None:
    """Evidence that `sid` already closed the occurrence this RECURRING record is at, or None.

    g-115-14548, measured 2026-11-08 to 2026-11-23 on four recurring goals: a second `iteration-close.sh
    --phase verify` on a recurring goal this session had just closed reached complete-by and advanced
    achievedCount, currentStreak and lastAchievedAt again (one pass counted twice, minutes apart). Nothing
    on the record told the close from a new occurrence except what a close leaves: the claim is
    popped, status is pending, `completed_by_sid` names the closer and `outcome_class` is stamped
    (a half-run close has none and stays retryable, as for any goal). A new occurrence is CLAIMED
    first, so any claim stamp means nobody is repeating. `lastAchievedAt` inside the interval means
    the selector would not have offered the goal again, so no new occurrence was due.
    """
    if not record.get("recurring") or str(record.get("status") or "").strip().lower() != "pending":
        return None
    by = str(record.get("completed_by_sid") or "").strip()
    if not by or not _same_sid(by, sid) or not record.get("outcome_class") or closed is None:
        return None
    if record.get("claimed_by") or record.get("claimed_by_sid") or record.get("claimed_at"):
        return None
    interval = _interval_hours(record)
    hours = (now - closed).total_seconds() / 3600.0
    if interval is None or not 0 <= hours < interval:  # a negative age is a corrupt stamp: fail open
        return None
    return {"repeat_close": True, "last_achieved_at": record.get("lastAchievedAt"),
            "hours_since_close": round(hours, 3), "interval_hours": interval}


def completed_elsewhere(record: dict | None, sid: str, claimed_at: str | None = None,
                        repeat_now: "datetime | None" = None) -> tuple[str, dict]:
    """(verdict, evidence): did a session other than `sid` already COMPLETE this goal?

    g-369-369, 2026-10-16: a Body took the goal over, the original holder completed it
    (`completed_by_sid` stamped by the daemon at that transition), and the taker worked the
    finished goal for another 4 h. Nothing on the taker's side read the goal's own status.

      completed-elsewhere  status completed and `completed_by_sid` names another session.
      completed-by-self    status completed and `completed_by_sid` is `sid`.
      not-completed        any other status.
      unknown              no record, no `sid`, or completed with no `completed_by_sid`
                           to compare (a record older than the stamp). Never a verdict
                           either way: the caller falls back to what it did before.

    `completed_by_sid` is the daemon's first-wins stamp, so it names the session that
    completed the goal and no later writer can have replaced it.

    A RECURRING goal is pending again after every close (g-115-15723), so its status never
    reads completed. For it, `claimed_at` (this session's claim time) is the other half of
    the test: a close with `lastAchievedAt` AFTER the claim, stamped by `completed_by_sid`
    (restamped each cycle, so it names the latest closer; guard-6228), is a completion of
    the occurrence this session holds. Without `claimed_at` the old verdict stands, unless the caller
    passes `repeat_now` (g-115-14548): then, with no claim time, the record alone can say this session
    already closed the occurrence (see _repeat_close) and the verdict is completed-by-self with
    `repeat_close` in the evidence. That arm sits exactly where the one above has no evidence (no
    claim time), so it is reached on the population it exists for. still_mine() leaves it off.
    """
    sid = (sid or "").strip()
    if not isinstance(record, dict) or not sid:
        return "unknown", {}
    status = str(record.get("status") or "").strip().lower()
    by = str(record.get("completed_by_sid") or "").strip()
    evidence = {"status": status or None, "completed_by_sid": by or None,
                "completed_at": record.get("completed_at") or None,
                "outcome_class": record.get("outcome_class") or None}
    if status != "completed":
        closed, claim = _ts(record.get("lastAchievedAt")), _ts(claimed_at)
        if record.get("recurring") and by and closed and claim and closed > claim:
            evidence["last_achieved_at"] = record.get("lastAchievedAt")
            return ("completed-by-self" if _same_sid(by, sid) else "completed-elsewhere"), evidence
        if claim is None and repeat_now is not None:
            repeat = _repeat_close(record, sid, closed, repeat_now)
            if repeat:
                return "completed-by-self", {**evidence, **repeat}
        return "not-completed", evidence
    if not by:
        return "unknown", evidence
    return ("completed-by-self" if _same_sid(by, sid) else "completed-elsewhere"), evidence


def _checkpoint_claim_time(goal_id: str, sid: str) -> str | None:
    """This session's claim time for `goal_id`: the in-flight checkpoint's selected_at, only
    when the checkpoint names this goal (a worker's claim and its selection are one step).
    None on any miss, so the caller keeps the status-only verdict."""
    agent = os.environ.get("MIND_AGENT", "").strip()
    if not agent or not sid:
        return None
    try:
        from _paths import agent_session_dir
        cp = json.loads((Path(agent_session_dir(agent, sid)) / "iteration-checkpoint.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - fail-open: no checkpoint, no claim time
        return None
    return cp.get("selected_at") if isinstance(cp, dict) and cp.get("goal_id") == goal_id else None


def _store_claim_time(record: dict | None, sid: str) -> str | None:
    """This session's claim time as the goal record holds it: `claimed_at`, only while the record's
    claim names `sid`. Every claim restamps it, so it dates the occurrence held NOW, which the checkpoint
    cannot after a re-claim of the same goal: a worker's close never clears its checkpoint, and
    aspirations-claim.sh keeps an anchor that already names the goal, so selected_at stays at the FIRST
    claim. On g-115-15504 (2026-11-25) that read a Body's own landed close as one inside the current
    claim: five later closes were refused "already closed by this session" over six hours and the hourly
    goal never advanced. None when the record holds no claim of this session (released, or taken over):
    the checkpoint then dates the claim this session started."""
    if not isinstance(record, dict) or not sid:
        return None
    holder = str(record.get("claimed_by_sid") or "").strip()
    return (record.get("claimed_at") or None) if holder and _same_sid(holder, sid) else None


# --- still-mine () -----------------------------------------------------------------
#
# A Body can finish a unit and find its claim gone: five measured cases on four goals
# (core/config/rationale/worker-claim-lost-mid-unit.md). completed_elsewhere() above sees only a
# COMPLETED goal; claim_state() reads what the other ways of losing a claim leave on the record.

# Statuses no claim comes back from: a Body still working one has lost the goal, not just the claim.
_CLOSED_STATUSES = ("skipped", "expired", "superseded", "decomposed")
# The checkpoint's selected_at lands a few seconds AFTER the claim it belongs to.
_SINCE_SLACK = timedelta(seconds=60)
# A checkpoint whose phase_completed is one of these has seen its unit's close land.
_CLOSED_PHASES = ("verify",)
# What each verdict asks of the Body (worker-loop-rare-branches.md "Claim lost mid-unit").
BRANCHES = {
    "held": "continue", "completed-by-self": "continue", "unknown": "continue", "no-unit": "continue",
    "completed-elsewhere": "stop", "cleared": "re-assert", "overwritten": "contest",
    "taken": "salvage", "closed": "salvage",
}
# The verdicts that mean "not yours any more" (rc 0), and the three a reverse lookup must confirm.
_LOST = ("completed-elsewhere", "cleared", "overwritten", "taken", "closed")
_CONFIRM = ("cleared", "overwritten", "taken")


def _parse_iso(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or "").strip()).replace(tzinfo=None)
    except ValueError:
        return None


def claim_state(record: dict | None, sid: str, since: str | None = None) -> tuple[str, dict]:
    """(verdict, evidence): does the record still carry THIS session's claim?

    A claim is a PAIR of stamps (claimed_by + claimed_by_sid, with claimed_at); the claim's --start
    also writes executed_by_sid. The cases, from the records of g-374-763, g-353-13578, g-374-2558
    and g-374-1415:

      held         in-progress and claimed_by_sid is `sid`.
      cleared      no claim stamp at all and `sid` still the executor: a sweep or a release took the
                   claim and nobody has started the goal since. A RECURRING goal needs `since` (the
                   unit's start): a close of this occurrence since then is completed-by-self.
      overwritten  another session's claim stamp over a goal `sid` still executes: a late claim
                   write landed over a live executor.
      taken        another session holds the claim stamp, or has started the goal since. A
                   stamp OLDER than `since` (`sid`'s own claim) reads taken even over `sid`'s
                   executor stamp: `sid` lost first-claim-wins (g-115-16445).
      closed       skipped, expired, superseded or decomposed: the goal is gone, not just the claim.
      unknown      no record or no `sid`, a claimed_by name with no sid (an absent sid fails closed,
                   guard-2889), a combination nothing above measured, or a recurring goal with no
                   `since`. Never a verdict either way: the caller carries on.

    Evidence is scalars (the record carries kilobytes of notes); another session's id is cut to 8
    characters, the width a board post needs.
    """
    sid = (sid or "").strip()
    if not isinstance(record, dict) or not sid:
        return "unknown", {}
    status = str(record.get("status") or "").strip().lower()
    claimed_sid = str(record.get("claimed_by_sid") or "").strip()
    claimed_name = str(record.get("claimed_by") or "").strip()
    executed_sid = str(record.get("executed_by_sid") or "").strip()
    evidence = {"status": status or None, "claimed_by": claimed_name or None,
                "claimed_by_sid": claimed_sid[:8] or None, "executed_by_sid": executed_sid[:8] or None,
                "claimed_at": record.get("claimed_at") or None}
    if status in _CLOSED_STATUSES:
        return "closed", evidence
    if claimed_sid:
        if _same_sid(claimed_sid, sid):
            return ("held" if status == "in-progress" else "unknown"), evidence
        if not (executed_sid and _same_sid(executed_sid, sid)):
            return "taken", evidence
        start, stamped = _parse_iso(since), _parse_iso(record.get("claimed_at"))
        if start is not None and stamped is not None and stamped < start - _SINCE_SLACK:
            return "taken", evidence
        return "overwritten", evidence
    if claimed_name or status not in ("pending", "in-progress") or not executed_sid:
        return "unknown", evidence
    if not _same_sid(executed_sid, sid):
        return "taken", evidence
    if record.get("recurring"):
        start = _parse_iso(since)
        if start is None:
            return "unknown", evidence
        achieved = _parse_iso(record.get("lastAchievedAt"))
        if achieved is not None and achieved >= start - _SINCE_SLACK:
            by = str(record.get("completed_by_sid") or "").strip()
            return ("completed-by-self" if by and _same_sid(by, sid) else "unknown"), evidence
    return "cleared", evidence


def still_mine(record: dict | None, sid: str, since: str | None = None) -> tuple[str, dict]:
    """(verdict, evidence): the completed-elsewhere verdict where a session has COMPLETED the goal,
    otherwise the claim's."""
    verdict, evidence = completed_elsewhere(record, sid)
    if verdict in ("completed-elsewhere", "completed-by-self"):
        return verdict, evidence
    return claim_state(record, sid, since)


def claimed_in_other_queue(goal_id: str, given: str | None, found: dict, sid: str) -> str | None:
    """The refusal when `given` names the one of two same-id goals that `sid` never took, else None.

    A session that claimed its own g-001-01 and closed with --source world closed the world's goal of
    that id, with exit 0, and left its own in progress. Only a clean positive refuses: both queues
    hold the id, the other goal is in progress under this session's claim, and the named one carries
    no stamp of this session."""
    given = (given or "").strip()
    other = {"world": "agent", "agent": "world"}.get(given)
    if other is None or given not in found or claim_state(found.get(other), sid)[0] != "held":
        return None
    if any(_same_sid(str(found[given].get(stamp) or ""), sid)
           for stamp in ("claimed_by_sid", "executed_by_sid", "completed_by_sid")):
        return None
    return (f"--source {given} names a goal this session never claimed. Both queues hold a goal {goal_id} "
            f"(two different goals), and this session's claim is on the {other} queue's. Close that one with "
            f"--source {other}. If you mean the {given} queue's, claim it first.")


# --- cross-lane close () -------------------------------------------------------------
#
# A claim refused for lane (`cross_lane_refused`) and a verify close are written by different code, and
# nothing joined them: a session could close a goal routed to another agent without ever claiming it,
# and no ledger row said so (a cross-lane claim OVERRIDE is audited at the claim; this door was not).
# The close stays PERMITTED, because box-bound work, a partner's abandoned unit and the sweeps all finish
# goals they never claimed. It becomes VISIBLE. Rationale: core/config/rationale/close-without-claim-audit.md


def cross_lane_close(record: dict | None, sid: str, agent: str, routes_away) -> tuple[str, dict]:
    """(verdict, evidence): did `sid`, a session of `agent`, close a goal routed AWAY from `agent`
    without ever having touched it?

      cross-lane-close  `routes_away(intended_agent, agent)` (the predicate the claim gate uses) and
                        neither the claim stamp nor the executor stamp names `sid`. The close writes
                        first and this reads after it, so only a close that landed is audited; the
                        terminal transition pops the claim pair (guard-151) and the executor stamp,
                        written at the claim and surviving completion (g-115-5365), is what shows a
                        session claimed the goal.
      ok                everything else: not routed away (unset, `either`, `agent` itself, or off the
                        live roster), or this session claimed or executed it. A cross-lane CLAIM is
                        audited at the claim.
      unknown           no record, no `sid` or no `agent`. Never a verdict either way.

    `routes_away` is asked LAST, so the module it comes from is never loaded for a close that is
    in-lane or that this session held. Evidence is scalars; another session's id is cut to 8 characters.
    """
    sid, agent = (sid or "").strip(), (agent or "").strip()
    if not isinstance(record, dict) or not sid or not agent:
        return "unknown", {}
    intended = str(record.get("intended_agent") or "").strip()
    claimed_sid = str(record.get("claimed_by_sid") or "").strip()
    executed_sid = str(record.get("executed_by_sid") or "").strip()
    evidence = {"status": str(record.get("status") or "").strip().lower() or None,
                "intended_agent": intended or None, "claimed_by": record.get("claimed_by") or None,
                "claimed_by_sid": claimed_sid[:8] or None, "executed_by": record.get("executed_by") or None,
                "executed_by_sid": executed_sid[:8] or None}
    if any(s and _same_sid(s, sid) for s in (claimed_sid, executed_sid)):
        return "ok", evidence
    if not intended or intended in ("either", agent) or not routes_away(intended, agent):
        return "ok", evidence
    return "cross-lane-close", evidence


def routine_label(record: dict | None) -> str:
    """May a COMPLETED close of this record carry outcome_class routine? ()

      recurring  the record's `recurring` is truthy: routine stays the caller's call.
      one-off    a record whose `recurring` is not truthy, ABSENT included: a one-off goal's
                 record carries no `recurring` key at all (measured 2026-12-17 on a clean
                 single-goal row), so absence is the one-off reading, not a missing answer.
      unknown    no record. Never a verdict either way.
    """
    if not isinstance(record, dict):
        return "unknown"
    return "recurring" if record.get("recurring") else "one-off"


def _read_aspiration(store: str, asp_id: str) -> dict | None:
    """The aspiration record from one store via the daemon wrapper, or None when
    that store did not answer with one (unreachable, absent, error payload)."""
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-read.sh", "--source", store, "--id", asp_id),
                              capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    rec = data if isinstance(data, dict) else (data[0] if data else None)
    if not isinstance(rec, dict) or "goals" not in rec:
        return None
    return rec


def _query_holders(goal_id: str) -> dict:
    """{store: goal-record} from the per-goal query, which is keyed on the goal's id and
    so finds a goal that no longer sits in the aspiration its id names. {} when the query
    did not answer (rc != 0, empty or non-list payload) or matched nothing.

    A groom rehome (g-353-65) moves a goal under the SAME id and leaves a superseded
    pointer in the old aspiration (rb-12686). The query is union-only, so each row carries
    the `source` queue it came from. Where one queue holds both the pointer and the live
    copy the live copy is kept: a blocker-evidence check must read the record the goal
    runs on, and a lone pointer is kept only when nothing else matches."""
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"),
                              capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return {}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        return {}
    found: dict = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("id") != goal_id or row.get("source") not in STORES:
            continue
        held = found.get(row["source"])
        if held is None or held.get("status") == "superseded":
            found[row["source"]] = row
    return found


def probe(goal_id: str):
    """({store: goal-record}, known) — known=False when no store answered at all."""
    m = re.match(r"^g-(\d+)-", goal_id or "")
    if not m:
        return {}, False
    # A row with `read_from` (peer mirror) or `disposition` (archived) does not settle it: the
    # whole-aspiration reads below decide those, as they decide when the query has no row.
    rows = _query_holders(goal_id)
    if rows and not any(r.get("read_from") or r.get("disposition") for r in rows.values()):
        return rows, True
    asp_id = f"asp-{m.group(1)}"
    found, answered = {}, False
    for store in STORES:
        rec = _read_aspiration(store, asp_id)
        if rec is None:
            continue
        answered = True
        for g in rec.get("goals") or []:
            if isinstance(g, dict) and g.get("id") == goal_id:
                found[store] = g
                break
    if answered and not found:
        found = rows
    return found, answered


def _clean_record(goal_id: str, given: str | None) -> dict | None:
    """The one CLEAN single-goal row for `goal_id`. The single-goal query (0.04-0.31 s), not probe():
    probe() reads the whole aspiration (2.09 s for asp-115) and this runs on every worker close. Only a
    CLEAN row counts -- `read_from` marks a peer-mirror row, which can lag the store of record
    (iteration-close.sh _refuse_candidate_close reads it the same way). `given` picks the store;
    without one a lone row is the answer and two are no answer."""
    clean = {s: r for s, r in _query_holders(goal_id).items() if not r.get("read_from")}
    if given in STORES:
        return clean.get(given)
    return next(iter(clean.values())) if len(clean) == 1 else None


def _read_checkpoint() -> dict | None:
    """This Body's own iteration checkpoint (loop-state-save.sh read): the one local record of the
    goal its unit is on and when the unit began. None when there is none or it cannot be read."""
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "loop-state-save.sh", "read"),
                              capture_output=True, text=True, timeout=30)
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _holds_by_sid(sid: str) -> set[str] | None:
    """Ids of the goals whose claim stamp names `sid`: the reverse lookup the deadman wake text runs.
    It filters on the claim stamp where the per-goal query filters on the goal id, so it is a second,
    independent reading of the same fact. None when it did not answer."""
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "claimed_by_sid", sid, "--full"),
                              capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    return {r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)
            and _same_sid(str(r.get("claimed_by_sid") or ""), sid)}


def _answer_still_mine(goal_id: str, given: str | None, sid: str, since: str | None) -> int:
    """Print the still-mine verdict line and return its rc. A cleared, overwritten or taken verdict is
    a negative conclusion about the Body's own state, so it needs a second signal (verify-before-
    assuming rule 1): the reverse lookup must NOT find the goal under this session's claim stamp. A
    lookup that does find it overrules the verdict to unknown; one that cannot answer leaves it."""
    verdict, ev = still_mine(_clean_record(goal_id, given), sid, since)
    if verdict in _CONFIRM:
        held = _holds_by_sid(sid)
        ev["confirmed"] = None if held is None else goal_id not in held
        if ev["confirmed"] is False:
            verdict = "unknown"
    print(json.dumps({"goal": goal_id, "sid": sid, "verdict": verdict, "branch": BRANCHES[verdict], **ev}))
    if verdict in _LOST:
        return 0
    return 1 if verdict in ("held", "completed-by-self") else 2


def _stranded_unit(sid: str) -> int:
    """The deadman wake's question: was a unit in flight, and is it still this session's? The
    checkpoint names the unit; a close that landed (phase_completed verify) or no checkpoint is no unit."""
    ckpt = _read_checkpoint() or {}
    goal_id = str(ckpt.get("goal_id") or "").strip()
    if not goal_id or str(ckpt.get("phase_completed") or "") in _CLOSED_PHASES:
        print(json.dumps({"sid": sid, "verdict": "no-unit", "branch": BRANCHES["no-unit"],
                          "phase_completed": ckpt.get("phase_completed")}))
        return 1
    return _answer_still_mine(goal_id, str(ckpt.get("source") or ""), sid, ckpt.get("selected_at"))


def _routes_away_from(intended: str, agent: str) -> bool:
    """The claim gate's own predicate (aspirations.routes_away_from), imported on first use: the other
    modes of this script run at every phase entry and never pay for it."""
    from aspirations import routes_away_from
    return bool(routes_away_from(intended, agent))


def _audit_cross_lane_close(record: dict, goal_id: str, agent: str, ev: dict) -> bool:
    """One ledger row, through the helper a cross-lane claim override uses: same sink and same `gate`, so
    override-ledger-consume.py tallies the two together, and `context.via` names this door. The helper
    swallows its own write failure (it prints a WARN), so the answer is MEASURED: did the ledger grow."""
    import _override_helpers as oh
    ledger = Path(oh.WORLD_DIR) / "override-bypass-ledger.jsonl"
    before = ledger.stat().st_size if ledger.exists() else 0
    intended = ev.get("intended_agent")
    oh.audit_cross_lane_claim(
        goal_id, agent, intended,
        f"cross-lane close without a claim (permitted, audit only; g-115-8442): {agent} closed a goal routed "
        f"to {intended}, and no claim stamp or executor stamp on the record names the closing session",
        category=record.get("category"), title=record.get("title"),
        context={"via": "iteration-close verify", "claimed_by": ev.get("claimed_by"),
                 "executed_by": ev.get("executed_by"), "executed_by_sid": ev.get("executed_by_sid")})
    return ledger.exists() and ledger.stat().st_size > before


def _answer_cross_lane_close(goal_id: str, given: str | None, sid: str, agent: str) -> int:
    """Print the cross-lane-close verdict line, audit it when positive, and return its rc. Fail-open on
    everything: an audit never holds a close, and a failure is said on stderr, never swallowed."""
    try:
        record = _clean_record(goal_id, given)
        verdict, ev = cross_lane_close(record, sid, agent, _routes_away_from)
        if verdict == "cross-lane-close":
            ev["audited"] = _audit_cross_lane_close(record, goal_id, agent, ev)
    except Exception as exc:  # noqa: BLE001
        print(f"goal-store-resolve: --cross-lane-close skipped: {exc!r}", file=sys.stderr)
        return 2
    print(json.dumps({"goal": goal_id, "sid": sid, "agent": agent, "verdict": verdict, **ev}))
    if verdict != "cross-lane-close":
        return 1 if verdict == "ok" else 2
    if ev["audited"]:
        print(f"verify: NOTE: {goal_id} is routed to {ev.get('intended_agent')}, and this session never claimed it. "
              "The close stands and is logged to override-bypass-ledger.jsonl (capability-route-gate, context.via iteration-close verify).",
              file=sys.stderr)
    else:
        print(f"verify: WARN: {goal_id} is routed to {ev.get('intended_agent')} and this session never claimed it; "
              "the close stands, but its override-bypass-ledger.jsonl row was NOT written.", file=sys.stderr)
    return 0


def _audit_routine_override(goal_id: str, given: str | None, why: str) -> bool:
    """One override-bypass-ledger row for a one-off close kept routine by --override: the single-gate shape
    (`gate`, no slots_filled; gate-overrides.md), in the sink a cross-lane close writes to. MEASURED, as there:
    did the ledger grow."""
    import hashlib
    import _override_helpers as oh
    from _fileops import locked_append_jsonl
    ledger = Path(oh.WORLD_DIR) / "override-bypass-ledger.jsonl"
    before = ledger.stat().st_size if ledger.exists() else 0
    locked_append_jsonl(ledger, {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "override_token": hashlib.sha1(why.encode("utf-8", errors="replace")).hexdigest()[:12],
        "justification": why[:1000],
        "gate": "routine-nonrecurring-close",
        "agent": os.environ.get("MIND_AGENT", "") or None,
        "session_id": os.environ.get("MIND_SID", "") or None,
        "context": {"goal_id": goal_id, "source": given, "via": "iteration-close verify"},
    })
    return ledger.exists() and ledger.stat().st_size > before


def _answer_routine_label(goal_id: str, given: str | None, override: str) -> int:
    """Print the routine-label verdict line and return its rc. An override passes a one-off and is audited;
    an audit that fails is said on stderr and the close still passes (the caller gave its reason)."""
    line = {"goal": goal_id, "verdict": routine_label(_clean_record(goal_id, given))}
    if line["verdict"] != "one-off" or not override.strip():
        print(json.dumps(line))
        return {"one-off": 0, "recurring": 1}.get(line["verdict"], 2)
    line["override"] = True
    try:
        line["audited"] = _audit_routine_override(goal_id, given, override.strip())
    except Exception as exc:  # noqa: BLE001
        print(f"goal-store-resolve: --routine-label override audit failed: {exc!r}", file=sys.stderr)
        line["audited"] = False
    print(json.dumps(line))
    print(f"verify: NOTE: {goal_id} is a one-off goal kept routine by --override-routine-nonrecurring; "
          + ("logged to override-bypass-ledger.jsonl (routine-nonrecurring-close)." if line["audited"]
             else "its override-bypass-ledger.jsonl row was NOT written."), file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    goal_id, given, evidence, sid, elsewhere, still, stranded = "", None, False, "", False, False, False
    agent, crossclose = "", False
    routine, override = False, ""
    claimed_at = None
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--goal" and i + 1 < len(argv):
            goal_id = argv[i + 1]; i += 2
        elif a == "--source" and i + 1 < len(argv):
            given = argv[i + 1]; i += 2
        elif a == "--sid" and i + 1 < len(argv):
            sid = argv[i + 1]; i += 2
        elif a == "--claimed-at" and i + 1 < len(argv):
            claimed_at = argv[i + 1]; i += 2
        elif a == "--blocker-evidence":
            evidence = True; i += 1
        elif a == "--completed-elsewhere":
            elsewhere = True; i += 1
        elif a == "--still-mine":
            still = True; i += 1
        elif a == "--stranded-unit":
            stranded = True; i += 1
        elif a == "--agent" and i + 1 < len(argv):
            agent = argv[i + 1]; i += 2
        elif a == "--cross-lane-close":
            crossclose = True; i += 1
        elif a == "--routine-label":
            routine = True; i += 1
        elif a == "--override" and i + 1 < len(argv):
            override = argv[i + 1]; i += 2
        else:
            i += 1
    if stranded:
        return _stranded_unit(sid)
    if not goal_id:
        print("goal-store-resolve: --goal required", file=sys.stderr)
        return 2
    if elsewhere:
        record = _clean_record(goal_id, given)
        verdict, ev = completed_elsewhere(record, sid,
                                          claimed_at or _store_claim_time(record, sid)
                                          or _checkpoint_claim_time(goal_id, sid),
                                          repeat_now=datetime.now())
        print(json.dumps({"goal": goal_id, "sid": sid, "verdict": verdict, **ev}))
        return {"completed-elsewhere": 0, "not-completed": 1, "completed-by-self": 1}.get(verdict, 2)
    if still:
        ckpt = _read_checkpoint() or {}
        return _answer_still_mine(goal_id, given, sid,
                                  ckpt.get("selected_at") if ckpt.get("goal_id") == goal_id else None)
    if crossclose:
        return _answer_cross_lane_close(goal_id, given, sid, agent)
    if routine:
        return _answer_routine_label(goal_id, given, override)
    found, answered = probe(goal_id)
    if evidence:
        store = given if given in STORES else (sorted(found)[0] if found else None)
        rec = found.get(store) if store else None
        if rec is None:
            return 2
        return 0 if has_blocker_evidence(rec) else 1
    wrong = claimed_in_other_queue(goal_id, given, found, sid)
    if wrong:
        print(wrong, file=sys.stderr)
        return 3
    store, note, error = decide(goal_id, given, list(found) if answered else None)
    if error:
        print(error, file=sys.stderr)
        return 1
    if store is None:
        return 2
    print(store)
    if note:
        print(note)
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(newline="\n")  # CRLF would ride every inner line of a multi-line $(...) capture (, guard-5779)
    sys.exit(main(sys.argv))
