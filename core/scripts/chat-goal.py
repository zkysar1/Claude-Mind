#!/usr/bin/env python3
"""File a chat-goal lane goal, and count the lane's adoption, without hand-built JSON.

The chat-goal digest (core/config/chat-goal-protocol-digest.md, reached from
respond Step 5.0b) had the model copy a fixed goal shape for leg 1 and run an
inline census program that opened the aspirations store directly. The store
write guard refuses that program since 2026-12-10 (gates.yaml, g-115-15057: a
store handed to an inline program as an argument), so the census it prescribed
could no longer run.

  file    builds leg 1's record (priority MEDIUM, participants [agent],
          goal_source user, origin_signal chat-goal:<slug of the title>, status
          in-progress, the request verbatim plus the lane note, the criteria
          stated before any work) and files it with aspirations-add-goal.sh.
          Prints {"goal_id", "origin_signal", "status", "filed"}.
  census  reads every goal through aspirations-query.sh in one call and counts
          origin_signal prefixes in Python, because --goal-field matches exactly
          and would answer 0 forever. Counts a same-shape control prefix beside
          it. Prints {"goals_scanned", "hits", "control_hits", "by_status",
          "verdict", ...}. Goals already evicted from the live store are not
          counted, and the output says so.

The model keeps the classifier (whether to fire), the title, the criteria,
executing, and leg 3's outcome_note. Exit 0; 1 when the census reads zero for
both the prefix and the control (the reader is suspect, not the lane); 2 when a
call fails.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

LANE_NOTE = "Filed by the chat-goal lane (respond Step 5.0b)."
OPEN_STATUSES = ("candidate", "pending", "in-progress", "blocked")
SLUG_MAX = 48


def _run(script, *args, stdin=None, timeout=180):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def slug(title):
    s = re.sub(r"[^a-z0-9]+", "-", str(title).lower()).strip("-")
    return (s[:SLUG_MAX].rstrip("-")) or "request"


def build_goal(title, request, outcomes):
    request = str(request).strip()
    sep = "" if request.endswith((".", "!", "?")) else "."
    return {
        "title": title,
        "priority": "MEDIUM",
        "participants": ["agent"],
        "goal_source": "user",
        "origin_signal": "chat-goal:" + slug(title),
        "status": "in-progress",
        "description": f"{request}{sep} {LANE_NOTE}",
        "verification": {"outcomes": list(outcomes)},
    }


def _refusal(out, err):
    """The writer's refusal in a form that can be acted on: a duplication refusal names each failed check and the goals it
    matched (g-370-12419-c, 2026-12-21: the old 160-character cut hid them, and the lane had no override to pass)."""
    for text in (out, err):
        text = (text or "").strip()
        if not text.startswith("{"):
            continue
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        gate = doc.get("gate_output") if isinstance(doc, dict) else None
        if not isinstance(gate, dict):
            continue
        parts = []
        for c in gate.get("checks") or []:
            if isinstance(c, dict) and not c.get("passed", True):
                ms = ["%s (%s)" % (m.get("goal_id"), str(m.get("title") or "")[:80]) for m in (c.get("matches") or [])[:5] if isinstance(m, dict)]
                parts.append("%s matched %s" % (c.get("name"), "; ".join(ms) or "nothing named"))
        return "%s: %s. Read those goals; when this one is genuinely distinct, file again with --override-duplication naming them" % (
            doc.get("error"), " | ".join(parts) or "no failed check named")
    return (err or out or "").strip()[:600]


def file_goal(asp, source, title, request, outcomes, run=_run, override_duplication=None):
    if not outcomes:
        raise ValueError("state at least one --outcome before any work")
    goal = build_goal(title, request, outcomes)
    extra = ("--override-duplication", override_duplication) if override_duplication else ()
    rc, out, err = run("aspirations-add-goal.sh", asp, "--source", source, *extra, stdin=json.dumps(goal))
    if rc != 0:
        raise RuntimeError("aspirations-add-goal failed, rc=%s: %s" % (rc, _refusal(out, err)))
    if err:
        sys.stderr.write(err)  # the writer's warnings, word for word: among them why it parked the goal
    try:
        rec = json.loads(out or "")
    except ValueError:
        rec = {}
    rec = rec if isinstance(rec, dict) else {}
    return {"goal_id": str(rec.get("id") or rec.get("goal_id") or ""),
            "origin_signal": goal["origin_signal"],
            "status": rec.get("status") or goal["status"], "filed": True}


def all_statuses():
    from _goal_census import TERMINAL_STATUSES
    return ",".join(OPEN_STATUSES + tuple(sorted(TERMINAL_STATUSES)))


def census(prefix="chat-goal:", control="unblock:", run=_run):
    rc, out, err = run("aspirations-query.sh", "--goal-status", all_statuses(), "--full", timeout=600)
    try:
        rows = json.loads(out or "") if rc == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise RuntimeError("aspirations-query failed, rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    goals = [r for r in rows if isinstance(r, dict)]
    hits = [g for g in goals if str(g.get("origin_signal") or "").startswith(prefix)]
    ctl = sum(1 for g in goals if str(g.get("origin_signal") or "").startswith(control))
    if hits:
        verdict = "counted"
    elif ctl:
        verdict = "zero-with-live-control"
    else:
        verdict = "zero-control-dead"
    return {"goals_scanned": len(goals), "prefix": prefix, "hits": len(hits),
            "control_prefix": control, "control_hits": ctl,
            "by_status": dict(Counter(str(g.get("status")) for g in hits)),
            "hit_ids": [g.get("id") or g.get("goal_id") for g in hits],
            "evicted_not_counted": True, "verdict": verdict}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("file")
    f.add_argument("--asp", required=True)
    f.add_argument("--source", required=True, choices=("world", "agent"))
    f.add_argument("--title", required=True)
    f.add_argument("--request-file", required=True, help="the user's request, verbatim")
    f.add_argument("--outcome", action="append", default=[])
    f.add_argument("--override-duplication", default=None,
                   help="passed to aspirations-add-goal.sh: why this goal is distinct from the goals the duplication gate matched (name them)")
    c = sub.add_parser("census")
    c.add_argument("--prefix", default="chat-goal:")
    c.add_argument("--control", default="unblock:")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "file":
            request = Path(a.request_file).read_text(encoding="utf-8")
            result = file_goal(a.asp, a.source, a.title, request, a.outcome, override_duplication=a.override_duplication)
        else:
            result = census(a.prefix, a.control)
    except (OSError, ValueError, RuntimeError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result.get("verdict") == "zero-control-dead" else 0


if __name__ == "__main__":
    sys.exit(main())
