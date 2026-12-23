#!/usr/bin/env python3
"""pace_forecast: should THIS session take a HIGH goal, or leave it to faster ones? ()

THE PROBLEM, MEASURED 2026-10-07 over the world queue's completed goals since 2026-09-30, first
claim to close: zakcode Body workers took a median 21.7 h per goal (25 closes) and Claude Code
worker sessions 1.2 h (74 closes). Every Body walks the same ranking, so a slow Body that claims
an urgent goal holds it for about a day while a faster one would have reached it and closed it
within hours. That morning one zakcode Body had gone 30 h without a close.

THE RULE. Before a session claims a HIGH goal it compares two finish times:

    fast path = k / R + P_fast          own path = P_own

  k       the goal's place among the rows a worker may take, in the scorer's order (1 = next)
  R       goals per hour CLOSED over the last P_own hours that the faster sessions live NOW
          ran, counting only goals a worker may take (the goal is marked for a worker, or a
          worker closed it), each close credited to the session that ran the goal
  P_fast  the slowest of those faster harnesses' median hours per goal, so the fast path is
          never flattered
  P_own   the median hours per goal of this session's own harness

It yields the goal when the fast path finishes first and takes it otherwise. It also takes it
when any input is missing: its own harness unknown, a pace measured from fewer than
MIN_PACE_SAMPLES closes that began and ended in the last PACE_WINDOW_HOURS, no faster session
live, or none of their closes inside the window. That is how every Body behaved before this
module, so a blind input can only restore the old behaviour, never strand a goal. Every input is
measured and recomputed at each walk: there is no flag, no timeout and nothing to tune by hand.

ONE RULE FOR EVERY BODY (g-375-157). The rule never asks the deciding session's role or a
harness's name: its inputs are each harness's pace, measured on worker closes, and the sessions
live now. So a Claude Code Body and a zakcode Body run the same code, and whichever harness
measures faster is the one deferred to. Two walks call it, and both write the select census
whose pace-yield sanction the claim gate reads:
  - a worker's select-walk (worker_execute.py), which drops reducer-only rows before its cut;
  - the reducer's pick, which pipes goal-selector.sh through `walk` below. It keeps the rows only
    it can take and never forecasts one, because no faster worker could take it, and it
    forecasts a HIGH row only when the goal is marked for a worker: most goals carry no mark,
    and leaving unmarked reducer-only work to the workers would leave it to nobody.
    That pick asks for `walk --top N`: the same forecast and census, but stdout shows only the
    first N rows kept, compact (brief_rows), with a count of the whole kept list on stderr.
    `rows --ids A,B` then says which of those goals the walk kept, shown or not.
    `walk --top N --partner-filter` also runs `partner-held-goals.sh filter --from-walk` on the
    rows shown and prints its verdict on stderr (partner_filter_line), stdout unchanged.
    The all-blocked handler's queue re-checks run the same pipe, so a queue that holds only
    yields reads as all-blocked there too (all_yielded_report). A session's first action, which
    the session before it took from a bare selector run (aspirations-consolidate), is not
    walked.
Neither walk is inside goal-selector, which stays role-blind.

WHY R COUNTS ONLY SESSIONS LIVE NOW (g-375-157). The first version armed on any live faster Body
but counted every faster worker close in the window. On 2026-10-07 seven Claude Code worker
sessions stopped between 03:59 and 04:13Z while the Claude Code reducer stayed up: the live test
would have passed on the reducer while R kept counting the stopped workers' closes, for up to
P_own hours. Crediting each close to a session live now makes the two count one population, and a
stopped session's closes stop counting once it stops being live (the live-set bias below says
when that is).

WHY A CLOSE COUNTS FOR THE SESSION THAT RAN IT. A close is credited to `executed_by_sid`, which
every claim rewrites, not to the session that closed it. Measured over the week before
2026-10-07T06:19Z: 88 of 89 worker closes were made by the session that had run the goal, but 30
of the 103 other closes that name a closing session closed work another session ran, 16 of them
in sweeps of closes under two minutes apart. Credited to the closer, a live reducer's sweep would
raise R by every goal it swept. Credited to the session that ran it, a swept goal counts for that
session while it is live, and a goal no session ran counts for none.

WHY R COUNTS ONLY GOALS A WORKER MAY TAKE. k counts places among the rows a worker may take, so R
must be the rate at which those places are used up. Reducer-only work uses none of them, and with
workers live, reducer_selection_policy hoists reducer-only goals to the reducer's top slot. Most
goals carry neither a skill nor a role (about 98%, worker_execute), so which role may take them
is unknown. A goal counts when it is marked for a worker, meaning worker_execute judges it
eligible (a worker role, or a skill a worker may run, with nothing contradicting it), or when a
worker closed it; a reducer's or a sweep's close of an unmarked goal counts for nobody. So a
live reducer's own closes count only for goals marked for a worker, and an unknown lowers R.
Counting every goal that is not reducer-only instead would have credited the sessions that
closed goals with no worker role in the 21.7 h before 2026-10-07T04:13Z with 31 closes; this
rule credits them none, and the workers' 36 closes count under both.

WHY R IS COUNTED, NOT MODELLED. The first draft modelled R as live Bodies divided by median hours
per goal. Measured 2026-10-07T05:25Z that gave 11 / 1.19 = 9.2 goals an hour for the Claude Code
workers, who had in fact closed 33 worker goals in the previous 21.7 h, 1.5 an hour, from 7
distinct closers. A worker's median goal takes 1.2 h, but reviews, parks, released claims and
selection sit between its closes, so it closes one about every 5 h. The model would have left
every HIGH goal in the first ~190 places to workers that reach about 31 places in that time. The
window is P_own because that is the question being asked: what will the faster sessions have
finished by the time this one would finish?

WORKED EXAMPLE, those 05:25Z numbers. R = 33 / 21.7 = 1.52 an hour, so a zakcode Body (P_own
21.7 h) leaves a HIGH goal to the Claude Code workers (P_fast 1.2 h) at places 1 to 31, where
k / 1.52 + 1.2 < 21.7, and takes one at place 32 or deeper. With no faster session live, or none
of their closes inside the window, every Body takes.

WHY A CLOSE SETS A PACE ONLY INSIDE THE LAST PACE_WINDOW_HOURS (g-375-182). Measured 2026-10-13,
the 24 minutes after the g-375-152 census window opened (02:04:07 to 02:28:19): all 8 armed walks
by Claude Code sessions read their own pace as 87.565 h against 9.706 h for zakcode, and left 22
to 25 HIGH rows per walk to zakcode Bodies, the opposite of the order measured over the same days
(claude-code median 0.99 h over 37 closes, zakcode 12.27 h over 6). The firing logged the basis
and not the sample, and the queue evicts a closed goal 3 days after it closes, so the closes
behind 87.565 are gone and the cause was never read. The arithmetic does settle one thing: a
median over 5 or more closes reads 87.565 h only when more than half of them ran at least that
long from first claim to close, and a close that long began more than 72 h before it ended. So a
close counts only when it began and ended inside the last PACE_WINDOW_HOURS, which bounds any
reading to that window and drops the closes the `started` stamp describes worst. The window is
72 h because that is the longest the queue can answer. MIN_PACE_SAMPLES stays 5: zakcode closed
only 6 in those three days, and a larger minimum would disarm the harness the forecast exists to
serve. Every basis, armed or not, now logs `samples`: per harness the n, min, median and max of
the whole sample and its most recent PACE_LOG_GOALS closes by goal id and hours.

MEDIUM and LOW goals are never forecast. Pace is keyed on the HARNESS, from the close stamp
`completed_by_harness` and the carrier field `harness` (both resolved by _runtime.sh
rt_judge_provenance). Every walk that forecasts a HIGH row logs one gate-firings row (GATE_ID)
carrying the basis and each decision's k and finish times, so a reader can recompute it, and
the row's caller names the walk.

WHAT THE INPUTS MEASURE, and their known biases:
  - A pace runs from `started`, the goal's FIRST claim, to `completed_at`, and only a close whose
    first claim and close both fall in the last PACE_WINDOW_HOURS is a sample. A goal released and
    re-claimed carries its whole history into the closer's harness: the median, not the mean,
    shrugs off a minority of those and the window bounds what a majority can read. Neither sees a
    goal first claimed inside the window by one harness and finished by another, which still
    reads as one long run for its closer. A closed goal keeps no stamp of its LAST claim (the
    terminal transition clears claimed_at), so the record holds no per-run start to measure from.
  - Only WORKER closes stamped with a harness set a pace. iteration-close do_verify writes both
    stamps (`completed_by_role` and `completed_by_harness`) once per close of the goal the worker
    ran, so a sweep that closes many goals through another path sets no pace (the batch drain of
    guard-4237). Over the 33 closes above the busiest hour held 6 against a typical 2.5. The
    reducer's closes carry neither stamp, because BODY_ROLE is unset on the reducer, so a
    reducer's own pace is its harness's worker pace. The goals marked for a worker that it ran
    still count toward R, which reads the harness from the live session's carrier, not from the
    close.
  - R counts closes, not starts, from the world queue's live and archive records; agent-queue
    closes are not read. It lags a faster fleet that is growing, it loses a faster Body's earlier
    closes when the Body restarts under a new sid, it drops a close of a goal no session ran (no
    executed_by_sid), and it drops a close no worker made of a goal not marked for a worker.
    Each of these lowers R, which can only make this session take more. One raises it: a claim
    rewrites executed_by_sid, so a session that re-claims a goal another session ran and then
    closes it is credited with it. Only a worker's close or a goal marked for a worker counts
    at all, which bounds it.
  - The live set reads each Body's heartbeat carrier as body_hold.evaluate_carrier judges it, so
    a Body that died less than CARRIER_FRESH_MINUTES ago still counts as live for that long (a
    Body blocked on a provider usage limit counts as live until the reset it recorded, plus that).
  - Only Bodies of the SAME agent count: they walk the same queue. A faster Body of another agent
    may not be allowed the goal, and leaving it out can only make this session take more, the old
    behaviour. What a Body may take can still differ by box, which is the next bullet.
  - NOT MODELLED: a HIGH goal that only the slower class can do. Two kinds are known: a goal
    whose requires_capability only this box meets, which the faster Bodies' selectors never rank
    (goal-selector collect_candidates), and reducer-only work that no field marks, which a worker
    releases unmarked. The faster sessions pass it by, R stays high, and a slower worker keeps
    leaving it to them. The second kind still reaches the reducer, which never leaves an
    unmarked goal to the workers; the first can wait walk after walk. Its signature in the log
    is the same goal_id yielded at a small k walk after walk (g-375-159).
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE / "gates"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
# Every other import is lazy, so the reducer's `walk` starts on the standard library alone and
# a module that will not import costs the forecast, inside walk_main's guard, never the pick.

HIGH = "HIGH"
WORKER_ROLE = "worker"
# A median over fewer closes is one goal's accident, not a pace.
MIN_PACE_SAMPLES = 5
# A close sets a pace only when its first claim AND its close fall inside the last
# PACE_WINDOW_HOURS (, the docstring says why). 72 h is the longest window the queue can
# answer: it evicts a closed goal after aspirations_eviction.age_days (3), and a test pins the
# window to that age so a shorter retention cannot silently shorten the sample.
PACE_WINDOW_HOURS = 72
# How many of a harness's most recent in-window closes the logged basis names by goal id.
PACE_LOG_GOALS = 40
# The id in core/config/gates.yaml this module's gate-firings rows carry.
GATE_ID = "pace-forecast"
# The firing's decision per path, named by its effect on the walk (guard-1743): a yield
# withholds rows from this worker, an armed walk with no yield passed every HIGH row, a disarmed
# forecast never fired, and a failed measurement let the walk proceed unchecked.
DECISION_BY_PATH = {"yielded": "block", "all_taken": "pass", "disarmed": "noop",
                    "measure_failed": "fail_open"}
_BASIS_LOGGED = ("own_harness", "own_pace_hours", "window_hours", "rate_per_hour",
                 "fast_pace_hours", "faster", "armed", "reason", "samples", "carriers_read_via",
                 "error")
# The selector's full rows carry a goal's priority only as raw["priority"], the number
# goal-selector's PRIORITY_MAP gives it (pinned equal by a test); its brief rows name it.
_RAW_PRIORITY_NAMES = {3: "HIGH", 2: "MEDIUM", 1: "LOW"}
# How many kept rows the reducer's census lists for the claim gate. The reducer reads about a
# dozen full rows (its tool output keeps 30,000 chars), and a deeper claim names its own code.
CENSUS_ROWS = 40
# The caller the reducer's walk logs under; a worker's select-walk logs under its own name.
WALK_CALLER = "pace_forecast.py walk"
# The reason the walk's all-blocked report gives each row, beside goal-selector's own reasons.
YIELD_REASON = "pace_yield"


def _stamp(value):
    """A goal or carrier timestamp as a naive UTC datetime, or None.

    Goal timestamps are naive UTC (TZ=UTC fleet-wide). An offset-carrying value is
    converted, never compared aware against naive, which raises.
    """
    text = str(value or "").strip()
    if text.endswith(("Z", "z")):
        text = text[:-1]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _jsonl(path: Path):
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _completed_goals(world_dir: Path):
    """Completed goals from the world queue's live AND archive records.

    The archive is read because a completed goal leaves the live file when its aspiration is
    archived (worker-artifact-rate.py, guard-676): without it a harness that closes rarely
    would lose its pace exactly when it is slowest. A goal in both is counted once and the live
    record wins, since archival is a move.
    """
    seen = set()
    for name in ("aspirations.jsonl", "aspirations-archive.jsonl"):
        for rec in _jsonl(Path(world_dir) / name):
            for goal in rec.get("goals") or []:
                if not isinstance(goal, dict) or goal.get("status") != "completed":
                    continue
                gid = str(goal.get("id") or goal.get("goal_id") or "")
                if gid and gid in seen:
                    continue
                if gid:
                    seen.add(gid)
                yield goal


def _worker_word(row: dict) -> str:
    """worker_execute's one-word verdict on `row` ("eligible", "undetermined" or
    "reducer-only"), as a worker on ANOTHER box sees it.

    It is the judgement a worker's select-walk makes, not a second copy of it (guard-2783), with
    the claim probe answering "not held": an agent-queue goal is open only to the box holding
    that agent's runner claim, and the faster workers this decision defers to are elsewhere.
    """
    import worker_execute  # lazy: worker_execute imports this module lazily in turn
    verdict = worker_execute.goal_eligibility(
        row.get("skill"), row.get("executable_by_role"), source=row.get("source"),
        claim_probe=lambda _agent: (False, "pace forecast: judged as a worker on another box"))
    return worker_execute._verdict_word(verdict)


def read_closes(world_dir: Path, sids=()) -> tuple:
    """(pace closes, session closes) from one pass over the world queue's closes.

    pace closes: {harness: [(started or None, completed_at, goal id), ...]} over the WORKER
    closes stamped with a harness, the input harness_paces turns into medians.
    session closes: {sid: [completed_at, ...]} over the closes of goals a worker may take, each
    credited to the session that RAN the goal (executed_by_sid, rewritten at every claim)
    whoever closed it. A goal a worker may take is one marked for a worker, or one a worker
    closed: most goals carry neither a skill nor a role, and a reducer's or a sweep's close of
    such a goal says nothing about it, so it counts for nobody. That is R's input, and `sids` is
    the live set, so nothing else is judged.

    Both stamps are naive UTC on the closer's own clock (guard-2613): completed_at is written by
    the status change to completed that do_verify makes at the close itself, not by a later
    sweep, so a trailing window over it counts closes when they happened.
    """
    closes, by_session = {}, {}
    wanted = {str(s) for s in sids or () if s}
    for goal in _completed_goals(world_dir):
        end = _stamp(goal.get("completed_at"))
        if end is None:
            continue
        harness = str(goal.get("completed_by_harness") or "")
        if goal.get("completed_by_role") == WORKER_ROLE and harness:
            gid = str(goal.get("id") or goal.get("goal_id") or "")
            closes.setdefault(harness, []).append((_stamp(goal.get("started")), end, gid))
        sid = str(goal.get("executed_by_sid") or "")
        if sid not in wanted:
            continue
        word = _worker_word({"skill": goal.get("skill"), "source": "world",
                             "executable_by_role": goal.get("executable_by_role")})
        # An unknown must lower R, never raise it: an unmarked goal counts only as a worker's close.
        if word == "eligible" or (word == "undetermined"
                                  and goal.get("completed_by_role") == WORKER_ROLE):
            by_session.setdefault(sid, []).append(end)
    return closes, by_session


def harness_paces(closes: dict, now: datetime) -> dict:
    """{harness: {"median_hours", "n", "min_hours", "max_hours", "goals"}}, first claim to close,
    over the closes that began AND ended inside the last PACE_WINDOW_HOURS before `now`.

    A close with no first-claim stamp, one not before its close, or one whose first claim
    precedes the window has no duration here: it still counts as throughput in `basis`, but sets
    no pace. n, min, median and max cover that whole sample. `goals` names the PACE_LOG_GOALS most
    recent closes in it as [goal id, hours], oldest first, so a reading that looks wrong can be
    recomputed after the queue has evicted the closes behind it (g-375-182).
    """
    since = now - timedelta(hours=PACE_WINDOW_HOURS)
    out = {}
    for harness, triples in sorted(closes.items()):
        runs = sorted(((end, (end - start).total_seconds() / 3600.0, gid)
                       for start, end, gid in triples
                       if start is not None and end > start and start >= since),
                      key=lambda run: run[0])
        if runs:
            hours = [h for _end, h, _gid in runs]
            out[harness] = {"median_hours": round(statistics.median(hours), 3), "n": len(hours),
                            "min_hours": round(min(hours), 3), "max_hours": round(max(hours), 3),
                            "goals": [[gid, round(h, 2)] for _end, h, gid in runs[-PACE_LOG_GOALS:]]}
    return out


def live_sessions(carrier_rows, agent: str, now: datetime) -> dict:
    """{harness: [sid, ...]}: the live, active Bodies of `agent` by the harness each publishes,
    from worker_stall.enumerate_carriers rows.

    A Body counts when its carrier is live by body_hold's own test and its state is `active`:
    a parked Body takes nothing until it resumes, and a session with no Body manifest (an
    interactive one) publishes an empty state. Workers and the reducer count alike, and R then
    counts each one's own closes.
    """
    from body_hold import evaluate_carrier  # lazy: see the note on the imports
    live = {}
    for row in carrier_rows or ():
        doc = row.get("doc") if isinstance(row, dict) else None
        if not isinstance(doc, dict) or row.get("agent") != agent:
            continue
        sid, harness = str(row.get("sid") or ""), str(doc.get("harness") or "")
        if not sid or not harness or doc.get("body_state") != "active":
            continue
        if evaluate_carrier(doc, sid=sid, now=now)["live"]:
            live.setdefault(harness, set()).add(sid)
    return {harness: sorted(sids) for harness, sids in sorted(live.items())}


def own_harness(carrier_rows, sid: str) -> str:
    """The harness this session's own carrier publishes, or "" when it publishes none."""
    for row in carrier_rows or ():
        if isinstance(row, dict) and sid and row.get("sid") == sid:
            doc = row.get("doc")
            return str(doc.get("harness") or "") if isinstance(doc, dict) else ""
    return ""


