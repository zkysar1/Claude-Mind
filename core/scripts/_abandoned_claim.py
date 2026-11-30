#!/usr/bin/env python3
"""_abandoned_claim.py — detect claims that are held by nobody ().

THE CLASS. A goal can sit `status=in-progress`, `claimed_by=<agent>`, while NO
live Body holds it. Measured 2026-09-04: one critical-path goal sat that way from
16:26 to 20:17. On release it scored 21.45 — rank 1 of 1871, next candidate
14.93 — and was claimed within 2 minutes. Two dependent goals waited behind it
the whole time, one of them for 7.3 days.

WHY THE THREE EXISTING TOOLS CANNOT SEE IT. Each name suggests coverage its
predicate does not have (guard-6002, tree node enumerator-all-clear-boundary):

  aspirations-clear-stale-claims.sh  predicate is "status is TERMINAL" — claim
                                     residue self-heal. An in-progress goal is
                                     not terminal, so it reports 0.
  claim-liveness-check.sh            asks "is this claim still MINE"
                                     (guard-1151 supersession). Its verdict()
                                     returns LIVE on
                                     `status==in-progress and claimed_by==agent`
                                     and never reads in_flight_bodies, so the
                                     abandoned claim reads healthy.
  claim-integrity-check.sh           reconcile damage / partial field survival.
                                     The fields are all intact here; verdict
                                     is clean.

None of the three is wrong. The population simply falls between them, which is
why this is a separate lane rather than a widened predicate on any of them.

THE PREDICATE IS ONE LINE:
    claimed_by is set AND status is in SCANNED_STATUSES AND the goal id appears
    in no agent_status[*].in_flight_bodies[*].goal_id (nor any legacy
    in_flight.goal_id)

    Read SCANNED_STATUSES below before quoting that line: it is {pending,
    in-progress}, NOT "in-progress" alone (which is what shipped and which
    scanned an empty set on every run — see the constant's measurement) and NOT
    "any non-terminal" (which reports live partners' blocked claims as
    releasable — measured, and the reason `blocked` is excluded).

BOTH IN-FLIGHT SHAPES ARE REQUIRED, and reading only `in_flight` opens this
detector completely (g-306-276). `in_flight` is REDUCER-owned —
team-state-in-flight.sh stamps it only when the box's running-session-id equals
MIND_SID, and SKIPs for every other Body, writing `in_flight_bodies.<sid>`
instead. A partner running as a WORKER Body is therefore invisible in
`in_flight`. Reading one shape would report every worker-held goal as abandoned
— the exact inversion this module exists to prevent.

KEEP-SAFE DIRECTION (guard-4000). The default is REPORT. A release fires only
when ALL FIVE hold:

  1. no in-flight row of either shape names the goal,
  2. claimed_at is older than `threshold_minutes` (default 180, matching
     DEFAULT_REAP_STALE_MINUTES),
  3. the goal is non-terminal,
  4. the team-state read was AUTHORITATIVE, and
  5. the holder is not demonstrably alive: the body-heartbeat carrier of the
     claim's `claimed_by_sid`, read from the store of record, does not say
     `fresh-correct` (g-115-12932), and the holder's own diary carrier holds no
     row for the goal inside the window (THE DIARY RUNG below, g-115-16255).

Condition 4 is not ceremony. `team-state-read.sh --json` is the authoritative
reader; the local tree is a read-through cache under own-cloud (guard-980), and
a mirror read that came back thin would show zero in-flight rows — making every
claim in the fleet look abandoned. So an unauthoritative read must release
NOTHING while still being allowed to report; `find_abandoned` enforces that by
zeroing `releasable` rather than by suppressing the row.

Condition 2 exists for a specific race: a Body between its claim write and its
first in_flight row write holds a real claim with no row yet. That window must
not be reaped. The threshold is the bound on it, so it is a parameter, not a
constant — measure the window before lowering it.

Condition 5 is the holder-liveness input the first four lacked, and it gates the
RELEASE only: the row stays in `abandoned`, so an alive agent that moved on and
left a claim behind is still REPORTED (as `hold`, with the carrier named). The
first four all read the in-flight rows, and a long worker run whose
`in_flight_bodies` row is missing or reaped meets every one of them. Measured
2026-10-20: g-115-5399 was released at 08:54 and the SAME sid completed it at
09:05. A Body that holds TWO claims has ONE row, so its second claim meets all
four as well (2026-10-25). The carrier is what `heartbeat-tick.sh` rewrites every
worker cycle and stops rewriting when the Body dies (gates/body_hold.py).

The carrier is read through an INJECTED `carrier_reader(agent, sid)` returning
`(verdict, evidence)` in stranded-claim-sweep's `_body_carrier_verdict`
vocabulary, so one word means one thing in both lanes and the judgement stays
gates.body_hold.evaluate_carrier (g-375-50). Only `fresh-correct` keeps a claim.
`stale`, `absent`, `closed` and `fresh-wrong` are positive readings that the
holder is not running, and they permit the release - but only when read from the
store of record: the same verdict read from the local mirror proves nothing
(guard-980), so it reports instead. Anything else, a reader that raises, or no
usable reader reports and releases NOTHING (the guard-4000 direction). A claim
that records no `claimed_by_sid` has no carrier to read; conditions 1-4 decide it.

THE DIARY RUNG (g-115-16255). A session that is not a worker Body writes no body
heartbeat: the owner seat, an assistant session on a box where the agent's loop does
not run, reads `stale` or `closed` there however busy it is. Its diary rows ride
`world/body-diaries/<agent>/<sid>.jsonl` (execution-diary.py `_is_off_runner_session`),
the carrier stranded-claim-sweep already reads, so this lane reads the same evidence
through an injected `diary_reader(agent, sid, goal_id, since_iso)`: the sweep's own
`_holder_carrier_diary_probe`, so a row means one thing in both lanes. A row for the
goal newer than the later of claimed_at and now minus `threshold_minutes` keeps the
claim; the claim-time breadcrumb never counts (rb-9759). It is read only for a row the
carrier would let go, and a read that fails or finds nothing leaves the carrier's
verdict standing, which is the behaviour before this rung. Measured 2026-11-29 (bravo,
one fleet box): the seat's g-386-02 claim was released at 14:01:50 though the seat had written
diary rows for it at 11:59:53, 13:23:55 and 13:53:22.

Pure by design: `find_abandoned` takes plain data and an injected reader, so the
predicate can be tested without a daemon, a world, or a live fleet. Called
WITHOUT a reader, condition 5 is not evaluated (`carrier_checked` is False in the
report and every row's `carrier` is None): a caller that can release MUST pass one.

THE SECOND CLASS: THE ROW OUTLIVES ITS HOLDER (g-115-10920). Everything above is
blind to a claim that an in-flight row DOES account for: `find_abandoned` skips any
goal a row names, and a dead Body's `in_flight_bodies` row persists until someone
reaps it. body_row_reaper is owning-agent-only (a non-owner's write loses the shard
merge) and keeps a row whose sid still holds a claim; stranded-claim-sweep releases
only `claimed_by == its own agent`, and keeps a claim when the diary holds ANY
execution entry for that goal after the claim. So when the holder agent's reducer
is down, or the Body wrote one diary row for the goal before it died, nothing
releases the claim and nothing reports it. The selector cannot see it either:
`in-progress` is in its SKIP_STATUSES, so no
claim-expiry ladder ever evaluates a worker's `--start` claim. Measured 2026-09-25:
g-115-817 (a recurring inbox sweep, interval 1.19 h) sat claimed by a Body whose
carrier froze at 01:16:09; the inbox went unswept about 14.7 h and this lane read
abandoned=0, because it judged row presence, not carrier freshness.

`find_dead_holders` reports that class, and since claim take-back change 2
(2026-11-17) the lane's `--apply` releases the narrower subset it marks
`releasable`: the carrier is `stale`, the holder's own, read from the store of
record and at least the row reaper's DEFAULT_REAP_STALE_MINUTES old, on an
authoritative team-state read. The release also clears the row, or the goal stays
hidden by every agent's partner_held_ids. A stale carrier is also what a LIVE Body
with a broken heartbeat writer reads (check-team-state-before-silent rule 5), which
is why the bound is the reaper's and not the claim threshold, and why each release
re-reads the claim first and is announced so the holder can re-claim
(abandoned-claim-check.py). A claim is reported only when ALL hold:

  1. the claim records a `claimed_by_sid`, and the `in_flight_bodies` row of the
     claim's own agent under THAT sid names the goal. A row under another sid does
     not account for this holder. A reducer `in_flight` row naming the goal excludes
     it outright: a reducer carries no Body carrier, so its claim would read `absent`
     and every live reducer's claim would report dead,
  2. the claim is older than `threshold_minutes`, and
  3. the holder's carrier, read from the store of record, is positively not live
     (`stale`, `absent`, `closed`, `fresh-wrong`), judged by the same
     `_carrier_hold_reason` as condition 5. An unreadable carrier, a reader that
     raises, or a not-live verdict read from the local mirror reports nothing and is
     COUNTED in `dead_holder_unread`, so a blind scan cannot read as a clean one.
  4. the holder's diary carrier holds no row for the goal inside the window (the
     diary rung of condition 5). A holder that wrote one is alive and is not
     reported, like a `fresh-correct` one; it is COUNTED in `dead_holder_diary_live`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

DEFAULT_THRESHOLD_MINUTES = 180  # mirrors DEFAULT_REAP_STALE_MINUTES

TERMINAL_STATUSES = frozenset(
    {"completed", "skipped", "expired", "superseded", "decomposed"}
)

# THE STATUSES A LIVE CLAIM ACTUALLY SITS AT. This module shipped scanning
# `status == "in-progress"` ALONE, which is the shape the 2026-09-04 incident
# wore — and the fleet stopped producing it. Measured 2026-09-12 (zeta,
# uname -r 6.8.0-139-generic): `in-progress` is ZERO across all 3058 records
# (histogram pending 2657 / blocked 21 / completed 315 / skipped 65), while ten
# non-terminal goals carried `claimed_by` — six pending, four blocked, held by
# four different agents. So the lane scanned an empty set on every run of its
# life and said so honestly (`scanned=0 ... An empty scan is not a clean
# result`) while nothing acted on the warning. guard-1802 exactly: the audit's
# predicate was narrower than the creating gate's, because aspirations-claim.sh
# sets `claimed_by` and LEAVES the status at pending.
#
# `blocked` IS DELIBERATELY EXCLUDED, and that exclusion is the load-bearing
# half — widening to "any non-terminal" was measured first and is DANGEROUS
# (guard-2499: enumerate what NEWLY fires before shipping a widened predicate).
# All four blocked+claimed rows that day were held by LIVE partners (foxtrot x3,
# bravo; every agent's last_active inside six minutes) and all four cleared the
# 180m threshold, so the naive widening reported them RELEASABLE. A blocked
# goal's claim is the holder's deliberate state while its blocker is worked —
# there is no in-flight row because no Body is executing it, which is normal and
# not abandonment. The blocker/defer lanes own that population; releasing it
# here would strip a live holder's claim on work they are managing.
SCANNED_STATUSES = frozenset({"pending", "in-progress"})

# Condition 5 (). The verdict words are stranded-claim-sweep's
# `_body_carrier_verdict` vocabulary: it is the reader find_abandoned is handed.
CARRIER_LIVE = "fresh-correct"
# Verdicts that POSITIVELY say the holder is not running: the carrier is old, was
# never written, belongs to a Body that closed, or was written by another session.
CARRIER_NOT_LIVE = frozenset({"stale", "absent", "closed", "fresh-wrong"})
# `read_via` values that are NOT the store of record. A not-live verdict read
# there proves nothing (guard-980): the mirror lags, and a lagging mirror shows an
# old carrier for a Body that is beating right now. A LIVE verdict from the same
# reads still keeps the claim - fresh evidence is evidence of life wherever it came from.
_NON_AUTHORITATIVE_READS = frozenset({"fallback-local", "systemexit"})

# The dead-holder release (claim take-back change 2) clears the holder's row, so it
# takes the row reaper's bound for deleting a row, not the claim threshold: the SSOT
# lives in body_row_reaper (rb-11888: clear a dead holder's row only when its
# carrier is more than 180 minutes stale).
try:
    from body_row_reaper import DEFAULT_REAP_STALE_MINUTES as DEFAULT_REAP_MINUTES
except Exception:  # noqa: BLE001 — a missing sibling must not break the report
    DEFAULT_REAP_MINUTES = 180.0


def _parse_ts(value: Any) -> datetime | None:
    """Parse a naive ISO stamp. Returns None on anything unparseable.

    Naive by fleet convention (CLAUDE.md: no zone suffix, UTC wall time on every
    box). A `Z` or offset suffix is tolerated rather than rejected, because a
    stamp we cannot read must degrade to "age unknown" — which blocks release —
    never to a crash that takes the whole sweep down.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=None)


