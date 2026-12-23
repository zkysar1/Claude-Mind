#!/usr/bin/env python3
"""user-push-step.py: gather Step 8.77's inputs and return user-push-classify's verdict.

user-push-classify.py decides whether a finished goal is worth pushing to the
user, and stays pure on purpose: it reads nothing itself. The gathering was
left to the model, on every deep iteration: `wm-read.sh suppress_user_push`,
`wm-read.sh notification_log`, the goal's title, category and created_at, the
agent name, and a hand-built INPUT_JSON. This script does the gathering and
calls the same classify() on the result, so the verdict is unchanged and the
classifier stays pure and pinned.

Usage:
  user-push-step.sh --goal-id G --outcome-class deep|routine --succeeded true|false
      [--insight-text T | --insight-file F]

Reads the goal through `aspirations-query.sh --goal-field id G --full`; prefers
the world-queue row when the id exists in both queues, as Step 8.77's goal is
the one just closed. Prints user-push-classify's verdict JSON on stdout, plus
"inputs_unread": [...] naming any input it could not read (passed as null,
exactly as an unset slot would be). Exit 0, except 2 on bad arguments.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _load_classifier():
    spec = importlib.util.spec_from_file_location("user_push_classify",
                                                  SCRIPT_DIR / "user-push-classify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.classify


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def _wm_slot(run, slot, unread):
    """The slot's raw value, or None when unset; None plus a note when unreadable."""
    rc, out, _ = run("wm-read.sh", slot)
    if rc != 0:
        unread.append(slot)
        return None
    text = (out or "").strip()
    if not text or text == "null":
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text  # a scalar slot written by hand, e.g. the string true


def _goal(run, goal_id, unread):
    rc, out, _ = run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    try:
        rows = json.loads(out or "") if rc == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list) or not rows:
        unread.append("goal")
        return {}
    rows = sorted((r for r in rows if isinstance(r, dict)),
                  key=lambda r: r.get("source") != "world")
    return rows[0] if rows else {}


def gather(goal_id, outcome_class, succeeded, insight_text, run=_run, agent=None):
    unread = []
    g = _goal(run, goal_id, unread)
    payload = {
        "outcome_class": outcome_class,
        "goal_succeeded": succeeded,
        "goal": {"title": g.get("title"), "category": g.get("category"),
                 "created_at": g.get("created_at")},
        "insight_text": insight_text,
        "suppress_user_push": _wm_slot(run, "suppress_user_push", unread),
        "notification_log": _wm_slot(run, "notification_log", unread),
        "agent_name": agent if agent is not None else (
            os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""),
    }
    return payload, unread


def main(argv=None, run=_run, classify=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal-id", required=True)
    ap.add_argument("--outcome-class", required=True, choices=["deep", "routine"])
    ap.add_argument("--succeeded", required=True, choices=["true", "false"])
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--insight-text", default=None)
    grp.add_argument("--insight-file", default=None)
    args = ap.parse_args(argv)
    insight = args.insight_text
    if args.insight_file:
        try:
            insight = Path(args.insight_file).read_text(encoding="utf-8")
        except OSError as e:
            ap.error("cannot read --insight-file: %s" % e)
    payload, unread = gather(args.goal_id, args.outcome_class, args.succeeded == "true",
                             insight, run)
    verdict = (classify or _load_classifier())(payload)
    verdict["inputs_unread"] = unread
    print(json.dumps(verdict, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