def _measured(paces: dict, harness: str):
    pace = (paces or {}).get(harness) or {}
    if int(pace.get("n") or 0) < MIN_PACE_SAMPLES:
        return None
    median = pace.get("median_hours")
    return float(median) if isinstance(median, (int, float)) and median > 0 else None


def basis(own: str, closes: dict, live: dict, session_closes: dict, now: datetime) -> dict:
    """What every HIGH pick in one walk shares.

    `closes` sets the paces (read_closes' first half), `live` is live_sessions' map, and
    `session_closes` is read_closes' second half for those sessions. The forecast is ARMED only
    when this session's harness and pace are known, at least one faster harness has a measured
    pace and a live session, and those live sessions closed at least one goal a worker may take
    in the last P_own hours. `reason` names what disarmed it.
    """
    paces = harness_paces(closes or {}, now)
    own_pace = _measured(paces, own) if own else None
    # `samples` is what every pace above was measured from, logged whether or not the forecast
    # armed, so a reading that looks wrong can be recomputed ().
    out = {"own_harness": own or None, "own_pace_hours": own_pace, "window_hours": own_pace,
           "faster": {}, "rate_per_hour": None, "fast_pace_hours": None, "armed": False,
           "samples": paces}
    if not own:
        return dict(out, reason="this session's harness is unknown")
    if own_pace is None:
        return dict(out, reason=(f"the {own} pace has fewer than {MIN_PACE_SAMPLES} worker closes "
                                 f"that began and ended in the last {PACE_WINDOW_HOURS} h"))
    since = now - timedelta(hours=own_pace)
    faster = {}
    for harness, sids in sorted((live or {}).items()):
        pace = _measured(paces, harness)
        if harness != own and sids and pace is not None and pace < own_pace:
            # Only the closes of sessions live NOW: the live test and R count one population.
            closed = sum(1 for sid in sids for end in (session_closes or {}).get(sid, ())
                         if end >= since)
            faster[harness] = {"live": len(sids), "pace_hours": pace, "closed_in_window": closed}
    if not faster:
        return dict(out, reason="no live session is measured faster")
    closed = sum(f["closed_in_window"] for f in faster.values())
    if not closed:
        return dict(out, faster=faster,
                    reason=(f"no live faster session closed a goal a worker may take in the "
                            f"last {own_pace:g} h"))
    # R is NOT rounded: closed >= 1 and own_pace > 0 make it positive, and a rounded
    # value could reach 0 and divide by zero in forecast(). JSON keeps the float exactly.
    return dict(out, faster=faster, rate_per_hour=closed / own_pace,
                fast_pace_hours=max(f["pace_hours"] for f in faster.values()), armed=True,
                reason=(f"live faster sessions closed {closed} goal(s) a worker may take in the "
                        f"last {own_pace:g} h, {sum(f['live'] for f in faster.values())} live now"))


