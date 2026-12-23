#!/usr/bin/env python3
"""experience-gate.py: learning-gate Phase 9.5-exp in one call.

For a deep outcome the gate asks the experience STORE (keyed by goal) whether
Phase 4.25 archived this goal's experience, and writes a recovery record when
it did not. The model used to run experience-read.sh, branch on the parsed
array, write the recovery .md and hand-build the experience-add.sh record.

Ask the store, not the pointer (g-115-4876): the old gate passed on a stale
active_context.experience_refs from an unrelated goal. And rc is not the
discriminator: a hit and a miss both exit 0 (a miss returns []), so the gate
branches on the parsed array.

Usage:
  experience-gate.sh --goal G --title T --category C --summary "<one line>"
                     [--outcome-class deep|routine]

Prints {"verdict", "goal_id", "experience_id", "detail"} where verdict is:
  skipped           outcome class is not deep; nothing read
  pass              the store already holds a record for the goal
  recovered         no record; recovery .md written and experience-add.sh succeeded
  recovery_refused  experience-add.sh refused (rc 3: a worker that does not hold
                    the goal's claim) or failed; the .md stays, the record does not
  read_failed       experience-read.sh failed or printed something that is not an
                    array; nothing written (a missing record never reads as a pass)
Exit 0 for every verdict; exit 2 for bad arguments.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _experience_dir():
    import _paths
    name = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    if not name:
        raise RuntimeError("no bound agent (MIND_AGENT / MIND_AGENT unset)")
    return Path(_paths.agent_dir(name)) / "experience"


def _content_path(p):
    try:
        return p.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(p)


def gate(goal, title, category, summary, outcome_class="deep", run=_run,
         exp_dir=None, now=None):
    res = {"verdict": None, "goal_id": goal, "experience_id": None, "detail": ""}
    if outcome_class != "deep":
        res.update(verdict="skipped", detail="outcome_class=%s" % outcome_class)
        return res
    rc, out, err = run("experience-read.sh", "--goal", goal)
    try:
        records = json.loads(out or "")
    except ValueError:
        records = None
    if rc != 0 or not isinstance(records, list):
        res.update(verdict="read_failed",
                   detail="experience-read.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
        return res
    if records:
        first = records[0] if isinstance(records[0], dict) else {}
        res.update(verdict="pass", experience_id=first.get("id"),
                   detail="%d record(s) for the goal" % len(records))
        return res
    exp_id = "exp-%s-recovery" % goal
    res["experience_id"] = exp_id
    try:
        d = exp_dir if exp_dir is not None else _experience_dir()
        d.mkdir(parents=True, exist_ok=True)
        md = d / ("%s.md" % exp_id)
        md.write_text(
            "- Goal: %s\n- Outcome: %s\n- Note: Recovery record — Phase 4.25 was skipped during "
            "execution.\n  Full reasoning trace not available.\n" % (title, summary),
            encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        res.update(verdict="recovery_refused", detail="recovery .md not written: %s" % exc)
        return res
    record = {
        "id": exp_id, "type": "goal_execution",
        "created": (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S"),
        "category": category, "summary": "Recovery: %s — %s" % (title, summary),
        "goal_id": goal, "tree_nodes_related": [], "verbatim_anchors": [],
        "content_path": _content_path(md),
    }
    rc, out, err = run("experience-add.sh", stdin=json.dumps(record))
    no_claim = '"no_claim"' in (out or "")
    if rc == 0 and not no_claim:
        res.update(verdict="recovered", detail="recovery record written")
    else:
        why = "worker without the goal's claim" if (rc == 3 or no_claim) else "experience-add.sh rc=%s" % rc
        res.update(verdict="recovery_refused",
                   detail="%s: %s" % (why, (err or out or "").strip()[:160]))
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--category", required=True)
    ap.add_argument("--summary", required=True, help="one-line outcome summary")
    ap.add_argument("--outcome-class", default="deep", choices=("deep", "routine"))
    a = ap.parse_args(argv)
    print(json.dumps(gate(a.goal, a.title, a.category, a.summary, a.outcome_class, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
