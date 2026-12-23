#!/usr/bin/env python3
"""Pipeline summary for boot Step 4, computed once.

boot Step 4 ("Pipeline Summary") had the model build three tables by hand from
the records it read in Step 2: a count and the oldest date per stage, the active
hypotheses, and those resolving within 48 hours. Counting, taking the oldest
date and comparing deadlines with the clock are bookkeeping. This script does
them and prints the tables, so the model only adds what it knows beyond the
records.

Two holes the prose left open are closed here:
  * The stage table listed "Evaluating", a stage retired on 2026-04-19 (rb-363;
    `pipeline.py` VALID_STAGES has no writer for it), and left out
    "measurement-pending", where an active hypothesis waits when its
    measurement channel has no data yet (g-115-465). The table now follows the
    real stages.
  * "Resolving within 48 hours" said nothing about hypotheses whose
    `resolves_by` has already passed. They are listed first, as overdue,
    rather than dropped.

Reads `pipeline-read.sh --stage <s>` for discovered, active,
measurement-pending, resolved and archived (daemon-only). `--stage archived`
reads the archive file, so the archived count is that file's records.

Dates: a stage's oldest date is the earliest `formed_date`. A `resolves_by`
that is a bare date counts as the end of that day. Records with no parseable
`resolves_by` are never in the 48-hour list.

Output (`--json`, else readable text):
  status       "ok", or "unreadable" (a read failed or did not return a JSON
               list; the reason is in `error`).
  now          the clock used (naive UTC, `--now` overrides it).
  stages       one row per stage: stage, count, oldest (formed_date or null),
               action (the standing next step for that stage).
  live         active and measurement-pending hypotheses, soonest deadline
               first (no deadline last): id, title, stage, position,
               confidence, type, resolves_by, hours_left (negative = overdue).
  due_48h      the live rows with hours_left of 48 or less, overdue first.
Exits 0 on "ok", 2 on "unreadable".
"""

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402

STAGES = ("discovered", "active", "measurement-pending", "resolved", "archived")
LIVE = ("active", "measurement-pending")
ACTIONS = {
    "discovered": "Evaluate top candidates",
    "active": "Monitor for resolution",
    "measurement-pending": "Wait for or fix the measurement channel",
    "resolved": "Extract lessons",
    "archived": "-",
}
DUE_HOURS = 48


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_cmd(stage):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/pipeline-read.sh", "--stage", stage)


def _deadline(val):
    """resolves_by as a naive datetime; a bare date is the end of that day."""
    if isinstance(val, str) and len(val.strip()) == 10:
        d = parse_naive_iso(val.strip() + "T23:59:59")
        if d:
            return d
    return parse_naive_iso(val)


def summarise(by_stage, now):
    stages = []
    for s in STAGES:
        recs = by_stage[s]
        dates = [(parse_naive_iso(r.get("formed_date")), r.get("formed_date")) for r in recs]
        dates = [d for d in dates if d[0]]
        stages.append({"stage": s, "count": len(recs),
                       "oldest": min(dates)[1] if dates else None, "action": ACTIONS[s]})
    live = []
    for s in LIVE:
        for r in by_stage[s]:
            due = _deadline(r.get("resolves_by"))
            live.append({
                "id": r.get("id"), "title": r.get("title"), "stage": s,
                "position": r.get("position"), "confidence": r.get("confidence"),
                "type": r.get("type"), "resolves_by": r.get("resolves_by"),
                "hours_left": round((due - now).total_seconds() / 3600, 1) if due else None,
            })
    live.sort(key=lambda x: (x["hours_left"] is None, x["hours_left"] or 0, str(x["id"])))
    return {
        "status": "ok",
        "now": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "stages": stages,
        "live": live,
        "due_48h": [x for x in live if x["hours_left"] is not None and x["hours_left"] <= DUE_HOURS],
    }


def collect(now, run=default_run):
    by_stage = {}
    for s in STAGES:
        rc, out, err = run(_read_cmd(s))
        if rc != 0:
            why = (err or out or "").strip().splitlines()
            return {"status": "unreadable",
                    "error": "pipeline-read.sh --stage %s rc=%s %s" % (s, rc, why[-1] if why else "")}
        try:
            data = json.loads(out or "")
        except ValueError:
            return {"status": "unreadable",
                    "error": "pipeline-read.sh --stage %s output is not JSON" % s}
        if not isinstance(data, list):
            return {"status": "unreadable",
                    "error": "pipeline-read.sh --stage %s did not return a list" % s}
        by_stage[s] = [r for r in data if isinstance(r, dict)]
    return summarise(by_stage, now)


def _row(x):
    left = x["hours_left"]
    when = "no deadline" if left is None else ("overdue %sh" % -left if left < 0 else "%sh left" % left)
    return "| %s | %s | %s | %s | %s | %s | %s | %s |" % (
        x["id"], x["title"], x["stage"], x["position"], x["confidence"], x["type"],
        x["resolves_by"] or "-", when)


def render(r):
    if r["status"] != "ok":
        return "pipeline-summary: unreadable (%s)" % r.get("error", "")
    lines = ["### Pipeline Summary (as of %s)" % r["now"], "",
             "| Stage | Count | Oldest | Action Needed |", "|---|---|---|---|"]
    for s in r["stages"]:
        lines.append("| %s | %d | %s | %s |" % (s["stage"], s["count"], s["oldest"] or "-", s["action"]))
    head = ["| Hypothesis | Title | Stage | Position | Confidence | Type | Resolves | Deadline |",
            "|---|---|---|---|---|---|---|---|"]
    lines += ["", "### Active Hypotheses"] + head + [_row(x) for x in r["live"]]
    lines += ["", "### Resolving Within 48 Hours"]
    lines += (head + [_row(x) for x in r["due_48h"]]) if r["due_48h"] else ["none"]
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--now", help="naive UTC ISO time to use as the clock (tests)")
    a = ap.parse_args(argv)
    now = parse_naive_iso(a.now) if a.now else dt.datetime.now().replace(microsecond=0)
    if now is None:
        ap.error("--now is not an ISO time")
    r = collect(now, run=run)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 0 if r["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