def forecast(k: int, walk_basis: dict) -> dict:
    """Take or yield the HIGH goal at place `k` (1 = the next row a worker would take).

    Computed from the basis's own values, so a reader of the logged basis gets the same decision.
    """
    if not walk_basis.get("armed"):
        return {"decision": "take", "k": k, "reason": walk_basis.get("reason")}
    fast = k / walk_basis["rate_per_hour"] + walk_basis["fast_pace_hours"]
    own = walk_basis["own_pace_hours"]
    return {"decision": "yield" if fast < own else "take", "k": k,
            "fast_finish_hours": round(fast, 2), "own_finish_hours": own,
            "reason": ("faster sessions finish it first" if fast < own
                       else "this session finishes it first")}


def measure_basis(agent: str, sid: str, now: "datetime | None" = None) -> dict:
    """The live basis for one walk: carriers from the store of record, closes from the world queue.

    Called once per walk, and only when the walk forecasts a HIGH row. Both walks run right after a
    selector run, which has just refreshed the local aspirations cache (goal-selector
    refresh_aspiration_caches), so the world files read here are that fresh.
    """
    from _paths import WORLD_DIR, agents_root  # lazy: the pure functions above need neither
    import worker_stall  # lazy: the store-of-record carrier enumeration
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    rows, meta = worker_stall.enumerate_carriers(agents_root())
    live = live_sessions(rows, agent, now)
    closes, session_closes = read_closes(Path(WORLD_DIR),
                                         [sid_ for sids in live.values() for sid_ in sids])
    walk_basis = basis(own_harness(rows, sid), closes, live, session_closes, now)
    walk_basis["carriers_read_via"] = meta.get("read_via")
    return walk_basis


