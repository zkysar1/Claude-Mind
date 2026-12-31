#!/usr/bin/env python3
"""sq018-lane.py — sq-018 step 2.5 lane-depth gate: the lane census, the route, the drain append.

    sq018-lane.sh route [--json]
    sq018-lane.sh append --drain <goal-id> --from <src-goal-id> --check "<assertion>" --why "<regression caught>"

The sq-018 spark (core/config/spark-handlers/sq-018.md) fires on EVERY goal close, and
step 3 files a NEW "Maintain: add verify-learning check for <file>" goal each time. Step
2.5 makes that producer self-limiting: it counts the lane, then files a singleton,
appends to the open drain goal, declines, or files a drain goal. The handler used to
carry the census as a 35-line inline program and the append as a hand read-modify-write
of the drain goal's description. This script is that program, plus the append through
goal-field-append.sh (LLM-reduction inventory item 319).

WHY THE GATE EXISTS (g-115-3468, 2026-07-28)
The lane's consumer was a single starved MEDIUM goal that lost every scoring contest, so
the lane grew MONOTONICALLY: 11 pending on 2026-07-27, 18 later that day, 28 on
2026-07-28. It was also SELF-SEALING: every goal of this shape inherits the same
boilerplate, so the duplication gate's structural_overlap blocked each new arrival
against its siblings (alpha and zeta both hit that block and declined to override). The
lane could grow only by override and could not drain by singletons: the additive-only
ratchet .claude/rules/learning-philosophy.md rule 5 names, a PRODUCER defect rather than
28 independent goal failures.

MEASURED DEFECTS, all fixed here (g-115-3936, six agents, 2026-07-29..30). Each made the
gate report confidently on something it could not see. Read them before changing a
predicate; test_sq018_lane_depth_gate_invariants.py pins each one by behaviour.

  (a) THE COUNTER WAS NEAR-DISJOINT FROM THE POPULATION IT MODELS. It counted
      origin_signal ^= maintain:sq-018 (NARROW): 16% visibility (6/38), then 20% (9/45),
      then (bravo, 2026-07-30) narrow 10 vs content-derived 26 with an intersection of
      only 6 and a union of 30 — a different set, not a nested subset (guard-1802 one
      layer up). The fix that followed counted any mention of verify-learning in title
      or description (WIDE) and overshot: measured 2026-08-09, wide 67, of which the
      drain action could batch exactly 1 (g-115-4716). Its justification, "this equals
      the population the duplication gate blocks against", was falsified by a two-probe
      test: the token contributes nothing to duplication blocking; file-path overlap is
      the whole mechanism. So LANE_DEPTH counts open goals whose TITLE proposes ADDING a
      check (an add/new verb before "verify-learning check", step 3's own title shape); a
      fix to an EXISTING check ("Fix: verify-learning check for X is permanently RED") is
      not counted. WIDE and NARROW are REPORTED, never branched on, so a reader can see
      which population a round was scoped against.
  (b) THE DRAIN PROBE COULD NOT SEE A DRAIN THAT WORKED. It filtered to open statuses, so
      "drain filed, executed, completed" and "nobody ever touched this lane" both read
      empty, and the drain branch read that as nothing draining it. Seven drain rounds
      were filed that way (rb-5977). DRAIN_RECENT scans ALL goals for a drain completed
      within RECENT_HOURS.
  (c) THE origin_signal COLLIDED WITH ITSELF BY CONSTRUCTION. It templated on LANE_DEPTH,
      which drops on each drain and re-climbs, so the gate regenerated an identical
      signal at every repeat depth and origin_signal_completed refused it forever. The
      signal carries a DATE, which is monotonic: ORIGIN_SIGNAL_PREFIX + "-<YYYYMMDD>".
  (d) THE THRESHOLD WAS TUNED AGAINST THE NARROW COUNT (8, chosen when it read 6).
  (e) THE DRAIN PROBE MATCHES A TUPLE of prefixes, never one: the open drain goal that
      existed (g-115-5920) predates the (c) convention. Rationale:
      core/config/rationale/sq018-drain-probe-predicate.md
  (f) The lane aspiration is resolved per world (_escalation_target.resolve), never a
      literal id (g-374-600), and the read's stderr is kept so a refusal shows.
      Rationale: core/config/rationale/lane-aspiration-per-world.md

THE THRESHOLD is THRESHOLD (15) on LANE_DEPTH, the title-proposes-a-check count. The
handler once said both "15 now judges the true lane" and "the threshold is 15 on the WIDE
count"; the code has always branched on LANE_DEPTH, so the second sentence was stale and
is gone. 15 was calibrated against the WIDE population (observed 26, 30, 38, 45) and that
justification died with the wide driver; nobody has measured what depth of real
check-proposals is worth batching, so do not retune it without measuring first. The lane
re-climbed past it (22 on 2026-09-24, 24 on 2026-09-29, 24 on 2026-10-14, each with an
open drain, g-115-5920; bravo, g-353-04, guard-5609), so the append route is the live
path and a depth above 15 is expected, not a broken probe. The producer does satisfy the
predicate (step 3's title matches PROPOSES; re-check if that template changes,
guard-3130). Below 15, singletons are individually claimable and carry the sharpest
provenance; at or above it, consolidation is the path that shrinks a sealed lane. The
threshold is the weaker control: what prevents a treadmill is the decline route plus
step 2.1's routing question.

ROUTE ORDER IS LOAD-BEARING: singleton (depth < 15) -> append (an open drain) -> decline
(a drain completed within 48h) -> drain. Append sits above decline on purpose: with a
drain open, appending keeps the check and declining would discard it. That order was
introduced backwards during the g-115-3936 fix and caught only by a live probe.

EXIT CODES
  route:  0 route printed; 2 the resolver or the read failed (nothing printed on stdout:
          never a route on a failed read).
  append: 0 landed, or already_present (a retry with the same --from is a no-op through
          goal-field-append.sh's marker sq018-<from>); 2 usage or the resolver failed;
          3 the append did not land (the wrapper's rc and stderr are reported).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")

THRESHOLD = 15
RECENT_HOURS = 48
OPEN_STATUSES = ("pending", "in-progress", "candidate")  # a check, or a drain, parks at birth

# (a) The branching predicate: an explicit add/new verb before the phrase, IN THE TITLE.
PROPOSES = re.compile(r"\b(add|new)\b[^.]{0,40}?/?verify-learning\s+check", re.I)
NARROW_PREFIX = "maintain:sq-018"
# (e) TUPLE, never one prefix.
DRAIN_PREFIXES = ("maintain:drain-verify-learning-check-lane",
                  "maintain:verify-learning-checkproposal-batch")
# (c) Date-stamped, never depth-stamped.
ORIGIN_SIGNAL_PREFIX = "maintain:drain-verify-learning-check-lane"

SELECTION_RULE = ("lane_depth counts open or parked goals whose TITLE proposes ADDING a verify-learning "
                  "check; lane_wide (any mention, title or description) and lane_narrow "
                  "(origin_signal ^= maintain:sq-018) are diagnostics, never a branch")

RC_OK = 0
RC_UNREAD = 2
RC_NOT_LANDED = 3


def proposes_check(goal: dict) -> bool:
    return bool(PROPOSES.search(goal.get("title") or ""))


def cites(goal: dict) -> bool:
    return "verify-learning" in ((goal.get("title") or "") + " " + (goal.get("description") or "")).lower()


def is_narrow(goal: dict) -> bool:
    return (goal.get("origin_signal") or "").startswith(NARROW_PREFIX)


def isdrain(goal: dict) -> bool:
    return (goal.get("origin_signal") or "").startswith(DRAIN_PREFIXES)


def census(goals: list, now: _dt.datetime) -> dict:
    """The five signals the route reads, from one aspiration's goals."""
    open_ = [g for g in goals if g.get("status") in OPEN_STATUSES]
    lane = [g for g in open_ if proposes_check(g)]
    drain = [g for g in open_ if isdrain(g)]
    # (b) Scan ALL goals: a drain that completed recently means the lane is serviced.
    cut = (now - _dt.timedelta(hours=RECENT_HOURS)).isoformat()
    recent = [g for g in goals if isdrain(g) and g.get("status") == "completed"
              and str(g.get("completed_at") or "") >= cut]
    return {
        "lane_depth": len(lane),
        "lane_wide": len([g for g in open_ if cites(g)]),
        "lane_narrow": len([g for g in open_ if is_narrow(g)]),
        "drain_goal": drain[0]["id"] if drain else "",
        "drain_recent": [g["id"] for g in recent],
        "lane_ids": [g["id"] for g in lane],
    }


