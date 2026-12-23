#!/usr/bin/env python3
"""Open Idea goals grouped by category, for /aspirations-evolve Step 3.

Evolve's "Idea goal signal check" had the model scan every active aspiration
for goals titled "Idea: ..." and judge whether three or more cluster in one
category -- a sign that the ideas point at a new aspiration. The scan and the
count are mechanical; this script does them. Whether a cluster deserves an
aspiration stays with the model.

Rows come from `aspirations-query.sh --title-contains Idea:` (both queues,
live goals). Kept: titles that START with "Idea:" (the query matches anywhere,
case-insensitively) and statuses that are not terminal (completed, skipped,
expired, superseded, decomposed). Grouped by the goal's category; a goal with
no category groups under its aspiration id. Clusters at or above --threshold
(default 3) are listed largest first, each with its goals' ids and titles.

Usage: idea-clusters.py [--threshold N] [--rows-file F]
Exit 0 with JSON {"idea_count", "threshold", "clusters": [...]}; exit 2 with
{"error": ...} when the query cannot be read. Never prints an empty result for
an unreadable store.
"""
import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TERMINAL = {"completed", "skipped", "expired", "superseded", "decomposed"}
TIMEOUT = 120


def query_rows():
    from _runtime_bash import bash_cmd
    p = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-query.sh",
                                "--title-contains", "Idea:"),
                       capture_output=True, text=True, timeout=TIMEOUT)
    if p.returncode != 0:
        raise RuntimeError(f"aspirations-query exit {p.returncode}: {p.stderr.strip()[:200]}")
    return p.stdout


def parse_rows(text):
    try:
        rows = json.loads(text)
    except ValueError:
        raise RuntimeError("aspirations-query printed no JSON")
    if isinstance(rows, dict) and "error" in rows:
        raise RuntimeError(f"aspirations-query error: {rows['error']}")
    if not isinstance(rows, list):
        raise RuntimeError(f"aspirations-query printed a {type(rows).__name__}, not a list of rows")
    return rows


def cluster(rows, threshold):
    groups = defaultdict(list)
    count = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "").strip()
        if not title.lower().startswith("idea:"):
            continue
        if str(r.get("status") or "") in TERMINAL:
            continue
        count += 1
        key = str(r.get("category") or "").strip() or f"aspiration {r.get('asp_id', '?')}"
        groups[key].append({"goal_id": r.get("goal_id"), "asp_id": r.get("asp_id"),
                            "status": r.get("status"), "title": title})
    clusters = [{"category": k, "count": len(v), "goals": v}
                for k, v in groups.items() if len(v) >= threshold]
    clusters.sort(key=lambda c: (-c["count"], c["category"]))
    return {"idea_count": count, "threshold": threshold, "clusters": clusters}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--threshold", type=int, default=3)
    ap.add_argument("--rows-file", help="read query rows from a file (tests)")
    a = ap.parse_args(argv)
    try:
        text = Path(a.rows_file).read_text(encoding="utf-8") if a.rows_file else query_rows()
        out = cluster(parse_rows(text), max(1, a.threshold))
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