def walk_firing(walk_basis: dict, forecasts: list) -> tuple:
    """(decision_path, gate decision, extra) for one walk's gate-firings row.

    `forecasts` is the walk's census list, one entry per HIGH row it forecast, in walk order
    (`high_rows` counts them). An armed walk logs every entry as [goal_id, k,
    fast_finish_hours, decision]; with the basis's rate_per_hour, fast_pace_hours and
    own_pace_hours a reader recomputes each one. A disarmed walk took every HIGH row it
    forecast, for the logged reason, so it logs only how many it forecast.
    """
    yielded = [f for f in forecasts if f.get("decision") == "yield"]
    if walk_basis.get("error"):
        path = "measure_failed"
    elif not walk_basis.get("armed"):
        path = "disarmed"
    else:
        path = "yielded" if yielded else "all_taken"
    extra = {"decision_path": path,
             "basis": {k: walk_basis.get(k) for k in _BASIS_LOGGED if k in walk_basis},
             "high_rows": len(forecasts), "yielded": len(yielded)}
    if walk_basis.get("armed"):
        extra["forecasts"] = [[f.get("goal_id"), f.get("k"), f.get("fast_finish_hours"),
                               f.get("decision")] for f in forecasts]
    return path, DECISION_BY_PATH[path], extra


def log_walk(walk_basis: dict, forecasts: list, *, caller: str) -> None:
    """Append this walk's gate-firings row ( check 1). Best-effort, NEVER raises.

    `caller` names the walk. `extra` and not `payload`: _gate_log stores `extra` verbatim and
    reduces `payload` to a hash.
    """
    try:
        import _gate_log
        path, decision, extra = walk_firing(walk_basis, forecasts)
        _gate_log.log(GATE_ID, decision, caller=caller, trigger_matched=path, extra=extra)
    except Exception:  # noqa: BLE001 -- telemetry must never cost the walk
        pass