def _age_minutes(stamp: Any, now: datetime) -> float | None:
    parsed = _parse_ts(stamp)
    if parsed is None:
        return None
    return (now - parsed).total_seconds() / 60.0


def held_goal_ids(team_state: dict | None) -> dict[str, list[str]]:
    """Map goal_id -> the in-flight rows naming it, across BOTH shapes.

    Returns a mapping rather than a set so a caller can say WHO holds a goal —
    a report that says "held" without naming the holder cannot be acted on.
    """
    held: dict[str, list[str]] = {}
    if not isinstance(team_state, dict):
        return held
    for agent, status in (team_state.get("agent_status") or {}).items():
        if not isinstance(status, dict):
            continue
        # Shape 1: reducer-owned single row.
        flight = status.get("in_flight")
        if isinstance(flight, dict) and flight.get("goal_id"):
            held.setdefault(str(flight["goal_id"]), []).append(f"{agent}:in_flight")
        # Shape 2: per-Body rows, keyed by sid. The half a single-shape read misses.
        bodies = status.get("in_flight_bodies")
        if isinstance(bodies, dict):
            for sid, row in bodies.items():
                if isinstance(row, dict) and row.get("goal_id"):
                    held.setdefault(str(row["goal_id"]), []).append(
                        f"{agent}:body:{str(sid)[:8]}"
                    )
    return held


