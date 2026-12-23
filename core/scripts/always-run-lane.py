#!/usr/bin/env python3
"""always-run-lane.py -- out-of-competition dispatch for recurring goals that must
not depend on winning the goal-selector draw (g-353-137).

WHY. A stochastic ranker with an exploration-noise term cannot guarantee that a
given recurring goal fires on its cadence. Measured under g-353-132: a 36h
owner-directive check-in sat at noise-free rank 71-181 with its whole score
signal inside one noise width, so it fired only when it happened to win the
draw. Tuning weights or priority to make it win is the sub-noise-width move that
measurement already falsified. The guard-1895 corollary names the structural
remedy: REMOVE the item from the competition. This script is that lane.

CONTRACT. A goal opts in with a `dispatch_lane` field:
    "always-run"          -- any agent's lane may pin it
    "always-run:<agent>"  -- only that agent's lane pins it
Per call the lane names AT MOST ONE goal: the most-overdue opted-in goal that is
recurring, status pending, unclaimed (or already claimed by this agent), carries
no defer_reason, and whose interval has elapsed (never achieved counts as due).

IT NEVER OVERRIDES AN ELIGIBILITY GATE. aspirations-select honors the pin ONLY
when goal-selector.sh ALSO lists the goal as a candidate, so a blocked, deferred
or precondition-gated goal stays gated. The lane replaces the SCORE, never the
gates.

A HELD GOAL DOES NOT HOLD THE GOALS BEHIND IT (g-306-810). The fields above do not
show a stored precondition or a deferred_until, so the most-overdue due goal can be
one the selector holds back. Until --candidates-only the lane returned it anyway:
nothing was pinned while its gate stayed shut, every other due goal went back to the
draw, and --advance counted a displacement that never happened. Seen by three agents
on 2026-12-20 and 12-21, once with 4 due goals waiting behind the held one. With the
flag, which aspirations-select passes, the pin is the most-overdue due goal in
`candidate_ids`, the list goal-selector writes to session/scorer-verdict.json in the
same run. The ids come from that record, not from the command line: those 4 goals
ranked 106 to 398 of 412, so a list copied by hand and cut short would lose exactly
the goals this lane is for. The record counts only if THIS session wrote it (every
Body of an agent on a box writes the one file, guard-6591) at most
CANDIDATES_MAX_AGE_S ago. Otherwise the lane pins as it does without the flag and
says why.

IT YIELDS TO HIGH REDUCER-ONLY WORK (g-115-12962). The lane sorts by overdue
multiple alone, so enough opted-in goals take every reducer slot and a HIGH goal
only the reducer can run waits behind them. Measured by three agents: 10
consecutive recurring closes (1.65-3.18 h apart) while a HIGH reducer-only release
cut was 72 h overdue; 4 of 7 selections in an 8.03 h window; a HIGH Investigate
hoisted by the reducer-only floor in 3 of 6 selector runs and never claimed. When
the caller names the scorer's index 0 (`--top`), the lane returns pin=null once
YIELD_AFTER_PINS consecutive selections were each displaced by a pin over a HIGH,
reducer-only top this agent can claim, so the next selection claims that top.
K=3 because the wait it allows is K x one iteration: 2.6 h at 0.88 h/close, 4.0 h
at 1.34 h, 7.4 h at 2.47 h (the three measured rates), against the 72 h seen and the
24 h at which a release gap becomes a finding. The cost to the lane is one slot per
HIGH goal, not per K: that goal leaves the top once claimed. A pin at or past
YIELD_OVERDUE_CEILING (2.0x) never yields, because the stopped-firing alarm sits at
3x, and a never-achieved pin counts as infinitely overdue. The streak counts
displaced selections whichever goal was on top (the harm is to the class of
reducer-only work, so a rotating top must not reset it) and lives in
session/always-run-lane-state.json, machine_local. ONLY `--advance` writes it and
logs a yield (stderr plus one execution-diary row): a plain call is a pure read, so a
diagnostic probe cannot consume the yield (guard-2331).

IT ALSO YIELDS TO A HIGH GOAL IN A FOCUS LANE (g-391-07). A top the standing
strategic_focus directive covers counts for the streak too, read by lane_trace.read_focus,
the reader that matches goal-selector, so the lane and the scorer's focus floor agree on
which goals those are. Measured 2026-12-09: pins at 23:27, 00:37, 00:38 and 00:46 each
displaced a HIGH focus-lane goal the scorer ranked first (about 1 h 20 m), and only a
reducer-only top could stop the streak. A directive that cannot be read leaves the
reducer-only rule.

A goal may also carry `dispatch_when: <script-name>` (core/scripts or $WORLD_PATH/scripts):
a domain predicate run with a DISPATCH_WHEN_TIMEOUT_S bound, exit 1 = due now. It makes an
otherwise not-yet-due goal due at 1.0x; every other outcome (exit 0, error, timeout, missing
script) leaves the interval test alone (g-115-11569).

Exit 0 always (fail-open). Stdout is one JSON object:
    {"pin": <goal_id|null>, "source": ..., "overdue_x": ..., "scanned": N,
     "due": [...], "error": <str, only on failure>}
With `--top` it also carries "yield", "consecutive", "yield_after", "top_qualifies"
and, on a yield, "yield_to", "yielded_pin", "yielded_overdue_x" (pin is then null).
With `--candidates-only` it also carries "held", the due goals the selector did not
list, or "candidates_error" when the record could not be used.
A lane failure must never block selection -- the scorer path is the fallback, and a
failure of the yield step alone leaves the pin standing, as before it existed.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

LANE = "always-run"
TS_FMT = "%Y-%m-%dT%H:%M:%S"
YIELD_AFTER_PINS = 3
YIELD_OVERDUE_CEILING = 2.0
STATE_FILE = "always-run-lane-state.json"
VERDICT_FILE = "scorer-verdict.json"
CANDIDATES_MAX_AGE_S = 600
DISPATCH_WHEN_TIMEOUT_S = 15


def lane_owner(value) -> tuple[bool, str | None]:
    """(opted_in, owner). owner None means any agent may pin the goal."""
    if not isinstance(value, str):
        return False, None
    if value == LANE:
        return True, None
    if value.startswith(LANE + ":") and value[len(LANE) + 1:]:
        return True, value[len(LANE) + 1:]
    return False, None


def overdue_multiple(goal: dict, now: _dt.datetime) -> float | None:
    """elapsed / interval. inf when never achieved. None when unscorable."""
    try:
        interval = float(goal.get("interval_hours") or 0)
    except (TypeError, ValueError):
        return None
    if interval <= 0:
        return None
    last = goal.get("lastAchievedAt")
    if not last:
        return float("inf")
    try:
        then = _dt.datetime.strptime(str(last)[:19], TS_FMT)
    except ValueError:
        return None
    return (now - then).total_seconds() / 3600.0 / interval


def run_dispatch_when(goal: dict, timeout: int = DISPATCH_WHEN_TIMEOUT_S) -> bool:
    """Does the goal's optional `dispatch_when` predicate say "due now" (exit 1)?

    `dispatch_when` is a bare script NAME (no path separators) found in core/scripts or
    $WORLD_PATH/scripts, so a goal record cannot name an arbitrary command. Any other
    outcome -- exit 0 or another code, a timeout, a missing script, an unreadable field --
    is False: the interval test alone decides, as it did before the predicate existed."""
    name = goal.get("dispatch_when")
    if not isinstance(name, str) or not name.strip():
        return False
    name = name.strip()
    try:
        if os.path.basename(name) != name or name in (".", ".."):
            raise ValueError("not a bare script name")
        dirs = [_HERE]
        world = os.environ.get("WORLD_PATH")
        if world:
            dirs.append(os.path.join(world, "scripts"))
        path = next((os.path.join(d, name) for d in dirs
                     if os.path.isfile(os.path.join(d, name))), None)
        if path is None:
            raise FileNotFoundError(name)
        if name.endswith(".py"):
            cmd = [sys.executable, path]
        else:
            from _runtime_bash import bash_cmd
            cmd = bash_cmd(path)
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode == 1
    except Exception as exc:  # fail-open to the interval test
        print(f"[always-run-lane] dispatch_when {name!r} for {goal.get('id')} unusable "
              f"({type(exc).__name__}: {exc}); interval test stands", file=sys.stderr)
        return False


def decide(goals: list[dict], now: _dt.datetime, agent: str, predicate=None,
           candidates=None) -> dict:
    """Pure: pick the one goal the lane pins, plus the due set for the log.

    `predicate(goal) -> bool` (main passes run_dispatch_when) lets a goal that carries
    `dispatch_when` become due BEFORE its interval elapses, at overdue 1.0x. It is asked
    only of a goal that is otherwise eligible and not yet due, so a goal already past its
    interval never pays for the call, and no predicate ever removes a due goal.

    `candidates` (the ids goal-selector listed) limits the PIN to a goal in it; "due" still
    names every due goal and "held" those not in it. None applies no limit."""
    due = []
    for g in goals:
        opted, owner = lane_owner(g.get("dispatch_lane"))
        if not opted or (owner is not None and owner != agent):
            continue
        if not g.get("recurring") or g.get("status") != "pending":
            continue
        claimant = g.get("claimed_by")
        if claimant and claimant != agent:
            continue
        if g.get("defer_reason"):
            continue
        x = overdue_multiple(g, now)
        if (x is None or x < 1.0) and predicate is not None and g.get("dispatch_when"):
            try:
                x = 1.0 if predicate(g) else x
            except Exception:  # a broken predicate never changes the interval verdict
                pass
        if x is None or x < 1.0:
            continue
        due.append({"id": g.get("id"), "source": g.get("source"), "overdue_x": x})
    due.sort(key=lambda d: d["overdue_x"], reverse=True)
    top = next((d for d in due if candidates is None or d["id"] in candidates), None)
    out = {
        "pin": top["id"] if top else None,
        "source": top["source"] if top else None,
        "overdue_x": (None if not top else
                      ("never" if top["overdue_x"] == float("inf")
                       else round(top["overdue_x"], 2))),
        "due": [d["id"] for d in due],
    }
    if candidates is not None:
        out["held"] = [d["id"] for d in due if d["id"] not in candidates]
    return out


def read_candidates(path, sid: str, now: _dt.datetime):
    """(ids, None): the goal ids this session's last goal-selector run listed. (None, why)
    when the record is not that list: unreadable, another session's, or too old."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            rec = json.load(fh)
        ids, writer = rec["candidate_ids"], rec["sid"]
        if not isinstance(ids, list) or not ids:  # never read as "nothing is listed"
            raise ValueError("candidate_ids is not a non-empty list")
        age = (now - _dt.datetime.strptime(rec["ts"], TS_FMT)).total_seconds()
    except Exception as exc:
        return None, f"no usable candidate list ({type(exc).__name__}: {exc})"
    if not sid or writer != sid:
        return None, "candidate list is not from this session"
    if not 0 <= age <= CANDIDATES_MAX_AGE_S:
        return None, f"candidate list is {age:.0f} s old"
    return set(ids), None