class WalkPace:
    """pace(k) for one walk: a worker's select-walk or the reducer's `walk` ().

    The forecast's basis is measured ONCE, at the first HIGH row the walk forecasts, so a walk
    that forecasts none reads no store. A measurement or forecast that fails disarms the
    forecast for the rest of the walk and every later HIGH row is taken, which is how every
    Body behaved before it existed: the forecast can only ever leave work to others, never cost
    the walk. `caller` names the walk in its gate-firings row.
    """

    def __init__(self, agent, sid, caller):
        self.agent, self.sid, self.caller, self.basis = agent, sid, caller, None

    def __call__(self, k):
        try:
            if self.basis is None:
                self.basis = measure_basis(self.agent, self.sid)
            if self.basis.get("armed"):
                return forecast(k, self.basis)
        except Exception as exc:  # noqa: BLE001 -- advisory input; the walk must stand
            # Keep whatever was measured beside the error, so the census and the
            # log show both what the forecast knew and why it stopped.
            error = f"{type(exc).__name__}: {exc}"
            measured = self.basis if isinstance(self.basis, dict) else {}
            self.basis = dict(measured, armed=False, error=error,
                              reason=f"forecast unavailable ({error})")
        return {"decision": "take", "k": k, "reason": self.basis.get("reason")}

    def record(self, forecasts):
        """Log the walk's HIGH decisions to gate-firings, once per walk that forecast a
        HIGH row. Best-effort: telemetry must never cost the walk."""
        if self.basis is None:
            return
        try:
            log_walk(self.basis, forecasts, caller=self.caller)
        except Exception:  # noqa: BLE001
            pass


def _priority(row: dict):
    """A ranked row's priority name: brief rows carry it, full rows only as raw["priority"]."""
    name = row.get("priority")
    if isinstance(name, str):
        return name.upper()
    return _RAW_PRIORITY_NAMES.get((row.get("raw") or {}).get("priority"))


def reducer_view(rows: list, pace) -> tuple:
    """The reducer's pass over the selector's ranking: (the ranking less its yields, census).

    The forecast a worker's select-walk applies, from the reducer's side of the queue. A row no
    worker may take is kept, and never forecast or counted in k: only this reducer can take it,
    so leaving it would leave it to nobody. Every other row is a place k, and a HIGH one marked
    for a worker is forecast there and dropped when it yields, as in worker_execute.worker_view.
    A HIGH row with no such mark, most of them, is taken unforecast: if it is reducer-only work
    no field marks, a worker releases it, and leaving it would leave it to nobody too. The walk
    stops judging at its first FORECAST take: forecast() only grows with k, so every later HIGH
    row would be taken too, and the rest of the ranking passes through untouched. An unforecast
    take proves nothing about the rows below it, so the walk goes on past one. Nothing is
    re-sorted (guard-5135).

    The census carries what the claim gate reads (scorer_top, scorer_top_yielded, rows), so a
    claim of a kept row over a yielded top is sanctioned exactly as a worker's is.
    """
    kept, forecasts = [], []
    takeable = walked = 0
    top_yielded = False
    for i, row in enumerate(rows):
        walked = i + 1
        word = _worker_word(row) if isinstance(row, dict) else "reducer-only"
        if word == "reducer-only":
            kept.append(row)
            continue
        takeable += 1
        if _priority(row) != HIGH or word != "eligible":
            kept.append(row)
            continue
        verdict = pace(takeable)
        forecasts.append({"goal_id": row.get("goal_id"), "k": takeable,
                          "decision": verdict.get("decision"),
                          "fast_finish_hours": verdict.get("fast_finish_hours")})
        if verdict.get("decision") == "yield":
            top_yielded = top_yielded or i == 0
            continue
        kept.extend(rows[i:])
        break
    census = {"walker": "reducer", "ranked_total": len(rows), "walked": walked,
              "scorer_top": rows[0].get("goal_id") if rows and isinstance(rows[0], dict) else None,
              "scorer_top_dropped": False, "scorer_top_yielded": top_yielded,
              "pace_yielded": sum(f["decision"] == "yield" for f in forecasts),
              "forecasts": forecasts,
              "rows": [{"goal_id": r.get("goal_id")} for r in kept[:CENSUS_ROWS]
                       if isinstance(r, dict)]}
    return kept, census


def all_yielded_report(rows: list, census: dict, walk_basis: dict) -> dict:
    """The selector's all-blocked report, for a ranking whose every row was left to faster sessions.

    An empty list would read as an empty queue. The loop answers an empty queue by generating
    work and then re-checking the queue, which still holds the yielded rows, so it would re-enter
    at once: the dry spin of g-115-2084. The goals exist and this session should not take them,
    which is what all-blocked means, so the loop goes to its all-blocked handler and waits there.
    The keys are goal-selector.py's own, blocked_goals capped at 10 as it caps them; by_reason
    names only this report's reason, and walk_main records the route as the selector does.
    """
    titles = {r.get("goal_id"): r.get("title", "") for r in rows if isinstance(r, dict)}
    own = (walk_basis or {}).get("own_pace_hours")
    yielded = [f for f in census["forecasts"] if f.get("decision") == "yield"]
    return {"candidates": [], "all_blocked": True, "blocked_count": len(yielded),
            "by_reason": {YIELD_REASON: len(yielded)},
            "blocked_goals": [{"goal_id": f["goal_id"], "title": titles.get(f["goal_id"], ""),
                               "reason": YIELD_REASON,
                               "detail": (f"faster sessions finish it first: in "
                                          f"{f['fast_finish_hours']} h, against {own} h here")}
                              for f in yielded[:10]]}


