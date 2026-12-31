#!/usr/bin/env python3
"""precheck-flag-apply.py: file the goals precheck Phase 0.5.0's run-all flags ask for.

`precheck-eval.sh run-all --apply` detects; for three flags the model then filed goals
by hand from the run-all JSON:
  temp-pressure:temp_drain_needed  results.temp-pressure.suggested_goal, verbatim (incl.
                                   intended_agent, the temp OWNER: /drain-temp is bound-
                                   agent-scoped, g-115-2979 / rb-3876) into the agent's own
                                   maintenance home (_home: asp-001 as seeded, --source agent;
                                   the world asp-001 is often retired, g-115-7347).
                                   precheck-eval already suppresses
                                   it while an open drain goal exists.
  cycles:cycles_detected           one Investigate goal per results.cycles.cycles[]
                                   entry, shaped by entry.reason (repeated_failure /
                                   zero_learning_velocity).
  accuracy:accuracy_low            one Investigate goal naming
                                   results.accuracy.worst_strategies.
The Investigate goals go to the same home with an exact origin_signal dedup
(detector:precheck-cycles:<asp-id>:<reason>, detector:precheck-accuracy) against
pending/in-progress goals, so a flag that re-fires every pass files one goal, not one
per pass. The prose named no dedup at all.

Not here, on purpose: user-goals:reclassifiable_user_goals stays with the model.
Dropping `user` from participants on a keyword match is the reclaim anti-pattern
(.claude/rules/reclaim-routed-work.md: removing the human is not reversible).

Two modes:
  --run   run `precheck-eval.sh run-all --apply` itself and print its JSON unchanged,
          with one added top-level key "flag_apply" holding this script's result. The
          digest calls this in place of the bare run-all, so run-all runs once.
  stdin   apply to a run-all JSON given on stdin; prints only the result.
Result: {"filed": [...], "exists": [...], "errors": [...]}. A dedup probe that cannot be
read files nothing for that goal (fail closed). Exit 0; exit 2 when the run-all JSON
cannot be read (with --run, run-all's own exit code is passed through when non-zero).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

OPEN = "candidate,pending,in-progress,blocked"  # these goals park at birth, and the accuracy title holds a number
CYCLE_SHAPE = {
    "repeated_failure": ("its recent goals keep failing in the same way",
                         "Find the shared cause of the repeated failures before filing more goals here."),
    "zero_learning_velocity": ("its recent goals produced no tree, reasoning-bank or guardrail encoding",
                               "Find why the work is not producing learning: wrong goal shape, missing "
                               "encoding, or work that should be retired."),
}


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def _exists(run, signal):
    rc, out, err = run("aspirations-query.sh", "--goal-status", OPEN, "--goal-field", "origin_signal", signal)
    if rc != 0:
        raise RuntimeError("aspirations-query.sh rc=%s: %s" % (rc, (err or "").strip()[:160]))
    rows = json.loads(out or "")
    if not isinstance(rows, list):
        raise RuntimeError("aspirations-query.sh: expected a JSON array")
    return bool(rows)


def _home():
    """This agent's own maintenance aspiration:  as seeded, or the live one after it."""
    try:
        from _escalation_target import agent_home
        from _paths import AGENT_DIR
        return agent_home(AGENT_DIR)
    except Exception:  # noqa: BLE001  fallback: the id init-agent.sh seeds
        return "asp-001"


def _add(run, goal):
    rc, out, err = run("aspirations-add-goal.sh", _home(), "--source", "agent", stdin=json.dumps(goal))
    if rc != 0:
        raise RuntimeError("aspirations-add-goal.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    try:
        rec = json.loads(out or "")
    except ValueError:
        return ""
    return str(rec.get("id") or rec.get("goal_id") or "") if isinstance(rec, dict) else ""


def cycle_goal(c):
    why, ask = CYCLE_SHAPE.get(c.get("reason"), ("it is cycling", "Find why it is cycling."))
    titles = "; ".join(t for t in (c.get("recent_goal_titles") or []) if t)
    return {
        "title": "Investigate: %s %s cycling (%s)" % (c.get("aspiration_id"), c.get("title") or "", c.get("reason")),
        "priority": "MEDIUM", "participants": ["agent"],
        "category": c.get("category") or "framework-architecture",
        "origin_signal": "detector:precheck-cycles:%s:%s" % (c.get("aspiration_id"), c.get("reason")),
        "description": "precheck cycles flagged %s (%s queue): %s. %s Recent goals: %s."
                       % (c.get("aspiration_id"), c.get("source") or "agent", why, ask, titles or "none listed"),
    }


def accuracy_goal(a):
    worst = a.get("worst_strategies") or []
    return {
        "title": "Investigate: hypothesis accuracy low (%s%%)" % a.get("accuracy_pct"),
        "priority": "MEDIUM", "participants": ["agent"], "category": "framework-architecture",
        "origin_signal": "detector:precheck-accuracy",
        "description": "precheck accuracy flagged accuracy_low: %s. Worst strategies (under 40%%, n>=3): %s. "
                       "Find what these strategies get wrong and correct or retire them."
                       % (a.get("summary") or "", ", ".join(worst) or "none named (the low rate is spread)"),
    }


def apply(report, run=_run):
    res = {"filed": [], "exists": [], "errors": []}
    flags = set(report.get("flags") or [])
    results = report.get("results") or {}

    def one(label, goal, signal=None):
        try:
            if signal and _exists(run, signal):
                res["exists"].append(label)
                return
            gid = _add(run, goal)
            res["filed"].append({"what": label, "goal_id": gid})
        except (RuntimeError, ValueError) as e:
            res["errors"].append("%s: %s" % (label, e))

    if "temp-pressure:temp_drain_needed" in flags:
        sg = (results.get("temp-pressure") or {}).get("suggested_goal")
        if isinstance(sg, dict) and sg:
            one("temp_drain", sg)
        else:
            res["errors"].append("temp_drain: flag set but no suggested_goal")
    if "cycles:cycles_detected" in flags:
        for c in (results.get("cycles") or {}).get("cycles") or []:
            if isinstance(c, dict) and c.get("aspiration_id"):
                g = cycle_goal(c)
                one("cycle %s" % c["aspiration_id"], g, g["origin_signal"])
    if "accuracy:accuracy_low" in flags:
        g = accuracy_goal(results.get("accuracy") or {})
        one("accuracy", g, g["origin_signal"])
    return res


def main(argv=None, run=_run, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--run", action="store_true", help="run precheck-eval.sh run-all --apply first")
    a = ap.parse_args(argv)
    if a.run:
        rc, out, err = run("precheck-eval.sh", "run-all", "--apply")
        if err:
            sys.stderr.write(err)
        try:
            report = json.loads(out or "")
        except ValueError:
            report = None
        if not isinstance(report, dict):
            sys.stdout.write(out or "")
            print(json.dumps({"flag_apply": {"errors": ["run-all rc=%s gave no JSON object" % rc]}}))
            return rc or 2
        report["flag_apply"] = apply(report, run)
        print(json.dumps(report))
        return rc
    raw = stdin if stdin is not None else sys.stdin.read()
    try:
        report = json.loads(raw or "")
    except ValueError as e:
        print(json.dumps({"errors": ["stdin is not the run-all JSON: %s" % e]}))
        return 2
    if not isinstance(report, dict):
        print(json.dumps({"errors": ["stdin must be the run-all JSON object"]}))
        return 2
    print(json.dumps(apply(report, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