def apply_yield(result: dict, top_id, top_qualifies: bool, state,
                k: int = YIELD_AFTER_PINS,
                ceiling: float = YIELD_OVERDUE_CEILING) -> tuple[dict, dict]:
    """Pure: fold the yield rule into decide()'s result -> (result, next_state).

    state["consecutive"] counts selections IN A ROW at which a pin displaced a
    qualifying top. A selection that displaced nothing (no pin, a top that does
    not qualify, or the pin IS the top) breaks the streak. Once the streak holds
    `k`, the next qualifying selection yields -- pin=null, the scorer's top
    stands -- unless the pin is `ceiling` or more overdue: then it pins and the
    streak keeps growing, so the yield lands on the first selection under it.
    """
    prev = state.get("consecutive") if isinstance(state, dict) else 0
    prev = prev if isinstance(prev, int) and not isinstance(prev, bool) and prev > 0 else 0
    out = dict(result)
    out.update({"yield": False, "consecutive": prev, "yield_after": k,
                "top_qualifies": bool(top_qualifies)})
    pin = result.get("pin")
    if not pin or not top_qualifies or top_id == pin:
        return out, {"consecutive": 0, "last": "reset", "last_top": top_id}
    shown = result.get("overdue_x")
    try:
        x = float("inf") if shown in (None, "never") else float(shown)
    except (TypeError, ValueError):
        x = float("inf")
    if prev >= k and x < ceiling:
        out.update({"pin": None, "source": None, "overdue_x": None, "yield": True,
                    "yield_to": top_id, "yielded_pin": pin, "yielded_overdue_x": shown})
        return out, {"consecutive": 0, "last": "yield", "last_top": top_id}
    return out, {"consecutive": prev + 1, "last": "pin", "last_top": top_id}


