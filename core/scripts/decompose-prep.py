#!/usr/bin/env python3
"""decompose-prep.py — the lookup half of /decompose, Steps 1, 1.5 and 4.

Before this script the skill had the model read the whole active-aspirations
dump to find one goal, scan every goal in it for children of that goal, fall
back to a per-id read of the parent aspiration for children parked in a paused
one, decide the Step 1.5 no-op, and map the goal's keywords to the context it
should load. All of that is lookup. This script does it and prints one JSON
object, so the dump never enters the model's context.

  decompose-prep.sh <goal-id> [--source world|agent]

Prints:
  goal          the goal record (or null)
  aspiration    {id, title, status} of the aspiration holding it
  route         one of
                  not_found              the goal is in neither read
                  noop_live_children     status decomposed and at least one
                                         child is pending, in-progress or
                                         blocked: Step 1.5 returns
                  redecompose            status decomposed and every child is
                                         terminal (or none was found): go on
                                         to Step 2
                  evaluate               any other status: go on to Step 2
  noop_line     the Step 1.5 terminal echo text, on noop_live_children
  children      [{id, status, title, aspiration}] — a child is a goal whose
                parent_goal is this goal, or, with no parent_goal, whose
                origin_signal is exactly "decomposition:<goal-id>" (the rule
                _decomposed_dependents.py uses)
  live_children ids of the pending, in-progress or blocked children
  dependents    non-terminal goals outside the children whose blocked_by
                names this goal: the goals Step 6.2 must re-point
  context_reads the Step 4 table rows whose keywords appear in the goal's
                title or description, with the reads each names
  context_needed the goal's own context_needed list, for the model to read
  signals       facts for Steps 2 and 3, never a verdict: has_verification,
                title_has_and, vague_verbs, blocked_by_open (open blockers),
                participants. Primitiveness and compound detection stay with
                the model.

Children and dependents are looked up in the active dump and, when the
goal's aspiration is not active, in a per-id read of that aspiration (a child
parked in a paused aspiration is invisible to --active, g-115-2604).

Exit: 0 ok (any route); 1 a read failed; 2 usage.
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
from _goal_census import TERMINAL_STATUSES  # noqa: E402

LIVE = ("pending", "in-progress", "blocked")
# Step 4 of decompose/SKILL.md, row for row.
CONTEXT_TABLE = (
    (("discover", "explore", "find"),
     ["pipeline-read.sh --counts", "world/knowledge/tree/_tree.yaml"]),
    (("evaluate", "score", "predict"),
     ["core/config/profile.yaml", "pipeline-read.sh --stage discovered"]),
    (("research", "learn", "document"),
     ["world/knowledge/tree/_tree.yaml"]),
    (("review", "accuracy", "resolve"),
     ["pipeline-read.sh --stage active", "pipeline-read.sh --stage resolved",
      "pipeline-read.sh --stage archived"]),
    (("reflect", "pattern", "learn"),
     ["world/knowledge/patterns/", "agents/<agent>/journal/ (most recent)"]),
    (("evolve", "strategy", "adjust"),
     ["aspirations-read.sh --active", "meta/meta-knowledge/_index.yaml"]),
)
VAGUE_VERBS = ("establish", "build", "improve", "set up")
GOAL_ID_RE = re.compile(r"^g-(\d+)-")


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name>; returns (rc, stdout, stderr)."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
        input=stdin, capture_output=True, text=True, timeout=300,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _as_list(value):
    if isinstance(value, str):
        return [value] if value else []
    return value if isinstance(value, list) else []


def _asp_id_for(goal_id):
    m = GOAL_ID_RE.match(goal_id or "")
    return f"asp-{m.group(1)}" if m else None


def _read(*argv):
    rc, out, err = _run("aspirations-read.sh", *argv)
    if rc != 0:
        return None, f"aspirations-read.sh {' '.join(argv)}: rc={rc} {err.strip()[:200]}"
    try:
        return json.loads(out), None
    except ValueError:
        return None, f"aspirations-read.sh {' '.join(argv)}: output is not JSON"


def _goals(asps):
    for asp in asps:
        for g in asp.get("goals") or []:
            if isinstance(g, dict) and g.get("id"):
                yield asp, g


def _words(text):
    return set(re.findall(r"[a-z]+", (text or "").lower()))


def context_reads(goal):
    text = f"{goal.get('title') or ''} {goal.get('description') or ''}"
    words = _words(text)
    rows = []
    for keys, reads in CONTEXT_TABLE:
        hit = [k for k in keys if any(w == k or w.startswith(k) for w in words)]
        if hit:
            rows.append({"keywords": hit, "reads": reads})
    return rows


def signals(goal, by_id):
    title = (goal.get("title") or "").lower()
    ver = goal.get("verification")
    has_ver = bool(isinstance(ver, dict) and (ver.get("outcomes") or ver.get("checks"))) \
        or bool(goal.get("desiredEndState") or goal.get("completion_check"))
    open_blockers = [b for b in _as_list(goal.get("blocked_by"))
                     if (by_id.get(b) or {}).get("status") not in TERMINAL_STATUSES]
    return {"has_verification": has_ver,
            "title_has_and": bool(re.search(r"\band\b", title)),
            "vague_verbs": [v for v in VAGUE_VERBS if re.search(rf"\b{v}", title)],
            "blocked_by_open": open_blockers,
            "participants": _as_list(goal.get("participants"))}


def prep(goal_id, source=None):
    src = ["--source", source] if source else []
    active, err = _read(*src, "--active")
    if err:
        return {"failures": [err]}
    asps = [a for a in active if isinstance(a, dict)] if isinstance(active, list) else []
    found = next(((a, g) for a, g in _goals(asps) if g["id"] == goal_id), None)
    asp_id = found[0].get("id") if found else _asp_id_for(goal_id)
    if asp_id and not any(a.get("id") == asp_id for a in asps):
        one, err = _read(*src, "--id", asp_id)
        if err is None and isinstance(one, dict):
            asps.append(one)
            if found is None:
                found = next(((a, g) for a, g in _goals([one]) if g["id"] == goal_id), None)
    res = {"goal_id": goal_id, "failures": []}
    if found is None:
        res.update(route="not_found", goal=None, aspiration=None)
        return res
    asp, goal = found
    by_id = {g["id"]: g for _a, g in _goals(asps)}
    origin = f"decomposition:{goal_id}"
    children = [
        {"id": g["id"], "status": g.get("status"), "title": g.get("title"), "aspiration": a.get("id")}
        for a, g in _goals(asps)
        if g["id"] != goal_id and (
            g.get("parent_goal") == goal_id
            or (not g.get("parent_goal") and str(g.get("origin_signal") or "").strip() == origin))
    ]
    child_ids = {c["id"] for c in children}
    live = [c["id"] for c in children if c["status"] in LIVE]
    dependents = [g["id"] for _a, g in _goals(asps)
                  if g["id"] != goal_id and g["id"] not in child_ids
                  and g.get("status") not in TERMINAL_STATUSES
                  and goal_id in _as_list(g.get("blocked_by"))]
    if goal.get("status") == "decomposed":
        route = "noop_live_children" if live else "redecompose"
    else:
        route = "evaluate"
    res.update(route=route, goal=goal,
               aspiration={"id": asp.get("id"), "title": asp.get("title"), "status": asp.get("status")},
               children=children, live_children=live, dependents=dependents,
               context_reads=context_reads(goal),
               context_needed=_as_list(goal.get("context_needed")),
               signals=signals(goal, by_id))
    if route == "noop_live_children":
        res["noop_line"] = (f"decompose no-op — {goal_id} already decomposed into "
                            f"{len(live)} live children: {', '.join(live)}")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("goal_id")
    ap.add_argument("--source", choices=("world", "agent"))
    a = ap.parse_args(argv)
    res = prep(a.goal_id, a.source)
    print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    return 1 if res.get("failures") else 0


if __name__ == "__main__":
    sys.exit(main())