def _holder_carrier(reader: Any, memo: dict, agent: str, sid: str) -> dict:
    """The holder's carrier verdict, read once per (agent, sid) per run.

    A reader that raises is an UNREADABLE carrier, never a crash: this runs inside
    a scan whose other rows still have to be reported. SystemExit is caught too,
    because the sweep's own reader signals some malformed bodies that way.
    """
    key = (agent, sid)
    if key not in memo:
        try:
            verdict, evidence = reader(agent, sid)
            evidence = evidence if isinstance(evidence, dict) else {}
        except (Exception, SystemExit) as exc:  # noqa: BLE001
            verdict = "unreadable"
            evidence = {"error": f"{type(exc).__name__}: {exc}"[:120]}
        memo[key] = {
            "verdict": str(verdict),
            "age_minutes": evidence.get("carrier_age_minutes"),
            "host": evidence.get("carrier_host"),
            "read_via": evidence.get("read_via"),
            "error": evidence.get("error"),
            # Set when ANOTHER session wrote this sid's carrier (guard-358): the
            # reading then says nothing about the holder. Kept for the dead-holder
            # release rule, which must not act on someone else's carrier.
            "writer_sid": evidence.get("carrier_sid"),
            # : set only when the live verdict rests on a recorded provider reset.
            "blocked_until": (evidence.get("carrier_blocked_until")
                              if evidence.get("held_by_block") else None),
        }
    return dict(memo[key])  # a copy: the caller's row must not alias the cache


