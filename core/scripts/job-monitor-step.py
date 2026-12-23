#!/usr/bin/env python3
"""job-monitor-step.py — one tick of a recurring goal that watches a background job.

A skill that launches a long background job files a recurring monitor goal
and registers the job with background-jobs.sh. Each tick of that goal used
to be a model walking the same decision tree: find the job id on the goal,
check the registry, and branch. This script walks the tree; the skill reads
the route and does only the domain parts (collecting output, reading an
off-box snapshot).

  route <goal-id> [--source world|agent] [--origin-prefix P] [--title-prefix T]
      Reads the goal (its aspiration by id), finds the job id in three
      carriers, in order:
        1. diagnostic_context.monitor_job_id
        2. origin_signal after --origin-prefix
        3. title after --title-prefix
      (A `metadata` field is never read: the goal-field allowlist makes it
      unwritable, so reading it routes every healthy monitor to the orphan arm.)
      Then runs `background-jobs.sh check --id <job>` and returns one route:
        no_job_id           none of the carriers held a job id
        running             the job is alive (also check-complete exit 1)
        completed           finished and passed the output-sanity gate
        unmeasured          check-complete exit 3: this box has no liveness
                            tool; a zero signal both ways, touch nothing
        failed              "failed" or "unknown"; carries fail_kind
                            (output-gate when output_check_failures is set,
                            else runtime) and fail_detail
        not_found_here      no registry row, and diagnostic_context.registry_owner
                            names this box and agent ($MIND_AGENT@hostname,
                            case-insensitive): a real orphan
        not_found_elsewhere no registry row, and the owner is another box, another
                            agent or unrecorded: this box's registry says nothing
                            about the job, so nothing may be retired
      Each route carries `retire` (whether the skill should retire the
      monitor after its own steps) and the check result. Read-only.

  retire <goal-id> [--source world|agent] [--job-id J] [--deregister]
         [--note-marker M --note TEXT]
         [--investigate ASP --fail-kind K --fail-detail D --elapsed H [--label L]]
      Ends the monitor: optionally appends a progress_note (written first,
      so the close says which branch fired, guard-6012), deregisters the job,
      sets recurring false, and clears interval_hours and lastAchievedAt
      (left set, the goal is in the recurring-shape corruption pattern that
      find_shape_recurring_corrupted recovers, rb-295). Each field write is
      retried once. With --investigate, files the HIGH Investigate goal for a
      failed run into ASP, with the kind and detail in its description: title
      "Investigate: <label> run <job> failed (<kind>)", origin_signal
      "investigate:<label>-<job>-<kind>" (the shape the processor monitor used).

Exit: 0 ok; 1 a read failed (route) or a write still failed after its retry
(retire), and `failures` says which; 2 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

GOAL_RE = re.compile(r"g-(\d+)-\d+")
RETIRE_FIELDS = (("recurring", "false"), ("interval_hours", "null"), ("lastAchievedAt", "null"))


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> through bash, from the project root."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv], input=stdin,
        capture_output=True, text=True, timeout=300, cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _json(out):
    try:
        return json.loads(out) if out and out.strip() else None
    except ValueError:
        return None


def here():
    return f"{os.environ.get('MIND_AGENT', '')}@{socket.gethostname()}"


def read_goal(goal_id, source):
    m = GOAL_RE.fullmatch(goal_id)
    if not m:
        return None, f"not a goal id: {goal_id}"
    asp_id = f"asp-{m.group(1)}"
    rc, out, err = _run("aspirations-read.sh", "--source", source, "--id", asp_id)
    asp = _json(out) if rc == 0 else None
    if not isinstance(asp, dict) or "goals" not in asp:
        return None, f"aspirations-read.sh --id {asp_id} failed (rc {rc}): {(err or out or '').strip()[:200]}"
    for g in asp.get("goals") or []:
        if g.get("id") == goal_id:
            return g, None
    return None, f"{goal_id} not in {asp_id}"


def job_id_of(goal, origin_prefix, title_prefix):
    dc = goal.get("diagnostic_context")
    if isinstance(dc, dict) and str(dc.get("monitor_job_id") or "").strip():
        return str(dc["monitor_job_id"]).strip(), "diagnostic_context.monitor_job_id"
    for field, prefix in (("origin_signal", origin_prefix), ("title", title_prefix)):
        text = str(goal.get(field) or "")
        if prefix and prefix in text:
            tail = text.split(prefix, 1)[1].split()
            if tail and tail[0].strip():
                return tail[0].strip(), field
    return None, None


def route(goal_id, source="world", origin_prefix=None, title_prefix=None):
    res = {"goal_id": goal_id, "failures": []}
    goal, err = read_goal(goal_id, source)
    if err:
        res["failures"].append(err)
        return res
    job, carrier = job_id_of(goal, origin_prefix, title_prefix)
    res.update(job_id=job, carrier=carrier)
    if not job:
        res.update(route="no_job_id", retire=True,
                   line="Monitor goal carries no monitor_job_id in any of the 3 carriers")
        return res
    rc, out, err = _run("background-jobs.sh", "check", "--id", job)
    chk = _json(out)
    if not isinstance(chk, dict) or "status" not in chk:
        res["failures"].append(f"background-jobs.sh check --id {job} unreadable (rc {rc}): {(err or out or '').strip()[:200]}")
        return res
    res["check"] = chk
    status = chk.get("status")
    res["elapsed_hours"] = chk.get("elapsed_hours")
    if status == "running":
        res.update(route="running", retire=False)
    elif status == "completed":
        res.update(route="completed", retire=True)
    elif status == "unmeasured":
        res.update(route="unmeasured", retire=False,
                   line="liveness UNMEASURED on this box (check-complete exit 3: no liveness tool), not a failure")
    elif status in ("failed", "unknown"):
        gate = chk.get("output_check_failures")
        res.update(route="failed", retire=True, fail_kind="output-gate" if gate else "runtime",
                   fail_detail=gate if gate else "see the job's own status and logs")
    elif status == "not_found":
        dc = goal.get("diagnostic_context")
        owner = str(dc.get("registry_owner") or "").strip() if isinstance(dc, dict) else ""
        me = here()
        res.update(registry_owner=owner or None, here=me)
        if owner and owner.lower() == me.lower():
            res.update(route="not_found_here", retire=True,
                       note_marker=f"monitor-not-found-{job}",
                       note=f"MONITOR not_found on {me}: no registry row for {job}; retired as orphaned")
        else:
            res.update(route="not_found_elsewhere", retire=False,
                       line="this box's registry is a zero signal for a job launched elsewhere")
    else:
        res["failures"].append(f"unexpected check status {status!r}")
    return res


def _set(goal_id, source, field, value):
    for _ in range(2):
        rc, out, err = _run("aspirations-update-goal.sh", "--source", source, goal_id, field, value)
        if rc == 0 and "REFUSED" not in (err or "") and "FAILED" not in (err or ""):
            return None
    return f"{field} {value}: rc {rc}: {(err or out or '').strip()[:200]}"


def retire(goal_id, source="world", job_id=None, deregister=False, note_marker=None, note=None,
           investigate=None, fail_kind=None, fail_detail=None, elapsed=None, label="job"):
    res = {"goal_id": goal_id, "done": [], "failures": []}
    if note_marker and note:
        rc, out, err = _run("goal-field-append.sh", "--source", source, goal_id, "progress_note", note_marker, note)
        (res["done"] if rc == 0 else res["failures"]).append(
            "progress_note" if rc == 0 else f"progress_note: rc {rc}: {(err or out or '').strip()[:200]}")
    if deregister and job_id:
        rc, out, err = _run("background-jobs.sh", "deregister", "--id", job_id)
        (res["done"] if rc == 0 else res["failures"]).append(
            f"deregister {job_id}" if rc == 0 else f"deregister {job_id}: rc {rc}: {(err or out or '').strip()[:200]}")
    for field, value in RETIRE_FIELDS:
        fail = _set(goal_id, source, field, value)
        if fail:
            res["failures"].append(fail)
        else:
            res["done"].append(f"{field}={value}")
    if investigate:
        kind = fail_kind or "runtime"
        payload = {
            "title": f"Investigate: {label} run {job_id} failed ({kind})",
            "description": f"Kind: {kind}. Details: {fail_detail or 'see the job status and logs'}. "
                           f"Job elapsed: {elapsed}h. Filed by the monitor goal {goal_id}.",
            "status": "pending",
            "priority": "HIGH",
            "origin_signal": f"investigate:{label}-{job_id}-{kind}",
        }
        rc, out, err = _run("aspirations-add-goal.sh", "--source", source, investigate,
                            stdin=json.dumps(payload))
        (res["done"] if rc == 0 else res["failures"]).append(
            f"investigate goal in {investigate}" if rc == 0
            else f"aspirations-add-goal.sh {investigate}: rc {rc}: {(err or out or '').strip()[:200]}")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="job-monitor-step")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("route")
    r.add_argument("goal_id")
    r.add_argument("--source", default="world", choices=("world", "agent"))
    r.add_argument("--origin-prefix")
    r.add_argument("--title-prefix")
    t = sub.add_parser("retire")
    t.add_argument("goal_id")
    t.add_argument("--source", default="world", choices=("world", "agent"))
    t.add_argument("--job-id")
    t.add_argument("--deregister", action="store_true")
    t.add_argument("--note-marker")
    t.add_argument("--note")
    t.add_argument("--investigate")
    t.add_argument("--fail-kind")
    t.add_argument("--fail-detail")
    t.add_argument("--elapsed")
    t.add_argument("--label", default="job")
    a = ap.parse_args(argv)
    if not GOAL_RE.fullmatch(a.goal_id):
        ap.error(f"not a goal id: {a.goal_id}")
    if a.cmd == "route":
        res = route(a.goal_id, a.source, a.origin_prefix, a.title_prefix)
    else:
        if a.deregister and not a.job_id:
            ap.error("--deregister needs --job-id")
        if bool(a.note_marker) != bool(a.note):
            ap.error("--note-marker and --note go together")
        if a.investigate and not a.job_id:
            ap.error("--investigate needs --job-id")
        res = retire(a.goal_id, a.source, a.job_id, a.deregister, a.note_marker, a.note,
                     a.investigate, a.fail_kind, a.fail_detail, a.elapsed, a.label)
    print(json.dumps(res, indent=2, default=str))
    return 1 if res["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