def _mark_all_blocked() -> None:
    """Record that this cycle routed to all-blocked, as goal-selector does when it prints its own
    report (g-357-88), so dry-spin-guard can tell a handler that ran from one that was narrated.

    This mirrors goal-selector's _write_allblocked_marker, which is the source of truth,
    including its refusal under pytest unless GOAL_SELECTOR_ALLBLOCKED_MARKER opts in: a fixture
    marker in a real deployment's loop_state would read as a live route. Fail-open, as there: a
    missing marker costs one slow cycle, so a failure is printed, never raised.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(
            "GOAL_SELECTOR_ALLBLOCKED_MARKER"):
        print("[pace-walk] all_blocked marker SUPPRESSED under pytest (g-357-88)", file=sys.stderr)
        return
    try:
        import subprocess
        r = subprocess.run([sys.executable, str(_HERE / "loop-state-bump-counters.py"),
                            "--all-blocked-marker"], capture_output=True, text=True, timeout=20)
        if r.returncode != 0 or "WARN" in (r.stderr or ""):
            print(f"[pace-walk] all_blocked marker NOT written (rc={r.returncode}): "
                  f"{(r.stderr or '').strip()[:300]}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 -- never cost the pick
        print(f"[pace-walk] all_blocked marker write skipped ({type(exc).__name__}: {exc})",
              file=sys.stderr)


def _write(data: bytes) -> None:
    """stdout as UTF-8 bytes, whatever the console's codec: the selector writes UTF-8, and a
    Windows console's default codec would refuse or rewrite a non-ASCII title."""
    out = getattr(sys.stdout, "buffer", None)
    if out is None:
        sys.stdout.write(data.decode("utf-8", errors="replace"))
        return
    sys.stdout.flush()
    out.write(data)
    out.flush()


def _announce_ranking(rows) -> None:
    """The order of the list `walk` is about to print, as a short summary on stderr ().

    A Body's harness keeps the first 2,000 characters of an output past its inline limit, and the
    ranking passes it at about a dozen rows. Imported here, not at the top: this module starts on
    the standard library alone (the test that pins it names `_ranking_summary`), and a missing
    or broken helper must cost one stderr line, never the pick.
    """
    try:
        from _ranking_summary import emit_ranking_summary
        emit_ranking_summary("pace-walk", rows)
    except Exception as exc:  # noqa: BLE001 -- an advisory line must never cost the pick
        print(f"[pace-walk] WARNING: no ranking summary ({type(exc).__name__}: {exc})",
              file=sys.stderr)


# `walk --top N`: the bounded view aspirations-select Phase 2 reads. The full ranking runs about
# 2.2 KB a row (goal-selector's `select --top` comment measured 2,578 rows / 6,923,586 bytes) and
# the reducer's tool output keeps 30,000 chars, so the pick read the first dozen rows anyway.
# _BRIEF_KEYS are the fields the select phases and their batch read; title and why are cut as
# goal-selector's _brief_rows cuts them.
_BRIEF_KEYS = ("goal_id", "aspiration_id", "source", "title", "category", "skill", "score",
               "recurring", "routed_to_me", "intended_agent", "cross_world_origin")
_BRIEF_TITLE_CHARS = 160
_BRIEF_WHY_TERMS = 3


def _badge(row: dict) -> tuple:
    """(badge, note) for a row, each None when it has none. The select skill appends the badge
    as printed wherever it names the goal by title (research item 427):
      - `[foreign: <cross_world_origin>]` when that field is non-null: the goal was injected by
        a cross-world INFLUENCE grant, so it is another world's intent (g-336-12);
      - `[routed to YOU (owner: <owner>)]` when routed_to_me is true and source reads
        `cross-agent:<owner>`: the goal is this agent's own work (g-115-2940);
      - both, space-joined, when both hold.
    A field that holds something else gets no badge and a note naming it, never a guessed badge.
    """
    parts, unread = [], []
    origin = row.get("cross_world_origin")
    if isinstance(origin, str) and origin.strip():
        parts.append(f"[foreign: {origin}]")
    elif origin is not None:
        unread.append(f"cross_world_origin is {origin!r:.80}, not '<identity>@<origin-world>'")
    routed, source = row.get("routed_to_me"), row.get("source")
    if routed is True:
        owner = (source.split(":", 1)[1] if isinstance(source, str)
                 and source.startswith("cross-agent:") else "")
        if owner:
            parts.append(f"[routed to YOU (owner: {owner})]")
        else:
            unread.append(f"routed_to_me is true but source is {source!r:.80}, "
                          f"not 'cross-agent:<owner>'")
    elif routed not in (False, None):
        unread.append(f"routed_to_me is {routed!r:.80}, neither true nor false")
    return " ".join(parts) or None, "; ".join(unread) or None


def brief_rows(rows: list, n: int) -> list:
    """The first n rows, each projected to _BRIEF_KEYS plus its priority, its hoist markers and
    `why` (its largest breakdown terms), and, only on a row that has one, its `badge` and
    `badge_note` (_badge). A row with neither carries neither key, so it reads as before.

    Slices and NEVER re-sorts (guard-5135): index 0 is the scorer's chosen pick, which a hoist can
    place above a higher-scoring row, and the marker the hoist stamped (`<name>_pick: true`) is
    kept so the select phases can still see it. A row that is not a dict raises, and the caller
    then prints the full rows.
    """
    brief = []
    for row in rows[:n]:
        item = {k: row.get(k) for k in _BRIEF_KEYS}
        title = item["title"] or ""
        if len(title) > _BRIEF_TITLE_CHARS:
            item["title"] = title[:_BRIEF_TITLE_CHARS - 3] + "..."
        item["priority"] = _priority(row)
        item.update({k: True for k, v in row.items() if k.endswith("_pick") and v is True})
        terms = sorted(((k, v) for k, v in (row.get("breakdown") or {}).items()
                        if isinstance(v, (int, float)) and not isinstance(v, bool) and v),
                       key=lambda kv: -abs(kv[1]))[:_BRIEF_WHY_TERMS]
        item["why"] = ", ".join(f"{k} {v:+g}" for k, v in terms)
        badge, note = _badge(row)
        if badge:
            item["badge"] = badge
        if note:
            item["badge_note"] = note
        brief.append(item)
    return brief


# The rows past the cut. Later phases ask about goals by id: the always-run pin (Phase 2.03) and
# the goals a directive targets (Phase 2.07, guard-1310). Such a goal can rank past the cut, and
# "not among the rows shown" must not read as "not a candidate". So `walk --top N` also saves the
# brief of every row it kept, in this session's own directory (machine-local, never synced), with
# its N. `rows --ids` answers from it, and so do the select filters that take ids or the rows shown
# instead of an echo of them (partner-held-goals.sh filter --from-walk, select-batch-plan.sh
# --ranked-ids), through load_kept_rows.
KEPT_ROWS_FILENAME = "pace-walk-rows.json"
KEPT_ROWS_MAX_AGE_S = 600


def _own_session_dir():
    """This session's directory, or None when no agent or session is bound or it does not exist."""
    agent, sid = os.environ.get("MIND_AGENT") or "", os.environ.get("MIND_SID") or ""
    if not (agent and sid):
        return None
    from _paths import agent_session_dir
    path = Path(agent_session_dir(agent, sid))
    return path if path.is_dir() else None