def _carrier_hold_reason(carrier: dict, sid: str) -> str | None:
    """Why the holder's carrier forbids a release, or None when it permits one."""
    verdict = carrier["verdict"]
    if verdict == CARRIER_LIVE:
        age = carrier.get("age_minutes")
        how_old = "of unknown age" if age is None else f"{age:.0f}m old"
        where = f" on {carrier['host']}" if carrier.get("host") else ""
        waiting = (f", and it records a provider usage-limit block until "
                   f"{carrier['blocked_until']}" if carrier.get("blocked_until") else "")
        return (f"holder session {sid[:8]} is live: its body-heartbeat carrier "
                f"is {how_old}{where}{waiting}")
    if verdict in CARRIER_NOT_LIVE:
        if carrier.get("read_via") in _NON_AUTHORITATIVE_READS:
            return (f"holder carrier read '{verdict}' from the local mirror, not "
                    "the store of record - a lagging mirror is not proof the "
                    "holder is gone")
        return None
    detail = f": {carrier['error']}" if carrier.get("error") else ""
    return (f"holder carrier UNREADABLE ({verdict}{detail}) - liveness unknown, "
            "not releasing")


def _holder_diary(reader: Any, goal: dict, agent: str, sid: str, now: datetime,
                  window_minutes: float) -> dict:
    """The holder's own diary-carrier evidence for this goal (THE DIARY RUNG).

    Bounded as stranded-claim-sweep bounds its rung: only a row newer than the
    later of claimed_at and now minus `window_minutes` counts, so one row buys one
    window and a dead holder's old rows keep nothing. A reader that raises, or
    answers anything but a dict, found nothing; the carrier verdict then stands.
    """
    claimed = _parse_ts(goal.get("claimed_at") or goal.get("started"))
    floor = now - timedelta(minutes=window_minutes)
    since = (max(claimed, floor) if claimed else floor).isoformat(timespec="seconds")
    try:
        answer = reader(agent, sid, str(goal.get("id") or ""), since)
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        answer = {"provenance": "error", "error": f"{type(exc).__name__}: {exc}"[:120]}
    if not isinstance(answer, dict):
        answer = {"provenance": "error", "error": "the diary reader answered no dict"}
    return {"hit": answer.get("hit") is True, "row_ts": answer.get("row_ts"),
            "provenance": answer.get("provenance"), "since": since,
            "error": answer.get("error")}