def choose_route(c: dict) -> str:
    if c["lane_depth"] < THRESHOLD:
        return "singleton"
    if c["drain_goal"]:
        return "append"
    if c["drain_recent"]:
        return "decline"
    return "drain"


def default_runner(argv: list, stdin_text: "str | None" = None) -> subprocess.CompletedProcess:
    """Run a wrapper; a value on stdin goes as UTF-8 bytes (no CRLF rewrite on Windows)."""
    res = subprocess.run(argv, capture_output=True, cwd=str(PROJECT_ROOT),
                         input=(stdin_text or "").encode("utf-8"))
    dec = lambda b: (b or b"").decode("utf-8", "replace")  # noqa: E731
    return subprocess.CompletedProcess(res.args, res.returncode, dec(res.stdout), dec(res.stderr))


def default_resolver() -> tuple:
    """(aspiration id, source flag) for this world's lane aspiration."""
    try:
        from _escalation_target import resolve, source_flag
        from _paths import AGENT_DIR, CORE_ROOT, WORLD_DIR
    except Exception as exc:  # noqa: BLE001  (guarded import; _resolve turns this into exit 2)
        raise RuntimeError(f"the resolver could not be imported: {exc}") from exc
    asp, _via = resolve(CORE_ROOT, WORLD_DIR, AGENT_DIR)
    return asp, source_flag(asp, WORLD_DIR, AGENT_DIR)