def _save_kept(rows, top=None) -> None:
    """Save the brief of every kept row, and the walk's `top`, for load_kept_rows; None drops the
    last walk's. Fail-open: a save that fails costs those lookups, which then say "unknown", and
    never the pick."""
    try:
        session_dir = _own_session_dir()
        if session_dir is None:
            return
        target = session_dir / KEPT_ROWS_FILENAME
        target.unlink(missing_ok=True)
        if rows is None:
            return
        tmp = session_dir / f".{KEPT_ROWS_FILENAME}.{os.getpid()}"
        tmp.write_text(json.dumps({"ts": time.time(), "top": top,
                                   "rows": brief_rows(rows, len(rows))},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001 -- never cost the pick
        print(f"[pace-walk] WARNING: the kept rows are not saved ({type(exc).__name__}: {exc}); "
              f"`rows --ids` and the select filters cannot answer for this walk", file=sys.stderr)


def load_kept_rows():
    """(rows, top) the last `walk --top` of this session kept: every kept row's brief in the
    scorer's order, and the N it showed (None in a file written before `top` was saved).

    Raises when this session has no such walk in the last KEPT_ROWS_MAX_AGE_S seconds (no agent
    or session bound, no file, an unreadable one, or an old one): every caller reads that as
    "unknown", never as an empty ranking.
    """
    session_dir = _own_session_dir()
    if session_dir is None:
        raise FileNotFoundError("no agent and session bound, or no session directory")
    doc = json.loads((session_dir / KEPT_ROWS_FILENAME).read_text(encoding="utf-8"))
    age, rows = time.time() - doc["ts"], doc["rows"]
    if not 0 <= age <= KEPT_ROWS_MAX_AGE_S:
        raise ValueError(f"the last walk was {age:.0f} s ago")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("the saved rows are not a list of rows")
    return rows, doc.get("top")


def rows_main(ids: list) -> int:
    """`rows --ids A,B`: the brief rows of those goals the last `walk --top` of this session kept,
    in the scorer's order; `[]` when it kept none of them.

    Exit 3 with nothing on stdout when this session has no such walk in the last
    KEPT_ROWS_MAX_AGE_S seconds: that is "unknown", never "not a candidate".
    """
    try:
        rows, _top = load_kept_rows()
    except Exception as exc:  # noqa: BLE001 -- every failure is the one answer "unknown"
        print(f"[pace-walk] UNKNOWN: no kept rows to look in ({type(exc).__name__}: {exc}). "
              f"Re-run goal-selector.sh | pace_forecast.py walk --top N.", file=sys.stderr)
        return 3
    wanted = [r for r in rows if r.get("goal_id") in set(ids)]
    _write(("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in wanted) + "\n]\n"
            if wanted else "[]\n").encode("utf-8"))
    missing = [i for i in ids if i not in {r.get("goal_id") for r in wanted}]
    if missing:
        print(f"[pace-walk] not kept by the walk (not a candidate, or left to faster sessions): "
              f"{', '.join(missing)}", file=sys.stderr)
    return 0


def _top_view(rows: list, full: bytes, top):
    """What the walk prints for `rows`: (stdout bytes, the rows they hold, stderr slice line).

    Without `top`, the full bytes and rows, unchanged. With it, the brief of the first `top` rows
    as one compact JSON row per line (still a list with the pick at index 0) and a line that says
    it is a slice, with the whole list's size and recurring count: the Self-Alignment trigger
    counts the whole list, and a view that does not say it is cut reads as the whole queue
    (guard-3211). If the projection raises, the full rows print with a warning: never an empty
    or partial list. The brief of every row is saved too, for `rows --ids`.
    """
    if top is None:
        return full, rows, None
    _save_kept(rows, top)
    try:
        brief = brief_rows(rows, top)
        recurring = sum(1 for r in rows if r.get("recurring") is True)
        text = ("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in brief) + "\n]\n"
                if brief else "[]\n")
    except Exception as exc:  # noqa: BLE001 -- the brief must never cost the pick
        print(f"[pace-walk] WARNING: --top {top}: no brief ({type(exc).__name__}: {exc}); "
              f"every row is shown in full, with no `badge`: name a row with a non-null "
              f"cross_world_origin as [foreign: <it>] and one with a true routed_to_me as "
              f"[routed to YOU (owner: <source after 'cross-agent:'>)]", file=sys.stderr)
        return full, rows, None
    note = (f"[pace-walk] --top {top}: showing {len(brief)} of {len(rows)} rows in the scorer's "
            f"order (index 0 is the pick); {recurring} of {len(rows)} recurring "
            f"(--recurring {recurring}/{len(rows)}). Is a goal past the cut a candidate? "
            f"pace_forecast.py rows --ids <goal-id>. To see more, re-run with a larger --top, "
            f"or none for every full row.")
    return text.encode("utf-8"), brief, note


# `walk --top N --partner-filter`: select Phase 2's partner-claim hint, which read back the rows
# this walk had just saved with a second call (partner-held-goals.sh filter --from-walk). The walk
# now makes that call itself, after _top_view saved the rows, and prints its verdict as one line.
PARTNER_FILTER_TIMEOUT_S = 120  # partner-held-goals.py's own _run timeout


def _partner_filter_run():
    """(rc, stdout, stderr) of `partner-held-goals.sh filter --from-walk`. Tests replace it."""
    import subprocess

    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(_HERE / "partner-held-goals.sh", "filter", "--from-walk"),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=PARTNER_FILTER_TIMEOUT_S)
    return proc.returncode, proc.stdout, proc.stderr


def partner_filter_line() -> str:
    """One `[pace-walk] partner-held:` line from the filter's own JSON: the ids it dropped with
    their holders and how many of the rows shown it kept, or its `error` (it then keeps every
    row). A run that fails, times out or prints no such JSON is `NOT RUN (...)`, never "dropped
    none": the caller then runs the filter itself. Never raises."""
    head = "[pace-walk] partner-held:"
    try:
        rc, out, err = _partner_filter_run()
    except Exception as exc:  # noqa: BLE001 -- the filter must never cost the pick
        return f"{head} NOT RUN ({type(exc).__name__}: {str(exc)[:200]})"
    try:
        res = json.loads(out or "") if rc == 0 else None
    except ValueError:
        res = None
    if (not isinstance(res, dict) or not isinstance(res.get("dropped"), list)
            or not (isinstance(res.get("kept"), list) or res.get("error"))):
        first = next((ln.strip() for ln in (err or "").splitlines() if ln.strip()),
                     "no filter JSON on stdout")
        return f"{head} NOT RUN (rc {rc}: {first[:200]})"
    if res.get("error"):
        return f"{head} error {str(res['error'])[:200]}: every row kept"
    dropped = [f"{d.get('goal_id')} ({d.get('holder')})" if isinstance(d, dict) else repr(d)
               for d in res["dropped"]]
    kept = len(res["kept"])
    return (f"{head} dropped {', '.join(dropped) or 'none'}; "
            f"kept {kept} of {kept + len(dropped)} shown")


