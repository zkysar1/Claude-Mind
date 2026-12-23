#!/usr/bin/env python3
"""Audit, tally and update the `conclusions` working-memory slot.

conclusion-record.py appends one entry per accepted negative conclusion
(conclusion text, evidence with weight 0 = silent / 1 = real, blocks_goals,
reverify_at 30 minutes out, outcome null). Two skills then read the slot and
did the arithmetic by hand:

- aspirations-learning-gate Phase 9.7 Q4 (every 5 goals): which open
  conclusions that block goals are past their re-verify time, and which rest
  on fewer than two real signals;
- aspirations-consolidate Step 2.7: totals, negative / correct / wrong /
  pending counts, the mean real-signal weight, and the wrong ones.

The skill text read `re_verify_at`; the writer writes `reverify_at`. Read
literally, the re-verify check never found a due conclusion. This script
reads `reverify_at` and falls back to `re_verify_at`.

  audit                         due (open, blocks goals, re-verify time
                                passed) and weak (open, blocks goals, < 2
                                real signals)
  stats                         the Step 2.7 tally and the wrong conclusions
  resolve --id ID --outcome correct|wrong [--source TEXT]
                                record the re-probe's result
  extend --id ID [--minutes 30] push reverify_at out after a re-probe that
                                did not contradict the conclusion

Re-probing a conclusion and drawing the lesson from a wrong one stay with the
model. Prints one JSON object; always exits 0. An unreadable slot is reported
as {"error": ...} and nothing is written.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

TS = "%Y-%m-%dT%H:%M:%S"
SUMMARY_FIELDS = ("id", "conclusion", "blocks_goals", "reverify_at", "created_at")


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


class Unreadable(Exception):
    pass


def read_conclusions(run):
    rc, so, se = run(_bash("core/scripts/wm-read.sh", "conclusions", "--json"))
    if rc != 0:
        raise Unreadable("conclusions: %s" % ((se or so).strip()[-200:] or "rc %d" % rc))
    try:
        val = json.loads(so.strip() or "null")
    except ValueError as exc:
        raise Unreadable("conclusions: not JSON (%s)" % exc)
    if val is None:
        return []
    if not isinstance(val, list):
        raise Unreadable("conclusions holds a %s, not a list" % type(val).__name__)
    return val


def reverify_at(c):
    return c.get("reverify_at") or c.get("re_verify_at")


def real_signals(c):
    ev = c.get("evidence") or []
    return sum(1 for e in ev if isinstance(e, dict) and _num(e.get("weight")) > 0)


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def summary(c):
    out = {k: c.get(k) for k in SUMMARY_FIELDS if c.get(k) is not None}
    if c.get("reverify_at") is None and c.get("re_verify_at") is not None:
        out["reverify_at"] = c["re_verify_at"]
    out["real_signals"] = real_signals(c)
    return out


def audit(conclusions, now):
    due, weak, unparsed = [], [], []
    for c in conclusions:
        if not isinstance(c, dict) or c.get("outcome") is not None or not c.get("blocks_goals"):
            continue
        when = reverify_at(c)
        if when:
            try:
                if now >= datetime.strptime(str(when)[:19], TS):
                    due.append(summary(c))
            except ValueError:
                unparsed.append(c.get("id"))
        if real_signals(c) < 2:
            weak.append(summary(c))
    out = {"open_blocking": sum(1 for c in conclusions if isinstance(c, dict)
                                and c.get("outcome") is None and c.get("blocks_goals")),
           "due": due, "weak": weak}
    if unparsed:
        out["unparsed_reverify"] = unparsed
    return out


def stats(conclusions):
    cs = [c for c in conclusions if isinstance(c, dict)]
    weights = [sum(_num(e.get("weight")) for e in (c.get("evidence") or []) if isinstance(e, dict)) for c in cs]
    return {"total": len(cs),
            "negative": sum(1 for c in cs if c.get("type") == "negative"),
            "correct": sum(1 for c in cs if c.get("outcome") == "correct"),
            "wrong": sum(1 for c in cs if c.get("outcome") == "wrong"),
            "pending": sum(1 for c in cs if c.get("outcome") is None),
            "avg_signals": round(sum(weights) / len(weights), 2) if weights else 0.0,
            "wrong_conclusions": [{"id": c.get("id"), "conclusion": c.get("conclusion"),
                                   "outcome_source": c.get("outcome_source")}
                                  for c in cs if c.get("outcome") == "wrong"]}


def update(run, cid, change, dry_run=False):
    try:
        conclusions = read_conclusions(run)
    except Unreadable as exc:
        return {"error": str(exc)}
    hits = [c for c in conclusions if isinstance(c, dict) and c.get("id") == cid]
    if len(hits) != 1:
        return {"error": "%d conclusions have id %s" % (len(hits), cid), "written": False}
    change(hits[0])
    if dry_run:
        return {"written": False, "dry_run": True, "conclusion": hits[0]}
    rc, so, se = run(_bash("core/scripts/wm-set.sh", "conclusions"), stdin=json.dumps(conclusions))
    out = {"written": rc == 0, "conclusion": hits[0]}
    if rc != 0:
        out["error"] = (se or so).strip()[-200:] or "wm-set rc %d" % rc
    return out


def main(argv=None, run=None, now=None):
    run = run or default_run
    now = now or datetime.now()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("audit")
    sub.add_parser("stats")
    r = sub.add_parser("resolve")
    r.add_argument("--id", required=True)
    r.add_argument("--outcome", required=True, choices=("correct", "wrong"))
    r.add_argument("--source", default="")
    r.add_argument("--dry-run", action="store_true")
    e = sub.add_parser("extend")
    e.add_argument("--id", required=True)
    e.add_argument("--minutes", type=int, default=30)
    e.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd in ("audit", "stats"):
        try:
            conclusions = read_conclusions(run)
        except Unreadable as exc:
            print(json.dumps({"error": str(exc)}))
            return 0
        print(json.dumps(audit(conclusions, now) if a.cmd == "audit" else stats(conclusions)))
        return 0

    if a.cmd == "resolve":
        def change(c):
            c["outcome"] = a.outcome
            c["resolved_at"] = now.strftime(TS)
            if a.source:
                c["outcome_source"] = a.source
    else:
        def change(c):
            c["reverify_at"] = (now + timedelta(minutes=a.minutes)).strftime(TS)
            c.pop("re_verify_at", None)
    print(json.dumps(update(run, a.id, change, a.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