def utc_now() -> _dt.datetime:
    """Naive UTC, the shape every completed_at in the store has."""
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)


def _resolve(resolver) -> tuple:
    try:
        asp, source = resolver()
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"sq018-lane: the lane aspiration could not be resolved: {exc}\n")
        return None
    if not asp or source not in ("world", "agent"):
        sys.stderr.write(f"sq018-lane: the resolver returned no usable target ({asp!r}, {source!r})\n")
        return None
    return asp, source


def read_goals(asp: str, source: str, runner) -> "list | None":
    """The aspiration's goals, or None after printing why the read failed."""
    res = runner(bash_cmd(SCRIPT_DIR / "aspirations-read.sh", "--source", source, "--id", asp))
    if res.stderr:
        sys.stderr.write(res.stderr)  # (f) a refusal stays visible
    if res.returncode != 0:
        sys.stderr.write(f"sq018-lane: aspirations-read.sh --source {source} --id {asp} "
                         f"failed (rc={res.returncode}); no route\n")
        return None
    raw = res.stdout or ""
    i = raw.find("{")
    try:
        data = json.loads(raw[i:]) if i >= 0 else None
    except ValueError as exc:
        sys.stderr.write(f"sq018-lane: the read of {asp} is not JSON ({exc}); no route\n")
        return None
    if not isinstance(data, dict) or not isinstance(data.get("goals", []), list):
        sys.stderr.write(f"sq018-lane: the read of {asp} carries no goals list; no route\n")
        return None
    return data.get("goals") or []