def find_abandoned(
    goals: Iterable[dict],
    team_state: dict | None,
    now: datetime,
    threshold_minutes: float = DEFAULT_THRESHOLD_MINUTES,
    authoritative: bool = True,
    carrier_reader: Any = None,
    diary_reader: Any = None,
) -> dict:
    """Report claims no live in-flight row accounts for.

    The return carries the POPULATION alongside the finding count, so a small
    number is never mistaken for a small queue (guard-3830) and a zero can be
    told apart from a scan that saw nothing.

    `carrier_reader(agent, sid) -> (verdict, evidence)` feeds keep-safe condition
    5 (module docstring). It is called only for a row that conditions 1-4 would
    release, once per holder, and only when the claim records a `claimed_by_sid`.
    `diary_reader(agent, sid, goal_id, since_iso) -> dict` is that condition's
    diary rung, read only for a row the carrier would let go.
    """
    held = held_goal_ids(team_state)
    scanned = 0
    claimed_open = 0
    rows: list[dict] = []
    carrier_memo: dict = {}
    carrier_held = 0
    diary_held = 0

    for goal in goals:
        if not isinstance(goal, dict):
            continue
        scanned += 1
        if goal.get("status") not in SCANNED_STATUSES:
            continue
        claimed_by = goal.get("claimed_by")
        if not claimed_by:
            continue
        claimed_open += 1
        goal_id = str(goal.get("id") or "")
        if goal_id in held:
            continue  # a live row accounts for it — not abandoned

        age = _age_minutes(goal.get("claimed_at") or goal.get("started"), now)
        # Every release condition, evaluated explicitly so the row shows WHY it
        # is or is not releasable. An unknown age blocks release: we cannot
        # prove the claim is older than the claim-to-row race window.
        old_enough = age is not None and age >= threshold_minutes
        non_terminal = goal.get("status") not in TERMINAL_STATUSES
        releasable = bool(old_enough and non_terminal and authoritative)

        reasons = []
        if not old_enough:
            reasons.append(
                "claim younger than threshold"
                if age is not None
                else "claimed_at unparseable — age unknown"
            )
        if not non_terminal:
            reasons.append("goal is terminal")
        if not authoritative:
            reasons.append("team-state read was NOT authoritative")

        # Condition 5 - only for a row 1-4 would release, so a held row costs no read.
        carrier = None
        diary = None
        if releasable and carrier_reader is not None:
            holder_sid = str(goal.get("claimed_by_sid") or "").strip()
            if not holder_sid:
                carrier = {"verdict": "no-sid", "age_minutes": None, "host": None,
                           "read_via": None, "error": None}
            else:
                carrier = _holder_carrier(
                    carrier_reader, carrier_memo, str(claimed_by), holder_sid)
                why = _carrier_hold_reason(carrier, holder_sid)
                if why:
                    releasable = False
                    reasons.append(why)
                    carrier_held += 1
                elif diary_reader is not None:
                    diary = _holder_diary(diary_reader, goal, str(claimed_by),
                                          holder_sid, now, threshold_minutes)
                    if diary["hit"]:
                        releasable = False
                        reasons.append(
                            f"holder session {holder_sid[:8]} is live: its diary "
                            f"carrier holds a row for {goal_id} at {diary['row_ts']} "
                            f"({diary['provenance']} read), inside the "
                            f"{threshold_minutes:.0f}m window")
                        diary_held += 1

        rows.append(
            {
                "goal_id": goal_id,
                "claimed_by": claimed_by,
                "claimed_by_sid": goal.get("claimed_by_sid"),
                "claimed_at": goal.get("claimed_at") or goal.get("started"),
                "age_minutes": None if age is None else round(age, 1),
                "title": str(goal.get("title") or "")[:100],
                "aspiration_id": goal.get("aspiration_id"),
                "releasable": releasable,
                "hold_reasons": reasons,
                "carrier": carrier,
                "holder_diary_carrier": diary,
            }
        )

    rows.sort(key=lambda r: (r["age_minutes"] is None, -(r["age_minutes"] or 0)))
    return {
        "scanned_goals": scanned,
        "claimed_open": claimed_open,
        "in_flight_rows": sum(len(v) for v in held.values()),
        "held_goal_ids": sorted(held),
        "abandoned_count": len(rows),
        "releasable_count": sum(1 for r in rows if r["releasable"]),
        "threshold_minutes": threshold_minutes,
        "authoritative": authoritative,
        "carrier_checked": carrier_reader is not None,
        "carrier_reads": len(carrier_memo),
        "carrier_held": carrier_held,
        "diary_held": diary_held,
        "abandoned": rows,
    }


