#!/usr/bin/env python3
"""pre-claim-precondition-check.py: the pre-claim structured precondition re-check, in one call.

aspirations-execute re-evaluates a goal's structured preconditions just after
claiming it, to catch the selector-to-claim race (another agent finished a
dependency, a pipeline produced output). When one fails, the goal is deferred
with `precondition_unmet:<ids>` (which precondition-defer-recheck.py clears
once the predicate flips) and its claim is released. The model used to do all
of it by hand: run predicate-eval.sh, pick the failed ids out of its JSON, run
aspirations-update-goal.sh twice (defer_reason, then defer_reason_set_at with
a hand-run date) and aspirations-release.sh.

Usage: pre-claim-precondition-check.sh --goal G --source world|agent

Prints one JSON object on stdout and exits 0:
  {"verdict": "pass"}                        all passed (no structured preconditions included)
  {"verdict": "not_found"}                   predicate-eval exit 2: warn and proceed
  {"verdict": "deferred", "failed_ids": [...]}
  {"verdict": "error", "failed_ids": [...], "errors": [...]}
On a failure the release ALWAYS runs, with --source, even if a defer write
failed: aspirations-release.sh defaults to the world queue, so a sourceless
release of an agent goal leaves the agent-side claim held (MAC14), and a held
claim is worse than an undeferred goal, which the selector filters on its
failing preconditions anyway.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)
    return proc.returncode, proc.stdout, proc.stderr


def failed_ids(results):
    return [str(r.get("predicate_id") or r.get("type")) for r in results
            if isinstance(r, dict) and not r.get("passed")]


def check(goal_id, source, run=_run, now=None):
    rc, out, err = run("predicate-eval.sh", "--goal", goal_id, "--types", "structured")
    if rc == 0:
        return {"verdict": "pass"}
    if rc == 2:
        return {"verdict": "not_found"}
    if rc != 1:
        return {"verdict": "error", "failed_ids": [],
                "errors": ["predicate-eval.sh exit %s: %s" % (rc, (err or "").strip()[:160])]}
    try:
        results = json.loads(out or "").get("results") or []
    except (ValueError, AttributeError):
        results = []
    ids = failed_ids(results) or ["unparsed"]
    stamp = (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S")
    errors = []
    for args in (("--source", source, goal_id, "defer_reason", "precondition_unmet:" + ",".join(ids)),
                 ("--source", source, goal_id, "defer_reason_set_at", stamp)):
        rc2, o2, e2 = run("aspirations-update-goal.sh", *args)
        if rc2 != 0:
            errors.append("aspirations-update-goal.sh %s exit %s: %s"
                          % (args[3], rc2, (e2 or o2 or "").strip()[:160]))
    # Runs aspirations-release.sh {goal.id} --source {source}, whatever happened above.
    rc3, o3, e3 = run("aspirations-release.sh", goal_id, "--source", source)
    if rc3 != 0:
        errors.append("aspirations-release.sh exit %s: %s" % (rc3, (e3 or o3 or "").strip()[:160]))
    if errors:
        return {"verdict": "error", "failed_ids": ids, "errors": errors}
    return {"verdict": "deferred", "failed_ids": ids}


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", required=True, choices=["world", "agent"])
    args = ap.parse_args(argv)
    print(json.dumps(check(args.goal, args.source, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
