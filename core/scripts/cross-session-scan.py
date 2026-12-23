#!/usr/bin/env python3
"""cross-session-scan.py -- /boot Step 5C's cross-session window, as code.

/boot Step 5C had the model read the last five journal records and work out, by
eye, which categories were touched in three or more of those sessions "without
accuracy improvement" and which categories were not touched at all. A journal
record carries goal ids (`goals_completed`), not categories
(conventions/journal.md), so both questions are a join: each goal id has to be
looked up in the live and archived aspirations of both queues for its category,
and each repeated category compared with the accuracy of its hypotheses resolved
inside the window and before it. This script does the join and the counting.
Whether a repeated category means a stale strategy, and whether an untouched one
is a blind spot, stays with the model.

    cross-session-scan.sh [--sessions 5] [--min-sessions 3] [--top 15]

Reads (exit 2, printing nothing on stdout, when any of them fails):
  journal-read.sh --recent N
  aspirations-read.sh --active-compact / --archive        (world queue)
  agent-aspirations-read.sh --active-compact / --archive  (this agent's queue)
  pipeline-read.sh --stage <s> for every stage, through pipeline-dashboard.py's
  reader and its one-copy-per-hypothesis rule, so the population is the one
  boot Step 6's by_category counts.

Prints one JSON object:
  window          sessions read, their numbers, and `since`: the earliest of
                  their dates (null for an empty journal, which is a report,
                  not an error). "Inside" is resolved on or after it, placed by
                  _hyp_window.place (resolved_at, else the date-only
                  outcome_date); "before" is resolved earlier.
  repeated[]      categories touched in at least --min-sessions of the window's
                  sessions: the sessions, the goal ids, `before` and `inside`
                  ({confirmed, total, pct} over CONFIRMED/CORRECTED outcomes),
                  `unplaceable`, and `improved` (inside pct above before pct;
                  null when either side has no scored hypothesis).
  untouched[]     categories of goals in active aspirations (both queues) that
                  no session in the window touched, with goal and open-goal
                  counts: the --top with the most open goals, never the whole
                  list (`untouched_total` counts it).
  touched[]       every category the window touched, with its session count.
  unmapped_goal_ids[]   ids found in no aspiration read: no category to give.
  ambiguous_goal_ids[]  ids that more than one record holds under different
                        categories (the world and agent queues reuse ids);
                        counted under none of them.

A goal id is the journal string itself, or the first goal id inside it.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _hyp_window  # noqa: E402
from _goal_census import TERMINAL_STATUSES as TERMINAL_GOAL_STATUSES  # noqa: E402  leaf, drift-tested
from goal_id_patterns import GOAL_ID_EMBEDDED  # noqa: E402

_spec = importlib.util.spec_from_file_location("pipeline_dashboard", SCRIPTS_DIR / "pipeline-dashboard.py")
pd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pd)

ASPIRATION_READS = (
    ("world live", "aspirations-read.sh", "--active-compact"),
    ("world archive", "aspirations-read.sh", "--archive"),
    ("agent live", "agent-aspirations-read.sh", "--active-compact"),
    ("agent archive", "agent-aspirations-read.sh", "--archive"),
)


class ReadError(Exception):
    pass


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_list(run, label, script, *args):
    try:
        rc, so, se = run(pd._bash(script, *args))
    except Exception as e:  # noqa: BLE001 - reported, never swallowed
        raise ReadError("%s could not run: %s" % (label, e))
    if rc != 0:
        raise ReadError("%s rc=%s: %s" % (label, rc, (se or so or "").strip()[:200]))
    try:
        data = json.loads(so or "")
    except ValueError:
        raise ReadError("%s: output is not JSON" % label)
    if not isinstance(data, list):
        raise ReadError("%s: expected a list, got %s" % (label, type(data).__name__))
    return [r for r in data if isinstance(r, dict)]


def _goal_id(text):
    s = str(text).strip()
    m = GOAL_ID_EMBEDDED.search(s)
    return s if (m is None or m.group(0) == s) else m.group(0)


def _tally(records):
    c = sum(1 for r in records if r.get("outcome") == "CONFIRMED")
    return {"confirmed": c, "total": len(records), "pct": pd._pct(c, len(records))}


def scan(journal, aspirations, hypotheses, min_sessions, top=15):
    """The report from already-read stores. aspirations: {label: [asp, ...]}."""
    cats_of = {}  # goal id -> set of categories across every record holding it
    active_goals = {}  # category -> [goal, ...] from active aspirations
    for label, asps in aspirations.items():
        for asp in asps:
            for g in asp.get("goals") or []:
                if not isinstance(g, dict) or not g.get("id"):
                    continue
                cat = g.get("category") or "(none)"
                cats_of.setdefault(g["id"], set()).add(cat)
                if label.endswith("live"):
                    active_goals.setdefault(cat, []).append(g)

    sessions = sorted(journal, key=lambda r: r.get("session") or 0)
    dates = sorted(str(r["date"])[:10] for r in sessions if r.get("date"))
    since = _hyp_window.parse_ts(dates[0]) if dates else None
    if sessions and since is None:
        raise ReadError("journal: no record in the window carries a readable date")

    touched, unmapped, ambiguous = {}, [], {}
    for rec in sessions:
        for raw in rec.get("goals_completed") or []:
            gid = _goal_id(raw)
            cats = cats_of.get(gid)
            if not cats:
                if gid not in unmapped:
                    unmapped.append(gid)
                continue
            if len(cats) > 1:
                ambiguous[gid] = sorted(cats)
                continue
            row = touched.setdefault(next(iter(cats)), {"sessions": [], "goal_ids": []})
            if rec.get("session") not in row["sessions"]:
                row["sessions"].append(rec.get("session"))
            if gid not in row["goal_ids"]:
                row["goal_ids"].append(gid)

    scored = [r for r in hypotheses if r.get("outcome") in pd.SCOREABLE]
    repeated = []
    for cat, row in sorted(touched.items()):
        if len(row["sessions"]) < min_sessions:
            continue
        inside, before, unplaceable = [], [], 0
        for r in scored:
            if (r.get("category") or "(none)") != cat:
                continue
            where, _ = _hyp_window.place(r, since)
            if where == "in":
                inside.append(r)
            elif where == "out":
                before.append(r)
            else:
                unplaceable += 1
        b, i = _tally(before), _tally(inside)
        repeated.append({
            "category": cat, "sessions_touched": len(row["sessions"]),
            "sessions": row["sessions"], "goal_ids": row["goal_ids"],
            "before": b, "inside": i, "unplaceable": unplaceable,
            "improved": (i["pct"] > b["pct"]) if b["total"] and i["total"] else None,
        })
    repeated.sort(key=lambda x: (-x["sessions_touched"], x["category"]))

    untouched = [{"category": cat, "goals": len(gs),
                  "open_goals": sum(1 for g in gs if g.get("status") not in TERMINAL_GOAL_STATUSES)}
                 for cat, gs in active_goals.items() if cat not in touched]
    untouched.sort(key=lambda x: (-x["open_goals"], x["category"]))

    return {
        "window": {"sessions_read": len(sessions),
                   "sessions": [r.get("session") for r in sessions],
                   "since": dates[0] if dates else None, "min_sessions": min_sessions},
        "repeated": repeated,
        "untouched": untouched[:top],
        "untouched_total": len(untouched),
        "touched": sorted(({"category": c, "sessions_touched": len(r["sessions"])}
                           for c, r in touched.items()),
                          key=lambda x: (-x["sessions_touched"], x["category"])),
        "unmapped_goal_ids": unmapped,
        "ambiguous_goal_ids": [{"goal_id": k, "categories": v} for k, v in ambiguous.items()],
    }


def run_scan(sessions, min_sessions, run=default_run, top=15):
    journal = _read_list(run, "journal", "journal-read.sh", "--recent", str(sessions))
    aspirations = {label: _read_list(run, label, script, flag)
                   for label, script, flag in ASPIRATION_READS}
    records = {}
    for stage in pd.STAGES:
        recs, err = pd.read_stage(stage, run)
        if err:
            raise ReadError("pipeline %s" % err)
        records[stage] = recs
    return scan(journal, aspirations, list(pd.unique_records(records).values()), min_sessions, top)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sessions", type=int, default=5, help="journal records to read (default 5)")
    ap.add_argument("--min-sessions", type=int, default=3,
                    help="sessions a category must touch to count as repeated (default 3)")
    ap.add_argument("--top", type=int, default=15, help="most untouched categories to print (default 15)")
    args = ap.parse_args(argv)
    if args.sessions < 1 or args.min_sessions < 1 or args.top < 1:
        print("[cross-session-scan] --sessions and --min-sessions must be at least 1", file=sys.stderr)
        return 2
    try:
        out = run_scan(args.sessions, args.min_sessions, run, args.top)
    except ReadError as e:
        print("[cross-session-scan] cannot read %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
