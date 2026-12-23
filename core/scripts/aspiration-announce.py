#!/usr/bin/env python3
"""aspiration-announce.py: create-aspiration Steps 7, 8.5 and 8.6 bookkeeping in one call.

After aspirations are created, the model logged one `aspiration_created` evolution-log
event per aspiration (Step 7), built a notification summary per aspiration (Step 8.5),
and on from-self runs sorted every active aspiration by priority then id, filed the
dated priority-review question and built a second notification (Step 8.6). It still
chooses the origin_signal evidence and writes the Step 8 report; this does the rest.

Usage:
  aspiration-announce.sh --mode from-user|from-self --trigger "<phase>"
      --asp ASP_ID[=ORIGIN_SIGNAL] [--asp ...] [--source world|agent]

  from-user mode logs origin_signal "user_directive" for every aspiration; from-self
  needs ASP_ID=ORIGIN_SIGNAL (the Phase A.evidence token) for each, and refuses one
  without (Phase A.evidence drops candidates rather than backfill).

Notifications are returned, not sent: sending goes through the forged "notify the
user" skill, which only the model can resolve and invoke (forged-skill-resolution.md).

Prints {"logged": [...], "notifications": [{"subject", "message", "category"}],
"priority_review": {"filed", "id"} | null, "errors": [...]}. Exit 0; exit 2 on bad args.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}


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
    return json.loads(out or "")


def _num(asp_id):
    tail = (asp_id or "").rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def ranked(active):
    def counts(a):
        goals = [g for g in (a.get("goals") or []) if isinstance(g, dict)]
        return sum(1 for g in goals if g.get("status") == "completed"), len(goals)
    rows = sorted((a for a in active if isinstance(a, dict)),
                  key=lambda a: (RANK.get(str(a.get("priority") or "").upper(), 3), _num(a.get("id"))))
    return ["[%s] %s: %s (%d/%d goals)" % ((a.get("priority") or "?"), a.get("id"), a.get("title"), *counts(a))
            for a in rows]


def summary(asp):
    goals = [g for g in (asp.get("goals") or []) if isinstance(g, dict)]
    lines = ["%s: %s" % (asp.get("id"), asp.get("title")),
             "Motivation: %s" % (asp.get("motivation") or "(none recorded)"),
             "Goals (%d):" % len(goals)]
    lines += ["  - %s" % g.get("title") for g in goals]
    return "\n".join(lines)


def announce(mode, trigger, asps, source="world", run=_run, today=None):
    today = (today or date.today()).isoformat()
    res = {"logged": [], "notifications": [], "priority_review": None, "errors": []}
    created = []
    for asp_id, signal in asps:
        try:
            rec = _json(run, "aspirations-read.sh", "--source", source, "--id", asp_id)
        except (RuntimeError, ValueError) as e:
            res["errors"].append("%s: %s" % (asp_id, e))
            continue
        if not isinstance(rec, dict):
            res["errors"].append("%s: not found" % asp_id)
            continue
        created.append(rec)
        event = {"date": today, "event": "aspiration_created",
                 "details": "%s: %s" % (asp_id, rec.get("title")),
                 "trigger_reason": "%s: %s" % (mode, trigger) if trigger else mode,
                 "origin_signal": "user_directive" if mode == "from-user" else signal}
        rc, out, err = run("evolution-log-append.sh", stdin=json.dumps(event))
        if rc == 0:
            res["logged"].append(asp_id)
        else:
            res["errors"].append("evolution-log-append.sh %s rc=%s: %s" % (asp_id, rc, (err or out or "").strip()[:160]))
        res["notifications"].append({"subject": "New Aspiration Created: %s" % rec.get("title"),
                                     "message": summary(rec), "category": "info"})
    if mode != "from-self" or not created:
        return res
    try:
        active = _json(run, "aspirations-read.sh", "--active-compact")
    except (RuntimeError, ValueError) as e:
        res["errors"].append("priority review: %s" % e)
        return res
    ranking = ranked(active if isinstance(active, list) else [])
    new = ", ".join("%s (%s)" % (a.get("id"), a.get("title")) for a in created)
    numbered = "\n".join("%d. %s" % (i, r) for i, r in enumerate(ranking, 1))
    question = ("I just created new aspirations. Current priority ranking:\n%s\nNEW this batch: %s\n"
                "Does this match your priorities? Say which should be higher/lower, or \"looks good\" to "
                "confirm. You can also run /priority-review." % (numbered, new))
    qid = "pq-priority-review-%s" % today
    rc, out, err = run("pending-questions-add.sh", "--id", qid, "--type", "priority-review",
                       "--context", "priority-review", "--aspiration", created[0].get("id"),
                       "--default-action", "Proceeding with current ranking", "--question", question)
    res["priority_review"] = {"filed": rc == 0, "id": qid}
    if rc != 0:
        res["errors"].append("pending-questions-add.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    res["notifications"].append({
        "subject": "Priority Review: %d Active Aspirations (%d new)" % (len(ranking), len(created)),
        "message": numbered + "\nReply or run /priority-review to reorder", "category": "decision-needed"})
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", required=True, choices=("from-user", "from-self"))
    ap.add_argument("--trigger", default="")
    ap.add_argument("--asp", action="append", required=True, help="ASP_ID[=ORIGIN_SIGNAL]")
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    a = ap.parse_args(argv)
    asps = []
    for item in a.asp:
        asp_id, _, signal = item.partition("=")
        if a.mode == "from-self" and not signal:
            print(json.dumps({"errors": ["%s: from-self needs ASP_ID=ORIGIN_SIGNAL (Phase A.evidence)" % asp_id]}))
            return 2
        asps.append((asp_id, signal or None))
    print(json.dumps(announce(a.mode, a.trigger, asps, a.source, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
