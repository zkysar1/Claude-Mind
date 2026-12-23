#!/usr/bin/env python3
"""supply-governor.py — Phase 1 of /generate-domain-goals as arithmetic.

The supply governor decides whether this run generates at all, and how much.
Every part of it is counting: available goals per lane, the boosted lane set
from the strategic focus, the lane-terminal gate, which boosted lanes sit
under the floor, and the batch target. The model used to run each read and do
the sums by hand. This script does them and prints one verdict; the model
reads the brief, passes its numbers, and acts on the verdict.

  supply-governor.sh --lanes asp-1,asp-2 --lane-floor N --high-water N
                     --batch-cap N [--work-class C] [--exempt asp-3,...]
                     [--source world|agent]

  --lanes        the brief's lane table (aspiration ids)
  --lane-floor   the brief's lane_floor
  --high-water   the brief's high_water_mark
  --batch-cap    the brief's batch_cap
  --work-class   the brief's target work_class (goals carrying another
                 work_class do not count as supply; goals with none do)
  --exempt       lanes the brief exempts from the floor (closing lanes)

What it reads:
  - `team-state-read.sh --field strategic_focus --json`: the boosted set is
    every asp-<digits> token in `primary` ONLY. `secondary` has no writer and
    is not in the schema, so it is never read (g-115-8699 discussion in the
    skill). Absent or unreadable: fail open to the whole lane table.
  - `lane_terminal_check.py check` on the boosted set (the lane-terminal gate,
    g-374-60; it logs its own decision). Only lanes in its `in_floor` set are
    held to the floor; `excluded_terminal` and `degraded` are reported.
  - `aspirations-read.sh --active`, plus a per-id read of any lane that is not
    in it (a paused lane still holds its pending goals). A goal is AVAILABLE
    when it is pending, has no defer_reason, no blocker_ref, no `user`
    participant and, with --work-class, no other work_class.

Verdict:
  healthy   no boosted lane is starved AND total available >= high water:
            post the `tick` line and stop
  generate  batch_target = min(batch_cap, sum over starved lanes of
            (lane_floor - available)), or min(batch_cap, high water - total)
            when nothing is starved and only the total is thin; `aim` lists
            the starved lanes first

Exit: 0 a verdict was reached (either one); 1 the active read failed (no
verdict); 2 usage.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

LANE_RE = re.compile(r"\basp-\d+\b")


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> (.sh through bash, .py through this python)."""
    path = SCRIPTS_DIR / name
    cmd = [sys.executable, str(path)] if name.endswith(".py") else [BASH, path.as_posix()]
    p = subprocess.run(
        [*cmd, *argv], input=stdin, capture_output=True, text=True, timeout=300,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _json(rc, out):
    try:
        return json.loads(out) if out and out.strip() else None
    except ValueError:
        return None


def _lanes(raw):
    lanes = [t.strip() for t in (raw or "").split(",") if t.strip()]
    bad = [t for t in lanes if not re.fullmatch(r"asp-\d+", t)]
    if bad:
        raise ValueError(f"not asp-<digits>: {', '.join(bad)}")
    return lanes


def boosted_lanes(lanes):
    rc, out, _err = _run("team-state-read.sh", "--field", "strategic_focus", "--json")
    focus = _json(rc, out) if rc == 0 else None
    primary = focus.get("primary") if isinstance(focus, dict) else (focus if isinstance(focus, str) else None)
    found = []
    for tok in LANE_RE.findall(str(primary or "")):
        if tok not in found:
            found.append(tok)
    if found:
        return found, "strategic_focus.primary"
    return list(lanes), "fail_open_lane_table"


def available(goal, work_class=None):
    if goal.get("status") != "pending" or goal.get("defer_reason") or goal.get("blocker_ref"):
        return False
    parts = goal.get("participants")
    parts = [parts] if isinstance(parts, str) else (parts or [])
    if "user" in parts:
        return False
    if work_class and goal.get("work_class") and goal.get("work_class") != work_class:
        return False
    return True


def decide(per_lane, lanes, in_floor, exempt, floor, high_water, cap):
    total = sum(per_lane.get(l, 0) for l in lanes)
    starved = [l for l in in_floor if l not in exempt and per_lane.get(l, 0) < floor]
    if not starved and total >= high_water:
        return {"verdict": "healthy", "total": total, "starved": [], "batch_target": 0}
    if starved:
        target = min(cap, sum(floor - per_lane.get(l, 0) for l in starved))
    else:
        target = min(cap, high_water - total)
    return {"verdict": "generate", "total": total, "starved": starved, "batch_target": max(target, 0)}


def govern(lanes, floor, high_water, cap, work_class=None, exempt=(), source="world"):
    failures, notes = [], []
    boosted, boosted_from = boosted_lanes(lanes)
    rc, out, err = _run("lane_terminal_check.py", "check", "--lanes", ",".join(boosted),
                        "--source", source, "--json")
    gate = _json(rc, out) if rc == 0 else None
    if not isinstance(gate, dict):
        notes.append(f"lane_terminal_check.py unreadable (rc={rc}): every boosted lane stays in the floor")
        gate = {"in_floor": list(boosted), "excluded_terminal": [], "degraded": list(boosted)}
    rc, out, err = _run("aspirations-read.sh", "--source", source, "--active")
    active = _json(rc, out) if rc == 0 else None
    if not isinstance(active, list):
        return {"failures": [f"aspirations-read.sh --active: rc={rc} {err.strip()[:200]}"]}
    asps = {a.get("id"): a for a in active if isinstance(a, dict)}
    for lane in dict.fromkeys(list(lanes) + list(boosted)):
        if lane in asps:
            continue
        rc, out, err = _run("aspirations-read.sh", "--source", source, "--id", lane)
        one = _json(rc, out) if rc == 0 else None
        if isinstance(one, list):
            one = one[0] if one else None
        if isinstance(one, dict) and "error" not in one:
            asps[lane] = one
        else:
            notes.append(f"{lane}: unreadable (rc={rc}); counted as 0 available")
    per_lane = {lane: sum(1 for g in (asps.get(lane) or {}).get("goals") or []
                          if isinstance(g, dict) and available(g, work_class))
                for lane in dict.fromkeys(list(lanes) + list(boosted))}
    res = decide(per_lane, lanes, gate.get("in_floor") or [], set(exempt), floor, high_water, cap)
    others = [l for l in boosted if l not in res["starved"] and l not in (gate.get("excluded_terminal") or [])]
    res.update(per_lane=per_lane, boosted=boosted, boosted_from=boosted_from,
               excluded_terminal=gate.get("excluded_terminal") or [],
               degraded=gate.get("degraded") or [], exempt=sorted(exempt),
               lane_floor=floor, high_water_mark=high_water, batch_cap=cap,
               work_class=work_class, aim=res["starved"] + others, notes=notes, failures=failures)
    table = ", ".join(f"{l}={per_lane[l]}" for l in per_lane)
    if res["verdict"] == "healthy":
        res["tick"] = (f"supply healthy: {res['total']} available >= {high_water}; "
                       f"per-lane {table}; no lane under floor {floor}")
    else:
        why = (f"starved {', '.join(f'{l}={per_lane[l]}' for l in res['starved'])} under floor {floor}"
               if res["starved"] else f"total {res['total']} under {high_water}")
        res["tick"] = f"supply thin: {why}; batch_target {res['batch_target']}; per-lane {table}"
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lanes", required=True)
    ap.add_argument("--lane-floor", type=int, required=True)
    ap.add_argument("--high-water", type=int, required=True)
    ap.add_argument("--batch-cap", type=int, required=True)
    ap.add_argument("--work-class")
    ap.add_argument("--exempt", default="")
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    a = ap.parse_args(argv)
    try:
        lanes, exempt = _lanes(a.lanes), _lanes(a.exempt)
    except ValueError as e:
        ap.error(str(e))
    if not lanes:
        ap.error("--lanes must name at least one asp-<digits> lane")
    res = govern(lanes, a.lane_floor, a.high_water, a.batch_cap, a.work_class, exempt, a.source)
    print(json.dumps(res, indent=2))
    return 1 if res.get("failures") else 0


if __name__ == "__main__":
    sys.exit(main())
