#!/usr/bin/env python3
"""Experience clusters for consolidation's distillation step, grouped once.

aspirations-consolidate Step 2.9 (mirrored in consolidation-housekeeping.md)
compiles recent experiences into the tree. The model read the 30 most recent
goal_execution records, grouped them by `tree_nodes_related`, kept the nodes
with 3 or more, took the 5 largest and counted the rest. That is grouping and
counting. This script does it and prints, for each chosen node, the records
to read, so the model spends its reading on the synthesis.

The skill told the model to open `{exp.content_file}`. Experience records have
no `content_file` field; the trace path is `content_path` (required at add
time, a project-relative path such as agents/<agent>/experience/<id>.md).
This script prints `content_path`.

"Since last distillation" is the recent window: the step's own note measured
that scoping the read to the recent records is what makes the count mean
that, so this script counts within the window it reads and nothing older.
The read is the JSON form, never `--summary` (g-115-5730): summary lines
carry no `tree_nodes_related`, and until 2026-09-05 the endpoint dropped
`--recent` when `--summary` was passed, so the step grouped the lifetime
store (13 clusters at 3+ against 0 when scoped to that session's 14).

Output (`--json`, else readable text):
  status        "ok", or "unreadable" (experience-read.sh failed or did not
                return a JSON list; the reason is in `error`).
  scanned       records read (at most `--recent`, default 30).
  untagged      records with no usable node key.
  bad_nodes     `tree_nodes_related` entries that are not non-empty strings,
                or a value that is not a list. Counted, never guessed.
  clusters      nodes with `--min` (default 3) or more records, largest first
                (ties by node key), cut to `--max` (default 5). Each has the
                node key, the count and its records (id, created,
                content_path, summary), newest first.
  deferred      nodes that reached `--min` but fell past `--max`.
  below         nodes with fewer than `--min` records.
A record that names a node twice counts once for it; a record naming two
nodes counts for each.
Exits 0 on "ok", 2 on "unreadable".
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

RECENT = 30
MIN_RECORDS = 3
MAX_NODES = 5
KEEP = ("id", "created", "content_path", "summary")


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_cmd(recent):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/experience-read.sh", "--type", "goal_execution",
                    "--recent", str(recent))


def _nodes(rec):
    """(keys, bad): the record's distinct node keys, and how many entries were unusable."""
    v = rec.get("tree_nodes_related")
    if v is None:
        return [], 0
    if not isinstance(v, list):
        return [], 1
    keys, bad = [], 0
    for k in v:
        if isinstance(k, str) and k.strip():
            if k.strip() not in keys:
                keys.append(k.strip())
        else:
            bad += 1
    return keys, bad


def group(records, min_records=MIN_RECORDS, max_nodes=MAX_NODES):
    by_node, untagged, bad = {}, 0, 0
    for r in records:
        keys, b = _nodes(r)
        bad += b
        if not keys:
            untagged += 1
        for k in keys:
            by_node.setdefault(k, []).append({f: r.get(f) for f in KEEP})
    ranked = sorted(by_node.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    big = [(k, v) for k, v in ranked if len(v) >= min_records]
    small = [k for k, v in ranked if len(v) < min_records]
    chosen = big[:max_nodes] if max_nodes > 0 else big
    clusters = [{"node": k, "count": len(v),
                 "records": sorted(v, key=lambda x: str(x.get("created") or ""), reverse=True)}
                for k, v in chosen]
    return {
        "status": "ok", "scanned": len(records), "untagged": untagged,
        "bad_nodes": bad, "min": min_records, "max": max_nodes,
        "clusters": clusters,
        "deferred": [k for k, _ in big[len(chosen):]],
        "below": small,
    }


def collect(recent=RECENT, min_records=MIN_RECORDS, max_nodes=MAX_NODES, run=default_run):
    rc, out, err = run(_read_cmd(recent))
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        return {"status": "unreadable",
                "error": "experience-read.sh rc=%s %s" % (rc, why[-1] if why else "")}
    try:
        data = json.loads(out or "")
    except ValueError:
        return {"status": "unreadable", "error": "experience-read.sh output is not JSON"}
    if not isinstance(data, list):
        return {"status": "unreadable", "error": "experience-read.sh did not return a list"}
    return group([r for r in data if isinstance(r, dict)], min_records, max_nodes)


def render(r):
    if r["status"] != "ok":
        return "experience-clusters: unreadable (%s)" % r.get("error", "")
    lines = ["experience-clusters: %d recent record(s), %d cluster(s) of %d+ chosen, "
             "%d deferred past the budget of %d, %d below threshold, %d untagged" % (
                 r["scanned"], len(r["clusters"]), r["min"], len(r["deferred"]),
                 r["max"], len(r["below"]), r["untagged"])]
    for c in r["clusters"]:
        lines.append("node %s (%d):" % (c["node"], c["count"]))
        for x in c["records"]:
            lines.append("  %s %s %s" % (x.get("id"), x.get("created"), x.get("content_path")))
    if r["deferred"]:
        lines.append("deferred: " + ", ".join(r["deferred"]))
    if r["bad_nodes"]:
        lines.append("bad tree_nodes_related entries: %d" % r["bad_nodes"])
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--recent", type=int, default=RECENT)
    ap.add_argument("--min", type=int, default=MIN_RECORDS, dest="min_records")
    ap.add_argument("--max", type=int, default=MAX_NODES, dest="max_nodes",
                    help="node budget (0 keeps every cluster)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = collect(a.recent, a.min_records, a.max_nodes, run=run)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 0 if r["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
