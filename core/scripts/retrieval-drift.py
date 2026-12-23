#!/usr/bin/env python3
"""retrieval-drift -- what a fresh retrieval holds that is newer than the work's start.

Two drift checks did this comparison by hand after long work:

- aspirations-execute Phase 4.05 (core/config/execute-branches/long-execution.md)
  computed `phase_4_duration_sec` from an epoch the model kept, re-ran
  `retrieve.sh --depth shallow --read-only`, and told the model to compare
  "`created`" and "`last_updated`" with that epoch;
- respond Step 5.5 did the same against the turn's start.

Three stamps sit in that comparison and none of them agree: the start was an
epoch (`date +%s`), a reasoning-bank or guardrail `created` is a naive local ISO
time (reasoning-bank.py `_stamp_now`), and a tree node's `last_updated` is a
date. A date cannot say "after 14:05". And until 2026-12-19 the tree lane had
no stamp at all: `load_tree_nodes` never put `last_updated` on an entry, so both
checks read every node as untouched and nothing said the lane was blind
(test_retrieve_tree_nodes_last_updated.py). A hand comparison has no positive
control. This script parses all three stamp forms, compares at the coarser
precision of the two, and reports, per lane, how many rows carried a readable
stamp: a lane whose rows carry none is BLIND, and with nothing newer found a
blind lane makes `drift` null, never false.

Usage:
    retrieval-drift.py --query Q (--since STAMP | --goal ID) [--result-chars N] [--diary]

    --since   the work's start: epoch seconds, an ISO time (offset allowed) or a
              date (YYYY-MM-DD).
    --goal    the goal in execution. Without --since the start is the newest
              `phase-start phase-4-execute` diary marker for this goal (the
              loop digest writes it after the claim). A marker already followed
              by its phase-end belongs to an earlier run and is not used.
    --result-chars  the length of Phase 4's result text. With it the script
              applies Phase 4.05's gate first: long = elapsed > 1800 s or
              result > 4000 chars, and a short run is not retrieved.
    --diary   with --goal, when drift is found, append Phase 4.05's breadcrumb
              through execution-diary.sh.

Comparison: an ISO time against an ISO time is new when at or after the start. When
either side is a date, the dates are compared: a later date is new, the same
date goes to `same_day` (the stamp cannot place it before or after the start)
and does not set `drift`.

Output: one JSON object -- query, since, since_source, start_found, elapsed_sec,
result_chars, long, checked, retrieve_rc, drift, new_rb, new_guardrails,
nodes_updated, same_day, stamps_seen, blind_lanes, diary, error. new_* and
nodes_updated rows are {id, text}, with the title, rule or summary, so the
reader judges them without re-reading the retrieval.

Exit 0 whenever it ran, whatever it found or failed to read (both callers are
fail-open: a failed retrieve or diary read is reported in retrieve_rc / error).
Exit 2 for a usage error: no --query, neither --since nor --goal, an
unparseable --since, --diary without --goal.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580)

LONG_SECONDS = 1800
LONG_CHARS = 4000
START_PHASE = "phase-4-execute"
SUBPROCESS_TIMEOUT = 300  # retrieve.sh allows its first daemon call 240 s
TEXT_CAP = 200

# lane -> (result buckets, stamp field, id field, text field)
LANES = {
    "reasoning_bank": (("reasoning_bank", "meta_lessons"), "created", "id", "title"),
    "guardrails": (("guardrails",), "created", "id", "rule"),
    "tree_nodes": (("tree_nodes",), "last_updated", "key", "summary"),
}
OUT_KEY = {"reasoning_bank": "new_rb", "guardrails": "new_guardrails",
           "tree_nodes": "nodes_updated"}

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EPOCH = re.compile(r"^\d{9,11}(\.\d+)?$")


def parse_stamp(value):
    """A datetime (naive, local) or a date, or None.

    Epoch seconds and an ISO time with an offset are converted to naive local
    time, the clock the stores and the diary write (TZ=UTC on every box).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        return value
    elif isinstance(value, (int, float)):
        return datetime.fromtimestamp(value)
    else:
        s = str(value).strip()
        if not s:
            return None
        if _EPOCH.match(s):
            return datetime.fromtimestamp(float(s))
        if _DATE_ONLY.match(s):
            try:
                return date.fromisoformat(s)
            except ValueError:
                return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _day(stamp):
    return stamp.date() if isinstance(stamp, datetime) else stamp


def compare(stamp, since):
    """'new', 'same_day' or 'old' for a parsed stamp against the parsed start."""
    if isinstance(stamp, datetime) and isinstance(since, datetime):
        return "new" if stamp >= since else "old"
    a, b = _day(stamp), _day(since)
    if a > b:
        return "new"
    return "same_day" if a == b else "old"


def _run(script, *args, stdin=None):
    try:
        return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                              capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT)
    except ValueError as e:
        return subprocess.CompletedProcess([script, *args], 2, "", str(e))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            [script, *args], 124, "", "timed out after %ds" % SUBPROCESS_TIMEOUT)
    except OSError as e:
        return subprocess.CompletedProcess([script, *args], 127, "", str(e))


def find_start(goal, runner):
    """(start stamp string or None, error or None) from the goal's diary marker."""
    proc = runner("execution-diary.sh", "read", "--goal", goal, "--json")
    if proc.returncode != 0:
        return None, "execution-diary read rc=%d" % proc.returncode
    try:
        entries = json.loads(proc.stdout or "")
    except ValueError:
        return None, "execution-diary read returned no JSON"
    if not isinstance(entries, list):
        return None, "execution-diary read returned no list"
    marker_idx = None
    for i, e in enumerate(entries):
        if (isinstance(e, dict) and e.get("entry_type") == "phase_start"
                and e.get("phase") == START_PHASE and e.get("goal_id") == goal):
            marker_idx = i
    if marker_idx is None:
        return None, "no phase-start %s marker for %s" % (START_PHASE, goal)
    for e in entries[marker_idx + 1:]:
        if (isinstance(e, dict) and e.get("entry_type") == "phase_end"
                and e.get("phase") == START_PHASE and e.get("goal_id") == goal):
            return None, ("the newest phase-start %s marker for %s already has its "
                          "phase-end: it is an earlier run's" % (START_PHASE, goal))
    return entries[marker_idx].get("timestamp"), None


