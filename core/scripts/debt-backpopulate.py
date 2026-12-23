#!/usr/bin/env python3
"""debt-backpopulate.py: state-update Step 8's knowledge-debt auto-detect fallback, in one call.

A goal may resolve a knowledge_debt it never declared at decomposition time. After the
deep tree write, Step 8 had the model read working-memory knowledge_debt, match the
node it just wrote, read the goal's closes_knowledge_debt, merge the node key in and
write the list back, so the classifier's semantic override (the next goal's Phase
4-post, or reflection) can see the link.

Usage: debt-backpopulate.sh --goal G --node <node.key> [--source world|agent]

Prints {"goal_id", "node", "matched", "already_listed", "written",
"closes_knowledge_debt", "errors"}:
  matched         a knowledge_debt entry carries this node_key
  already_listed  the goal's closes_knowledge_debt already names it (nothing written)
  written         the merged list was written with aspirations-update-goal.sh
Exit 0 always: this is a fallback signal, and a read failure is reported, never raised.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _json(run, script, *args):
    rc, out, err = run(script, *args)
    if rc != 0:
        raise RuntimeError("%s rc=%s: %s" % (script, rc, (err or out or "").strip()[:160]))
    try:
        return json.loads(out or "")
    except ValueError:
        raise RuntimeError("%s: not JSON (%d bytes)" % (script, len(out or "")))


def backpopulate(goal_id, node, source=None, run=_run):
    res = {"goal_id": goal_id, "node": node, "matched": False, "already_listed": False,
           "written": False, "closes_knowledge_debt": None, "errors": []}
    try:
        debt = _json(run, "wm-read.sh", "knowledge_debt", "--json")
    except RuntimeError as exc:
        res["errors"].append(str(exc))
        return res
    debt = debt if isinstance(debt, list) else []
    res["matched"] = any(isinstance(d, dict) and d.get("node_key") == node for d in debt)
    if not res["matched"]:
        return res
    try:
        rows = _json(run, "aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    except RuntimeError as exc:
        res["errors"].append(str(exc))
        return res
    rows = [r for r in (rows if isinstance(rows, list) else [rows])
            if isinstance(r, dict) and r.get("id") == goal_id
            and (source is None or r.get("source") in (None, source))]
    if not rows:
        res["errors"].append("goal %s not found" % goal_id)
        return res
    goal = rows[0]
    existing = goal.get("closes_knowledge_debt") or []
    if not isinstance(existing, list):
        existing = [existing]
    if node in existing:
        res.update(already_listed=True, closes_knowledge_debt=existing)
        return res
    updated = existing + [node]
    rc, out, err = run("aspirations-update-goal.sh", "--source", source or goal.get("source") or "world",
                       goal_id, "closes_knowledge_debt", json.dumps(updated))
    if rc == 0:
        res.update(written=True, closes_knowledge_debt=updated)
    else:
        res["errors"].append("aspirations-update-goal.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--node", required=True, help="the tree node key Step 8 just wrote")
    ap.add_argument("--source", default=None, choices=("world", "agent"))
    a = ap.parse_args(argv)
    print(json.dumps(backpopulate(a.goal, a.node, a.source, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
