#!/usr/bin/env python3
"""decompose-stamp — the mechanical half of /decompose Step 5.

For every sub-goal the model writes, Step 5 stamped a fixed set of fields by
rule: the id `{parent_id}-{letter}`, depth, parent_goal, participants,
status, the `decomposition:{parent_id}` origin signal the origin-signal gate
requires, the three streak counters, `blocked_by` on the previous sibling when
the sub-goals run in sequence, and `closes_knowledge_debt` from the
working-memory knowledge_debt list. This command does that stamping and checks
the generation rules a script can check. Writing the sub-goals themselves --
title, description, category, skill (infer_skill) and verification -- stays
with the model.

INPUT: the sub-goals as a JSON list on stdin, each with at least title,
description, category, skill and verification {outcomes, checks,
preconditions}. A sub-goal may carry its own participants (when a user action
is needed) or blocked_by (to override the sequential chain).

CHECKS (exit 1, nothing printed as stamped): more than 5 sub-goals (rule 1:
split the parent first); a sub-goal with no skill (rule 2) or with empty
verification outcomes or checks (rule 4); a goal_completed_after precondition
without after_ref (g-115-2786 / rb-4371: it perma-blocks the sub-goal, and
validate_verification refuses it at filing anyway).

knowledge_debt matching reuses backfill-closes-knowledge-debt.py's rule:
case-insensitive, word-bounded, with -, _ and spaces treated alike, over title,
description, category and skill. If working memory cannot be read the field is
left empty and the output says so.

Exit: 0 stamped; 1 a check failed; 2 usage (stdin is not a JSON list).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import string
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

_spec = importlib.util.spec_from_file_location("backfill_ckd", SCRIPT_DIR / "backfill-closes-knowledge-debt.py")
_backfill = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_backfill)

MAX_SUB_GOALS = 5


def _run(script, *args, stdin=None):
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def debt_keys(run):
    """(keys, note): node_keys in working-memory knowledge_debt."""
    rc, out, err = run("wm-read.sh", "knowledge_debt", "--json")
    if rc != 0:
        return [], "knowledge_debt unreadable (wm-read.sh exit %s); closes_knowledge_debt left empty" % rc
    try:
        data = json.loads(out) if out.strip() and out.strip() != "null" else []
    except ValueError:
        return [], "knowledge_debt not JSON; closes_knowledge_debt left empty"
    keys = [d.get("node_key") for d in data if isinstance(d, dict) and d.get("node_key")]
    return keys, None


def problems(sub_goals):
    out = []
    if len(sub_goals) > MAX_SUB_GOALS:
        out.append("%d sub-goals: at most %d per pass, so split the parent first" % (len(sub_goals), MAX_SUB_GOALS))
    for i, sg in enumerate(sub_goals):
        name = sg.get("title") or "#%d" % (i + 1)
        if not sg.get("skill"):
            out.append("%s: no skill (each sub-goal maps to exactly one)" % name)
        v = sg.get("verification") or {}
        if not v.get("outcomes") or not v.get("checks"):
            out.append("%s: verification needs outcomes and checks" % name)
        for p in v.get("preconditions") or []:
            if isinstance(p, dict) and p.get("type") == "goal_completed_after" and not p.get("after_ref"):
                out.append("%s: goal_completed_after precondition without after_ref (use blocked_by)" % name)
    return out


def stamp(sub_goals, parent, depth, sequential, keys):
    norm = [(k, _backfill._normalize(k)) for k in keys]
    out, prev = [], None
    for letter, sg in zip(string.ascii_lowercase, sub_goals):
        g = dict(sg)
        g["id"] = "%s-%s" % (parent, letter)
        g["depth"] = depth
        g["parent_goal"] = parent
        g.setdefault("participants", ["agent"])
        g["status"] = "pending"
        g["origin_signal"] = "decomposition:%s" % parent
        g["achievedCount"] = 0
        g["currentStreak"] = 0
        g["longestStreak"] = 0
        if "blocked_by" not in sg:
            g["blocked_by"] = [prev] if sequential and prev else []
        g["closes_knowledge_debt"] = _backfill._match_goal_to_debts(g, norm)
        out.append(g)
        prev = g["id"]
    return out


def main(argv=None, run=None):
    ap = argparse.ArgumentParser(
        prog="decompose-stamp.sh",
        description="Stamp the model's sub-goals (JSON list on stdin) with id, depth, parent, origin signal, "
                    "streaks, sequential blocked_by and closes_knowledge_debt, after checking the generation rules.")
    ap.add_argument("--parent", required=True, help="the parent goal id")
    ap.add_argument("--depth", type=int, required=True, help="the sub-goals' depth (parent depth + 1)")
    ap.add_argument("--sequential", action="store_true", help="chain each sub-goal on the previous one")
    args = ap.parse_args(argv)
    try:
        sub_goals = json.loads(sys.stdin.read() or "[]")
    except ValueError as e:
        print("decompose-stamp: stdin is not JSON: %s" % e, file=sys.stderr)
        return 2
    if not isinstance(sub_goals, list) or not all(isinstance(s, dict) for s in sub_goals):
        print("decompose-stamp: stdin must be a JSON list of sub-goal objects", file=sys.stderr)
        return 2
    bad = problems(sub_goals)
    if bad:
        print(json.dumps({"stamped": [], "problems": bad}, indent=1, ensure_ascii=False))
        return 1
    keys, note = debt_keys(run or _run)
    result = {"stamped": stamp(sub_goals, args.parent, args.depth, args.sequential, keys), "problems": []}
    if note:
        result["note"] = note
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