def _read_focus():
    """(lanes, scope) of the strategic_focus directive, by lane_trace.read_focus: the way
    goal-selector.load_strategic_focus reads it (primary + secondary, one _focus_scope.parse).
    Raises when unreadable, which protected_top turns into no yield."""
    from lane_trace import read_focus
    return read_focus()


def protected_top(record, agent: str, routes_away=None) -> bool:
    """Is `record` a top the lane must not keep displacing: priority HIGH; work only
    the reducer can do (reducer_selection_policy's own predicate, so there is one
    definition of it) or a goal the strategic_focus directive covers (_focus_scope.covers
    over _read_focus, the selector's reading); and claimable by `agent` (the claim path's
    own routing test, so a top routed to a peer never costs a slot). Unreadable is False,
    which is the pre-yield behavior: no yield."""
    try:
        if not isinstance(record, dict):
            return False
        if str(record.get("priority") or "").strip().upper() != "HIGH":
            return False
        from reducer_selection_policy import is_reducer_only_row
        if not is_reducer_only_row(record):
            import _focus_scope
            asp = record.get("asp_id") or record.get("aspiration_id")
            lanes, scope = _read_focus() if asp else (set(), {})
            if not _focus_scope.covers(asp, record.get("tags"), lanes, scope):
                return False
        if routes_away is None:
            from aspirations import routes_away_from as routes_away
        return not routes_away(record.get("intended_agent"), agent)
    except Exception as exc:  # fail-open: no yield is the pre-yield behavior
        print(f"[always-run-lane] protected_top unreadable ({type(exc).__name__}: {exc})",
              file=sys.stderr)
        return False


