#!/usr/bin/env python3
"""Lifetime substantive-hit rates for recurring goals (/agent-completion-report step 13).

Step 13 had the model, for each recurring goal completed in the report window,
read its whole aspiration (`aspirations-read.sh --id`), find the goal, read
substantive_hits / substantive_runs / last_substantive_at (written by
recurring-close.sh, g-317-02), default absent fields to 0 / 0 / null, and
compute hits/runs rounded to 3 places. This script does the lookups and the
arithmetic for the goal ids it is given.

Each goal is read with `aspirations-query.sh --goal-field id <gid> --full`
(live or archived record; a superseded copy never counts). A goal that cannot
be read gets runs=0 and `unreadable: true`, so the report omits it gracefully
instead of erroring, as the step required.

Usage: recurring-hit-rates.py <goal-id> [<goal-id> ...] [--rows-file F]
Exit 0 with JSON {goal_id: {hits, runs, last, rate[, unreadable]}}.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 60


def read_goal(gid):
    """The goal's record, or None when it cannot be read."""
    from _runtime_bash import bash_cmd
    try:
        p = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", gid, "--full"),
                           capture_output=True, text=True, timeout=TIMEOUT)
        rows = json.loads(p.stdout) if p.returncode == 0 else None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    if not isinstance(rows, list):
        return None
    live = [r for r in rows if isinstance(r, dict) and r.get("status") != "superseded"]
    return live[0] if live else None


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def hit_rate(rec):
    if rec is None:
        return {"hits": 0, "runs": 0, "last": None, "rate": None, "unreadable": True}
    runs, hits = _int(rec.get("substantive_runs")), _int(rec.get("substantive_hits"))
    return {"hits": hits, "runs": runs, "last": rec.get("last_substantive_at"),
            "rate": round(hits / runs, 3) if runs > 0 else None}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("goal_ids", nargs="*")
    ap.add_argument("--rows-file", help="JSON {goal_id: record or null} instead of queries (tests)")
    a = ap.parse_args(argv)
    if a.rows_file:
        table = json.loads(Path(a.rows_file).read_text(encoding="utf-8"))
        lookup = table.get
    else:
        lookup = read_goal
    out = {}
    for gid in dict.fromkeys(a.goal_ids):
        out[gid] = hit_rate(lookup(gid))
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
