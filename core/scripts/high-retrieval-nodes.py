#!/usr/bin/env python3
"""Tree nodes behind the most-retrieved experiences, for knowledge reconciliation.

aspirations-execute Phase 4.5 reconciliation (after every goal) had the model
run `experience-read.sh --most-retrieved 10`, read ten whole experience
records and pull the tree_nodes_related keys out of them to know which
frequently consulted nodes to check first. Only the keys are used; this script
prints them, so the records never enter context. reflect-on-outcome's
post-reflection reconciliation makes the same read and can call it too.

Order: by the rank of the first experience that names the node (the reader
returns experiences most-retrieved first), each node once, with how many of
the top experiences name it and the highest retrieval_count among them.

Usage: high-retrieval-nodes.py [--top N] [--records-file F]
Exit 0 with JSON {"nodes": [{"node", "experiences", "max_retrieval_count"}],
"experiences_read": N}; exit 2 with {"error": ...} when the store cannot be
read (an empty list means the top experiences name no nodes, never an
unreadable store).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 60


def read_top(n):
    from _runtime_bash import bash_cmd
    p = subprocess.run(bash_cmd(SCRIPT_DIR / "experience-read.sh", "--most-retrieved", str(n)),
                       capture_output=True, text=True, timeout=TIMEOUT)
    if p.returncode != 0:
        raise RuntimeError(f"experience-read exit {p.returncode}: {p.stderr.strip()[:200]}")
    return p.stdout


def _count(rec):
    stats = rec.get("retrieval_stats")
    try:
        return int((stats or {}).get("retrieval_count") or 0) if isinstance(stats, dict) else 0
    except (TypeError, ValueError):
        return 0


def nodes(records):
    out, index = [], {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        rel = rec.get("tree_nodes_related") or []
        if isinstance(rel, str):
            rel = [rel]
        c = _count(rec)
        for key in dict.fromkeys(str(k).strip() for k in rel if str(k).strip()):
            if key not in index:
                index[key] = {"node": key, "experiences": 0, "max_retrieval_count": 0}
                out.append(index[key])
            row = index[key]
            row["experiences"] += 1
            row["max_retrieval_count"] = max(row["max_retrieval_count"], c)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--records-file", help="read experience records from a file (tests)")
    a = ap.parse_args(argv)
    try:
        text = Path(a.records_file).read_text(encoding="utf-8") if a.records_file else read_top(max(1, a.top))
        records = json.loads(text)
        if isinstance(records, dict) and "error" in records:
            raise RuntimeError(f"experience-read error: {records['error']}")
        if not isinstance(records, list):
            raise RuntimeError(f"experience-read printed a {type(records).__name__}, not a list")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps({"nodes": nodes(records), "experiences_read": len(records)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