def _state_path(agent: str):
    from _paths import agent_state_dir
    return agent_state_dir(agent) / STATE_FILE


def read_state(path) -> dict:
    """The persisted streak, or {} when absent or unreadable (a fresh streak)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def write_state(path, state: dict) -> None:
    """Atomic (tempfile + os.replace) and fail-open: a failed write leaves the streak
    where it was, which defers a yield and never fabricates one. Refuses an agent not
    configured on this box (no local-paths.conf): a cross-agent probe must not write
    a partner's streak (g-115-5850)."""
    agent_root = path.parent.parent
    if not (agent_root / "local-paths.conf").exists():
        print(f"[always-run-lane] state write SUPPRESSED -- {agent_root.name!r} is not "
              f"resident on this box (no local-paths.conf)", file=sys.stderr)
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".always-run-lane-",
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception as exc:
        print(f"[always-run-lane] state write failed ({type(exc).__name__}: {exc})",
              file=sys.stderr)


def _query(value: str, field: str = "dispatch_lane") -> list[dict]:
    """Goals whose `field` (default dispatch_lane) equals `value`, both queues
    (union endpoint)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _runtime_bash import BASH
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "aspirations-query.sh")
    p = subprocess.run([BASH, script, "--goal-field", field, value, "--full"],
                       capture_output=True, text=True, timeout=120)
    out = (p.stdout or "").strip()
    # The endpoint refuses a field NO goal carries yet (400 unknown_goal_field,
    # reported on stderr with empty stdout). That is a genuine empty, not a fault.
    # A stdout opening with "[" is a goal list, so its records are data: a narrative
    # may quote the refusal by name, and screening it dropped every bare-lane goal.
    refusal_text = (p.stderr or "") + ("" if out.startswith("[") else out)
    if "unknown_goal_field" in refusal_text:
        return []
    if not out:
        raise RuntimeError(f"aspirations-query returned no bytes (rc={p.returncode})")
    data = json.loads(out)
    if isinstance(data, dict):
        # 400 unknown_goal_field = no goal carries the field yet: a real empty.
        if data.get("error") == "unknown_goal_field" or "unknown_goal_field" in json.dumps(data):
            return []
        raise RuntimeError(f"aspirations-query error: {json.dumps(data)[:200]}")
    return [g for g in data if isinstance(g, dict)]


def _goal_record(goal_id: str):
    """The stored record of `goal_id` (either queue), or None."""
    rows = [g for g in _query(goal_id, "id") if g.get("id") == goal_id]
    return rows[0] if rows else None


def _announce_yield(out: dict) -> None:
    """A committed yield is told on stderr and logged as ONE execution-diary row. The
    claim gate's scorer_override rows record the lane's pins; nothing else records a
    yield, and the diary is the only history a later replay can read (the selector
    logs its own floor the same way). Fail-open: it never blocks the selection."""
    top = out.get("yield_to")
    note = (f"always-run lane yield: {top} (HIGH, reducer-only or in a focus lane) was displaced "
            f"{out.get('consecutive')} selections in a row; {out.get('yielded_pin')} "
            f"stays due")
    print(f"[always-run-lane] {note} -- scorer order stands; claim {top} with no "
          f"deviation code", file=sys.stderr)
    try:
        from _runtime_bash import bash_cmd
        subprocess.run(bash_cmd(os.path.join(_HERE, "execution-diary.sh"), "append"),
                       input=json.dumps({"entry_type": "decision", "goal_id": top,
                                         "content": note}),
                       capture_output=True, text=True, timeout=20)
    except Exception as exc:
        print(f"[always-run-lane] yield diary append skipped "
              f"({type(exc).__name__}: {exc})", file=sys.stderr)


def _yield_step(result: dict, top_id: str, agent: str, now: _dt.datetime,
                advance: bool) -> dict:
    """Apply the yield rule to `result`. Only `advance` persists the streak and logs a
    yield: a plain call returns what the next selection WOULD do and changes nothing."""
    path = _state_path(agent)
    out, nxt = apply_yield(result, top_id, protected_top(_goal_record(top_id), agent),
                           read_state(path))
    if advance:
        write_state(path, dict(nxt, ts=now.strftime(TS_FMT)))
        if out["yield"]:
            _announce_yield(out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""))
    ap.add_argument("--now", default=None, help="ISO timestamp (tests)")
    ap.add_argument("--top", default=None,
                    help="goal_id at ranked_goals[0]: enables the yield rule")
    ap.add_argument("--candidates-only", action="store_true",
                    help="pin only a goal this session's last goal-selector run listed")
    ap.add_argument("--advance", action="store_true",
                    help="persist the yield streak (aspirations-select only; a plain "
                         "call is a pure read)")
    args = ap.parse_args(argv)
    now = (_dt.datetime.strptime(args.now[:19], TS_FMT) if args.now
           else _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None, microsecond=0))
    try:
        if not args.agent:
            raise RuntimeError("no agent (set MIND_AGENT or pass --agent)")
        goals = _query(LANE) + _query(f"{LANE}:{args.agent}")
        seen, uniq = set(), []
        for g in goals:
            key = (g.get("id"), g.get("source"))
            if key not in seen:
                seen.add(key)
                uniq.append(g)
        candidates, why = None, None
        if args.candidates_only:  # the record's ts is the writer's local clock
            candidates, why = read_candidates(
                _state_path(args.agent).with_name(VERDICT_FILE),
                os.environ.get("MIND_SID", ""), now if args.now else _dt.datetime.now())
        result = decide(uniq, now, args.agent, predicate=run_dispatch_when,
                        candidates=candidates)
        result["scanned"] = len(uniq)
        if why:
            result["candidates_error"] = why
        if args.top:
            try:
                result = _yield_step(result, args.top, args.agent, now, args.advance)
            except Exception as exc:  # the pin stands, as before the yield existed
                print(f"[always-run-lane] yield step skipped: {exc}", file=sys.stderr)
                result["yield_error"] = str(exc)[:300]
    except Exception as exc:  # fail-open: the scorer path is the fallback
        print(f"[always-run-lane] {exc}", file=sys.stderr)
        result = {"pin": None, "source": None, "overdue_x": None, "due": [],
                  "scanned": 0, "error": str(exc)[:300]}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