def _rows(result, buckets):
    rows = []
    for b in buckets:
        val = result.get(b)
        if isinstance(val, dict):  # tolerate a {domain: [...], ...} split
            for sub in val.values():
                if isinstance(sub, list):
                    rows.extend(r for r in sub if isinstance(r, dict))
        elif isinstance(val, list):
            rows.extend(r for r in val if isinstance(r, dict))
    return rows


def classify(result, since):
    """Sort the retrieval's rows against the start. Returns the lane fields."""
    out = {"new_rb": [], "new_guardrails": [], "nodes_updated": [], "same_day": [],
           "stamps_seen": {}, "blind_lanes": []}
    for lane, (buckets, field, id_key, text_key) in LANES.items():
        rows = _rows(result, buckets)
        seen = 0
        for r in rows:
            stamp = parse_stamp(r.get(field))
            if stamp is None:
                continue
            seen += 1
            verdict = compare(stamp, since)
            if verdict == "old":
                continue
            item = {"id": r.get(id_key), "text": str(r.get(text_key) or "")[:TEXT_CAP]}
            if verdict == "new":
                out[OUT_KEY[lane]].append(item)
            else:
                out["same_day"].append(dict(item, lane=lane, stamp=str(r.get(field))))
        out["stamps_seen"][lane] = "%d/%d" % (seen, len(rows))
        if rows and not seen:
            out["blind_lanes"].append(lane)
    found = out["new_rb"] or out["new_guardrails"] or out["nodes_updated"]
    out["drift"] = True if found else (None if out["blind_lanes"] else False)
    return out


def drift_check(query, since=None, goal=None, result_chars=None, diary=False,
                runner=_run, now=None):
    now = now or datetime.now()
    out = {"query": query, "goal": goal, "since": None, "since_source": None,
           "start_found": False, "elapsed_sec": None, "result_chars": result_chars,
           "long": None, "checked": False, "retrieve_rc": None, "drift": None,
           "new_rb": [], "new_guardrails": [], "nodes_updated": [], "same_day": [],
           "stamps_seen": {}, "blind_lanes": [], "diary": None, "error": None}
    if since is not None:
        raw, source, err = since, "arg", None
    else:
        raw, err = find_start(goal, runner)
        source = "diary-marker"
    start = parse_stamp(raw) if raw is not None else None
    if raw is not None and start is None:
        err = "unreadable start stamp %r" % (raw,)
    out["since_source"] = source
    if start is not None:
        out["since"] = start.isoformat()
        out["start_found"] = True
        if isinstance(start, datetime):
            out["elapsed_sec"] = int((now - start).total_seconds())
    out["error"] = err

    if result_chars is not None:
        long_by_time = out["elapsed_sec"] is not None and out["elapsed_sec"] > LONG_SECONDS
        out["long"] = bool(long_by_time or result_chars > LONG_CHARS)
        if not out["long"]:
            return out
    if start is None:
        return out

    proc = runner("retrieve.sh", "--category", query, "--depth", "shallow", "--read-only")
    out["retrieve_rc"] = proc.returncode
    if proc.returncode != 0:
        out["error"] = "retrieve.sh rc=%d: %s" % (
            proc.returncode, (proc.stderr or "").strip()[-300:])
        return out
    try:
        result = json.loads(proc.stdout or "")
    except ValueError:
        result = None
    if not isinstance(result, dict):
        out["error"] = "retrieve.sh returned no JSON object"
        return out
    out["checked"] = True
    out.update(classify(result, start))

    if diary and out["drift"]:
        n_entries = len(out["new_rb"]) + len(out["new_guardrails"])
        entry = {"entry_type": "observation", "goal_id": goal,
                 "content": "Mid-exec drift: %d new RB/G entries detected, %d tree nodes "
                            "updated" % (n_entries, len(out["nodes_updated"]))}
        p = runner("execution-diary.sh", "append", stdin=json.dumps(entry))
        out["diary"] = "written" if p.returncode == 0 else "failed rc=%d" % p.returncode
    return out


def main(argv=None, runner=_run, now=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--query", required=True,
                    help="the retrieval category (goal.category, or the directive subject)")
    ap.add_argument("--since", help="start stamp: epoch seconds, ISO time or YYYY-MM-DD")
    ap.add_argument("--goal", help="goal id; without --since, its phase-4 diary marker is the start")
    ap.add_argument("--result-chars", type=int, help="Phase 4's result length: apply the long-run gate")
    ap.add_argument("--diary", action="store_true", help="with --goal: write the drift breadcrumb")
    args = ap.parse_args(argv)
    if args.since is None and not args.goal:
        print("retrieval-drift: give --since or --goal", file=sys.stderr)
        return 2
    if args.since is not None and parse_stamp(args.since) is None:
        print("retrieval-drift: unreadable --since %r (epoch, ISO time or YYYY-MM-DD)"
              % args.since, file=sys.stderr)
        return 2
    if args.diary and not args.goal:
        print("retrieval-drift: --diary needs --goal", file=sys.stderr)
        return 2
    out = drift_check(args.query, since=args.since, goal=args.goal,
                      result_chars=args.result_chars, diary=args.diary,
                      runner=runner, now=now)
    print(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
