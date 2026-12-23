#!/usr/bin/env python3
"""Pending questions grouped for /respond Step 4b surfacing.

Step 4b made three reads of the same store on every turn --
`pending-questions-read.sh --type priority-review --status pending`, the same
with `--type fresh-eyes-review`, and `--status pending` for everything -- and
then had the model drop the first two types from the third list. One read and
a group-by do the same; this script prints the groups.

  priority_review  -- pending priority-review entries (surface the prompt if any)
  fresh_eyes       -- pending fresh-eyes-review entries; the first id is {pq.id}
  others           -- every other pending entry, in the reader's order

The reader is the shape-tolerant `pending-questions-read.sh` (rb-1786 /
g-115-3039): never a hand-rolled scan of the YAML. Its question goals and
legacy entries both come back as one array; nothing here re-reads the file.
That reader exits 0 when its goal store or file is unreadable and says so on
stderr; its `[pending-questions-read]` lines are passed through as
`pq_warnings`, so a partial read is not silent.

--user-goals adds Step 4b's User Goal Reminders list. A question IS a
user-participant goal (a goal-backed entry carries `carrier_goal`), so the
model used to run `open-user-goals.sh` as well and strike each question's
carrier from that list by eye. This runs open-user-goals.py's own live read
and recap (`_load_rows`, `build_recap`; imported, not copied) and drops each
goal that a listed question carries:

  user_goals        -- the recap's goals minus question carriers, in its order
  user_goal_count   -- len(user_goals)
  user_goals_returned -- rows the store returned, before the recap's own filter:
                       more than the count plus the dropped means the recap left some out
  carriers_dropped  -- the goal ids dropped because a listed question carries them

A carrier whose question is not listed stays in user_goals: the join only ever
removes a duplicate, never hides a goal.

Usage: pq-surface.py [--user-goals] [--rows-file F]
Exit 0 with JSON. Exit 2 with {"error": ...} when the question reader fails (it
already prints [] for a missing or unparseable file, so an error here is an env
error). Exit 3 when --user-goals cannot read the goal store: the question groups
are still printed, with "user_goals": null and "user_goals_error" -- never an
empty list for a store nobody read (guard-2298).
"""
import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 60
USER_GOALS_TIMEOUT = 50  # with TIMEOUT, inside the 120 s a Bash call gets: the groups still print
GROUPS = {"priority-review": "priority_review", "fresh-eyes-review": "fresh_eyes"}
WARN_TAG = "[pending-questions-read]"


def read_pending():
    """The reader's stdout, and its fail-open warning lines."""
    from _runtime_bash import bash_cmd
    p = subprocess.run(bash_cmd(SCRIPT_DIR / "pending-questions-read.sh", "--status", "pending"),
                       capture_output=True, text=True, timeout=TIMEOUT)
    if p.returncode != 0:
        raise RuntimeError(f"pending-questions-read exit {p.returncode}: {p.stderr.strip()[:200]}")
    return p.stdout, [ln.strip() for ln in (p.stderr or "").splitlines() if WARN_TAG in ln]


def group(rows):
    out = {"priority_review": [], "fresh_eyes": [], "others": []}
    for r in rows:
        if not isinstance(r, dict) or str(r.get("status", "pending")) != "pending":
            continue
        out[GROUPS.get(str(r.get("type") or ""), "others")].append(r)
    return out


def load_user_goals():
    """open-user-goals.sh's recap, through its own module: the live read, then build_recap."""
    spec = importlib.util.spec_from_file_location("open_user_goals", SCRIPT_DIR / "open-user-goals.py")
    oug = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oug)
    rows, _nbytes = oug._load_rows(USER_GOALS_TIMEOUT)
    return oug.build_recap(rows)


def join_user_goals(groups, goals):
    """Drop each goal that a listed question carries; keep every other goal."""
    carriers = {str(r["carrier_goal"]) for k in ("priority_review", "fresh_eyes", "others")
                for r in groups[k] if r.get("carrier_goal")}
    return {"user_goals": [g for g in goals if g["goal_id"] not in carriers],
            "user_goal_count": sum(g["goal_id"] not in carriers for g in goals),
            "carriers_dropped": [g["goal_id"] for g in goals if g["goal_id"] in carriers]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rows-file", help="read the reader's JSON array from a file (tests)")
    ap.add_argument("--user-goals", action="store_true",
                    help="add the open user goals, question carriers dropped")
    a = ap.parse_args(argv)
    warnings = []
    try:
        if a.rows_file:
            text = Path(a.rows_file).read_text(encoding="utf-8")
        else:
            text, warnings = read_pending()
        rows = json.loads(text)
        if not isinstance(rows, list):
            raise RuntimeError(f"pending-questions-read printed a {type(rows).__name__}, not a list")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    out = group(rows)
    if warnings:
        out["pq_warnings"] = warnings
    rc = 0
    if a.user_goals:
        try:
            recap = load_user_goals()
            out.update(join_user_goals(out, recap["goals"]), user_goals_returned=recap["returned"])
        except (SystemExit, Exception) as e:  # _load_rows REFUSES by raising SystemExit
            out.update({"user_goals": None, "user_goals_error": str(e)[:400] or type(e).__name__})
            rc = 3
    print(json.dumps(out, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