def cmd_route(args, runner, resolver, now) -> int:
    target = _resolve(resolver)
    if target is None:
        return RC_UNREAD
    asp, source = target
    goals = read_goals(asp, source, runner)
    if goals is None:
        return RC_UNREAD
    c = census(goals, now)
    route = choose_route(c)
    out = {**c, "route": route, "target": {"asp": asp, "source": source},
           "threshold": THRESHOLD, "recent_hours": RECENT_HOURS,
           "selection_rule": SELECTION_RULE}
    if route == "drain":
        out["origin_signal"] = f"{ORIGIN_SIGNAL_PREFIX}-{now.strftime('%Y%m%d')}"
    else:
        out.pop("lane_ids")
    if args.json:
        print(json.dumps(out, indent=2))
        return RC_OK
    print(f"LANE_DEPTH={c['lane_depth']}")
    print(f"LANE_WIDE={c['lane_wide']}")
    print(f"LANE_NARROW={c['lane_narrow']}")
    print(f"DRAIN_GOAL={c['drain_goal']}")
    print(f"DRAIN_RECENT={','.join(c['drain_recent'])}")
    print(f"ROUTE={route}")
    print(f"TARGET={asp} {source}")
    if route == "drain":
        print(f"ORIGIN_SIGNAL={out['origin_signal']}")
        print(f"LANE_IDS={','.join(c['lane_ids'])}")
    return RC_OK


def compose_addendum(agent: str, today: str, src: str, check: str, why: str) -> str:
    return (f"-- ADDENDUM ({agent}, {today}, sq-018 spark on {src}) --\n"
            f"CHECK TO ADD: {check}\n"
            f"WHY: {why}")


def cmd_append(args, runner, resolver, now) -> int:
    for name in ("drain", "src", "check", "why"):
        if not (getattr(args, name) or "").strip():
            sys.stderr.write(f"sq018-lane append: --{'from' if name == 'src' else name} is empty\n")
            return RC_UNREAD
    target = _resolve(resolver)
    if target is None:
        return RC_UNREAD
    _asp, source = target
    agent = args.agent or _bound_agent() or "agent"
    text = compose_addendum(agent, now.strftime("%Y-%m-%d"), args.src, args.check.strip(),
                            args.why.strip())
    marker = f"sq018-{args.src}"
    res = runner(bash_cmd(SCRIPT_DIR / "goal-field-append.sh", "--source", source, args.drain,
                          "description", marker, "--value-stdin"), text)
    verdict = {"drain": args.drain, "from": args.src, "marker": marker, "source": source}
    changed = None
    if res.returncode == 0:
        try:
            raw = res.stdout or ""
            changed = json.loads(raw[raw.find("{"):]).get("changed")
        except (ValueError, AttributeError):
            changed = None
    if res.returncode != 0 or changed is None:
        verdict.update(status="not_landed", wrapper_rc=res.returncode,
                       wrapper_stderr=(res.stderr or "").strip()[-800:],
                       wrapper_stdout=(res.stdout or "").strip()[-400:])
        print(json.dumps(verdict, indent=2))
        return RC_NOT_LANDED
    verdict["status"] = "landed" if changed else "already_present"
    verdict["changed"] = bool(changed)
    print(json.dumps(verdict, indent=2))
    return RC_OK


def _bound_agent() -> str:
    try:
        from _paths import AGENT_NAME
        return AGENT_NAME or ""
    except Exception:  # noqa: BLE001
        return ""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sq018-lane.sh", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("route", help="count the lane and print the route")
    r.add_argument("--json", action="store_true", help="print one JSON object instead of KEY= lines")
    a = sub.add_parser("append", help="append a dated ADDENDUM to the open drain goal")
    a.add_argument("--drain", required=True, help="the open drain goal id (DRAIN_GOAL)")
    a.add_argument("--from", dest="src", required=True, help="the goal whose close fired sq-018")
    a.add_argument("--check", required=True, help="the one-line assertion to add")
    a.add_argument("--why", required=True, help="what regression the check catches")
    a.add_argument("--agent", default="", help="name in the ADDENDUM header (default: the bound agent)")
    return p


def main(argv=None, runner=None, resolver=None, now=None) -> int:
    args = build_parser().parse_args(argv)
    now = now or utc_now()
    resolver = resolver or default_resolver
    if args.cmd == "route":
        return cmd_route(args, runner or default_runner, resolver, now)
    return cmd_append(args, runner or default_runner, resolver, now)


if __name__ == "__main__":
    sys.exit(main())