def walk_main(raw: bytes, top=None, partner_filter=False) -> int:
    """`walk`, the reducer's pace pass (aspirations-select Phase 2).

    stdin is goal-selector.sh's output; stdout is that same output less the HIGH rows faster
    sessions finish first, byte for byte when nothing was yielded. When every row was yielded,
    stdout is the all-blocked report for them (all_yielded_report). A non-list result (the
    selector's own all-blocked report) passes through untouched: there is nothing to pick. Empty
    or unparseable input exits 3 and prints nothing to stdout, so a failed selector run can never
    read as an empty queue; the selector's own stderr, printed above, says why it failed.

    On stderr, ahead of the list, it prints a short summary of the order it emits
    (_ranking_summary), because a Body's harness shows only the first 2,000 characters of a long
    output (g-353-13582). A pass-through and the all-blocked report get none: they are not rankings.

    With `top`, the forecast, the census and the log are the same, but a ranking prints as the
    brief of its first `top` rows (_top_view); a pass-through and the all-yielded report do not.
    With `partner_filter` (only beside `top`), a ranking also gets partner_filter_line on stderr,
    last before the list; the exit code and stdout are the same as without it.
    """
    # A walk that fails, keeps nothing or runs without --top (it saves no rows) must not leave the
    # last walk's rows behind: the select filters would then read rows this walk did not show.
    _save_kept(None)
    text = raw.decode("utf-8", errors="replace")
    if not text.strip():
        print("[pace-walk] FATAL: no selector output on stdin. goal-selector.sh's own message "
              "above says why. This is NOT an empty queue: an empty ranking prints '[]'.",
              file=sys.stderr)
        return 3
    try:
        ranked = json.loads(text)
    except ValueError as exc:
        print(f"[pace-walk] FATAL: the selector output is not JSON ({len(raw)} bytes): {exc}",
              file=sys.stderr)
        return 3
    if not isinstance(ranked, list):
        _write(raw)
        return 0
    agent = os.environ.get("MIND_AGENT") or ""
    sid = os.environ.get("MIND_SID") or ""
    shown = ranked  # the rows `out` carries, in its order; None when `out` is the all-yielded report
    try:
        pace = WalkPace(agent, sid, caller=WALK_CALLER)
        kept, census = reducer_view(ranked, pace)
        out = raw
        if census["pace_yielded"]:
            report = kept if kept else all_yielded_report(ranked, census, pace.basis)
            out = (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            shown = kept if kept else None
    except Exception as exc:  # noqa: BLE001 -- the forecast must never cost the pick
        # Every row is kept (in full, or in the --top brief), as before the forecast existed,
        # and no census is written. Only a census an earlier walk wrote, for the same scorer top
        # and inside the claim gate's freshness window, can then sanction a claim past that top.
        out, shown, note = _top_view(ranked, raw, top)
        _announce_ranking(shown)
        if note:
            print(note, file=sys.stderr)
        print(f"[pace-walk] WARNING: the HIGH-goal pace forecast failed "
              f"({type(exc).__name__}: {exc}); "
              f"{'every row is shown' if top is None else 'no row was dropped'}", file=sys.stderr)
        if partner_filter and top is not None:
            print(partner_filter_line(), file=sys.stderr)
        _write(out)
        return 0
    if shown is not None:
        out, shown, note = _top_view(shown, out, top)
        _announce_ranking(shown)
        if note:
            print(note, file=sys.stderr)
    if pace.basis is not None:
        # The forecast ran on a HIGH row: say what it decided and why, BEFORE
        # the ranking, which can run long enough for a reader's view to cut what follows it.
        census["pace"] = pace.basis
        print(f"[pace-walk] HIGH-goal pace forecast: {pace.basis.get('reason')}; "
              f"{census['pace_yielded']} HIGH row(s) left to faster sessions, which are not "
              f"shown and not yours to claim (g-375-157)", file=sys.stderr)
    if census["pace_yielded"] and not kept:
        _mark_all_blocked()
    if partner_filter and top is not None and shown is not None:
        print(partner_filter_line(), file=sys.stderr)
    _write(out)
    if pace.basis is not None:
        pace.record(census["forecasts"])
    if agent and sid:
        try:
            import worker_execute
            from _paths import agent_session_dir
            session_dir = Path(agent_session_dir(agent, sid))
            if not session_dir.is_dir():
                # write_select_census skips a missing dir in silence; the warning belongs here.
                raise FileNotFoundError(f"no session dir {session_dir}")
            worker_execute.write_select_census(census, session_dir)
        except Exception as exc:  # noqa: BLE001 -- the ranking is already out
            print(f"[pace-walk] WARNING: no select census written ({type(exc).__name__}: "
                  f"{exc}); a claim below a yielded top will be refused as a deviation",
                  file=sys.stderr)
    return 0


def _cli_top(argv: list):
    """`walk` gives (None, False), `walk --top N` gives (N, False) (N 1 or more), and
    `walk --top N --partner-filter` gives (N, True); anything else raises ValueError."""
    if argv == ["walk"]:
        return None, False
    partner = argv[3:] == ["--partner-filter"]
    if len(argv) == 3 + partner and argv[:2] == ["walk", "--top"] and int(argv[2]) >= 1:
        return int(argv[2]), partner
    raise ValueError(argv)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1:3] == ["rows", "--ids"] and sys.argv[3].strip(", "):
        raise SystemExit(rows_main([i.strip() for i in sys.argv[3].split(",") if i.strip()]))
    try:
        _top, _partner = _cli_top(sys.argv[1:])
    except ValueError:
        print("usage: goal-selector.sh | pace_forecast.py walk [--top N [--partner-filter]]"
              "  (N >= 1)\n"
              "       pace_forecast.py rows --ids <goal-id>[,<goal-id>...]", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(walk_main(sys.stdin.buffer.read(), top=_top, partner_filter=_partner))