def _dead_holder_release_blockers(carrier: dict, authoritative: bool,
                                  reap_minutes: float) -> list[str]:
    """Why a reported dead holder's claim may NOT be released, or [] when it may.

    Stricter than reporting: the release also deletes the holder's row, so it
    takes the row reaper's rule (rb-11888). Only a `stale` carrier the holder
    wrote itself, read from the store of record, at least `reap_minutes` old,
    on an authoritative team-state read. `absent` may be a carrier that never
    synced, `closed` and `fresh-wrong` are kept by the reaper too: all three
    stay leads for a reader.
    """
    reasons = []
    if not authoritative:
        reasons.append("team-state read was NOT authoritative")
    verdict = carrier.get("verdict")
    if verdict != "stale":
        reasons.append(f"carrier '{verdict}' is report-only: only a stale carrier "
                       "licenses deleting the holder's row")
    elif carrier.get("writer_sid"):
        reasons.append(f"the stale carrier was written by session "
                       f"{str(carrier['writer_sid'])[:6]}, not the holder (guard-358)")
    elif carrier.get("read_via") != "authoritative":
        reasons.append(f"the stale carrier was read via {carrier.get('read_via')!r}, "
                       "not the store of record")
    age = carrier.get("age_minutes")
    if verdict == "stale" and (age is None or age < reap_minutes):
        how_old = "of unknown age" if age is None else f"{age:.0f}m old"
        reasons.append(f"carrier {how_old}, under the {reap_minutes:.0f}m row-reap "
                       "bound")
    return reasons


