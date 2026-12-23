#!/usr/bin/env python3
"""forge-ready-file.py: file the "Forge skill" goal for a forge-ready skill gap, in one call.

Two places file it: aspirations-spark Phase 6.5 (a gap met the criteria during
execution) and aspirations-evolve Step 9 (the evolve pass's forge check). Both
had the model run the same steps by hand: the readiness gate
(forge-gate-check.sh), two live-store dedup probes (exact origin_signal, then a
title probe for legacy datestamped variants), a hand-built goal body,
aspirations-add-goal.sh, a read-back with one retry (own-cloud can swallow a
write while echoing success), and a hand-built evolution-log row.

Choosing the target aspiration stays with the model (current, matching
category, or /create-aspiration) and arrives as --asp-id. The registry
cross-check (`gap_ref` in forged-skills.yaml) is part of the gate.

Usage:
  forge-ready-file.sh --gap-id G --procedure-name N --source world|agent --asp-id A
      --details TEXT --trigger-reason R [--gate-checked]

--gate-checked skips the per-gap gate when the caller already saw this gap PASS
or WAIVED (evolve runs `forge-gate-check.sh --all` once per pass).

Every suppression fails CLOSED (guard-487): a probe that errors skips the
filing, since a missed filing re-detects on the next encounter and a cross-box
duplicate does not self-heal.

Prints one JSON object on stdout, exit 0:
  {"filed": bool, "goal_id": id|null,
   "skipped_reason": null|"gate_block"|"gate_unknown"|"duplicate"|"probe_error"|"add_failed"|"readback_failed",
   "detail": ...}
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
# Every non-terminal status. Intake parks a new goal as candidate, so a shorter
# tuple hides duplicates and makes the read-back fail on a goal that was filed.
OPEN = ("pending", "in-progress", "candidate", "blocked")


class Skip(Exception):
    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def signal(gap_id):
    return "idea:forge-ready-%s" % gap_id


def _probe(run, *args):
    rc, out, err = run("aspirations-query.sh", *args)
    if rc != 0:
        raise Skip("probe_error", "aspirations-query.sh %s exit %s: %s"
                   % (" ".join(args), rc, (err or "").strip()[:120]))
    try:
        rows = json.loads(out or "")
    except ValueError:
        raise Skip("probe_error", "aspirations-query.sh %s: not JSON" % " ".join(args))
    if not isinstance(rows, list):
        raise Skip("probe_error", "aspirations-query.sh %s: not a list" % " ".join(args))
    return [r for r in rows if isinstance(r, dict)]


def goal_body(gap_id, procedure_name):
    return {
        "title": "Forge skill: %s" % procedure_name,
        "skill": "/forge-skill",
        "args": "skill %s" % gap_id,
        "priority": "MEDIUM",
        "origin_signal": signal(gap_id),  # canonical, NO datestamp suffix
        "verification": {"outcomes": [
            "Gap %s disposition recorded on the gap: forged, satisfied-by-extension or dismissed"
            % gap_id]},
    }


def _add(run, source, asp_id, body):
    rc, out, err = run("aspirations-add-goal.sh", "--source", source, asp_id, stdin=json.dumps(body))
    if rc != 0:
        raise Skip("add_failed", "aspirations-add-goal.sh exit %s: %s"
                   % (rc, (err or out or "").strip()[:160]))
    try:
        rec = json.loads(out or "")
        return rec.get("id") if isinstance(rec, dict) else None
    except ValueError:
        return None


def _read_back(run, gap_id):
    rows = _probe(run, "--goal-field", "origin_signal", signal(gap_id))
    return next((r.get("goal_id") or r.get("id") for r in rows if r.get("status") in OPEN), None)


def file_goal(a, run=_run, now=None):
    if not a.gate_checked:
        rc, out, err = run("forge-gate-check.sh", a.gap_id)
        if rc == 1:
            raise Skip("gate_block", (out or err or "").strip()[:200])
        if rc != 0:
            raise Skip("gate_unknown", "forge-gate-check.sh exit %s" % rc)
    for probe in (("--goal-field", "origin_signal", signal(a.gap_id)),
                  ("--title-contains", "Forge skill: %s" % a.procedure_name)):
        hit = [r for r in _probe(run, *probe) if r.get("status") in OPEN]
        if hit:
            raise Skip("duplicate", hit[0].get("goal_id") or hit[0].get("id"))
    body = goal_body(a.gap_id, a.procedure_name)
    gid = _add(run, a.source, a.asp_id, body)
    back = _read_back(run, a.gap_id)
    if not back:
        gid = _add(run, a.source, a.asp_id, body) or gid
        back = _read_back(run, a.gap_id)
        if not back:
            raise Skip("readback_failed", "added twice; neither reads back on origin_signal")
    row = {"date": (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S"), "event": "forge-ready",
           "details": a.details, "trigger_reason": a.trigger_reason}
    rc, out, err = run("evolution-log-append.sh", stdin=json.dumps(row))
    res = {"filed": True, "goal_id": back or gid, "skipped_reason": None}
    if rc != 0:
        res["detail"] = "evolution-log-append.sh exit %s (goal filed)" % rc
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gap-id", required=True)
    ap.add_argument("--procedure-name", required=True)
    ap.add_argument("--source", required=True, choices=["world", "agent"])
    ap.add_argument("--asp-id", required=True)
    ap.add_argument("--details", required=True)
    ap.add_argument("--trigger-reason", required=True)
    ap.add_argument("--gate-checked", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = file_goal(a, run)
    except Skip as s:
        res = {"filed": False, "goal_id": None, "skipped_reason": s.reason, "detail": s.detail}
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