def find_dead_holders(
    goals: Iterable[dict],
    team_state: dict | None,
    now: datetime,
    threshold_minutes: float = DEFAULT_THRESHOLD_MINUTES,
    carrier_reader: Any = None,
    authoritative: bool = False,
    reap_minutes: float | None = None,
    diary_reader: Any = None,
) -> dict:
    """Report claims whose per-Body in-flight row outlives a holder that is gone.

    The class `find_abandoned` cannot see (module docstring, THE SECOND CLASS).
    Each row says whether the lane may release it (`releasable`, with
    `hold_reasons`): see `_dead_holder_release_blockers`. `authoritative`
    defaults False, so a caller that does not vouch for its team-state read
    releases nothing.

    `carrier_reader(agent, sid) -> (verdict, evidence)` is the same injected reader
    `find_abandoned` takes. WITHOUT one nothing is evaluated: a dead holder cannot be
    told from a live one on the row alone, so `dead_holder_examined` stays 0.

    The return carries the POPULATION beside the finding count (guard-3830):
    `dead_holder_examined` is the claims that met the row and age conditions and so
    had a carrier read; `dead_holder_unread` is the ones whose carrier could not be
    judged from the store of record (silent, but counted). `diary_reader` is
    find_abandoned's diary rung: a holder whose diary carrier holds a row for the
    goal inside the window is alive, never reported, and counted in
    `dead_holder_diary_live`.
    """
    reap = float(DEFAULT_REAP_MINUTES if reap_minutes is None else reap_minutes)
    reducer_held: set[str] = set()
    body_rows: dict[tuple[str, str], str] = {}
    if isinstance(team_state, dict):
        for agent, status in (team_state.get("agent_status") or {}).items():
            if not isinstance(status, dict):
                continue
            flight = status.get("in_flight")
            if isinstance(flight, dict) and flight.get("goal_id"):
                reducer_held.add(str(flight["goal_id"]))
            bodies = status.get("in_flight_bodies")
            if isinstance(bodies, dict):
                for sid, row in bodies.items():
                    if isinstance(row, dict) and row.get("goal_id"):
                        body_rows[(str(agent), str(sid))] = str(row["goal_id"])

    carrier_memo: dict = {}
    examined = 0
    unread = 0
    diary_live = 0
    rows: list[dict] = []
    for goal in goals:
        if not isinstance(goal, dict) or goal.get("status") not in SCANNED_STATUSES:
            continue
        claimed_by = goal.get("claimed_by")
        holder_sid = str(goal.get("claimed_by_sid") or "").strip()
        goal_id = str(goal.get("id") or "")
        if not (claimed_by and holder_sid and goal_id) or goal_id in reducer_held:
            continue
        if body_rows.get((str(claimed_by), holder_sid)) != goal_id:
            continue  # no row of THIS holder names it: find_abandoned's class, or none
        age = _age_minutes(goal.get("claimed_at") or goal.get("started"), now)
        if age is None or age < threshold_minutes or carrier_reader is None:
            continue
        examined += 1
        carrier = _holder_carrier(carrier_reader, carrier_memo, str(claimed_by), holder_sid)
        if carrier["verdict"] == CARRIER_LIVE:
            continue  # a live Body holding its goal: the ordinary case, never reported
        if _carrier_hold_reason(carrier, holder_sid) is not None:
            unread += 1
            continue
        diary = None
        if diary_reader is not None:
            diary = _holder_diary(diary_reader, goal, str(claimed_by), holder_sid, now,
                                  threshold_minutes)
            if diary["hit"]:
                diary_live += 1
                continue  # it wrote a row for this goal inside the window: alive
        reasons = _dead_holder_release_blockers(carrier, authoritative, reap)
        rows.append(
            {
                "goal_id": goal_id,
                "claimed_by": claimed_by,
                "claimed_by_sid": holder_sid,
                "claimed_at": goal.get("claimed_at") or goal.get("started"),
                "age_minutes": round(age, 1),
                "title": str(goal.get("title") or "")[:100],
                "aspiration_id": goal.get("aspiration_id"),
                "carrier": carrier,
                "holder_diary_carrier": diary,
                "releasable": not reasons,
                "hold_reasons": reasons,
            }
        )

    rows.sort(key=lambda r: -r["age_minutes"])
    return {
        "dead_holder_count": len(rows),
        "dead_holder_examined": examined,
        "dead_holder_unread": unread,
        "dead_holder_diary_live": diary_live,
        "dead_holder_releasable": sum(1 for r in rows if r["releasable"]),
        "reap_minutes": reap,
        "dead_holders": rows,
    }
