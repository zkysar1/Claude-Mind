#!/usr/bin/env python3
"""Pre-scan the nodes a session touched for the Tree Freshness Sweep (encoding digest Section C2).

C2 keeps EXISTING tree nodes truthful inside the encoding lanes: over every node
the pass retrieved, plus the catalog node of any subsystem where the session ran
a major operation, the model reconciles standing claims, corrects contradictions,
appends live-fire addenda and bolsters against repeats. Finding the candidates
was by eye. This reads each node and reports them; every edit stays the model's.

Per node (each --node key, plus the top 3 tree-find-node.sh hits per --subsystem):

  standing_claims     body lines carrying a standing-claim phrase: "Open", "unfiled",
                      "pending", "not yet", "TODO", "CONTESTED", "no X exists",
                      "nothing does/invokes/reads Y", or a dated "as of" assertion.
                      Check 1 asks whether this session COMPLETED or OVERTOOK one;
                      rewrite it in place with evidence, never retire it on age.
  terminal_citations  lines that state a present-tense gap while citing a goal that
                      has since gone terminal: tree-stale-gap-claim-check.py's
                      scan_node and classify (g-115-3300), resolved over live,
                      archive and evicted goals. That pair was the shape of every
                      measured stale claim.
  addenda             whether the node keeps dated "## YYYY-MM-DD" sections (check 3
                      appends in the node's own format) and the newest date.
  summary_drift       the _tree.yaml summary, and any date, figure or status word in
                      it that no longer appears in the body. A corrected claim has
                      TWO surfaces (guard-3886): retrieval serves the summary, and
                      nothing regenerates it from the body. After a body fix,
                      prepend a dated correction to the summary, run
                      load-tree-summary.sh and confirm through retrieve.sh;
                      tree-read --node reads _tree.yaml directly and hides a stale
                      cache (guard-740).

Read-only. A node that cannot be read is listed under read_errors; a goal index
that could not be fully built is listed under goal_index_errors, and then an
empty terminal_citations is not a clean result. Prints JSON. Exit 0.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

CLAIM_PATTERNS = [
    ("open", re.compile(r"\bOpen\b\s*(?:\(|:|—|-\s)")),
    ("unfiled", re.compile(r"\bunfiled\b", re.I)),
    ("pending", re.compile(r"\bpending\b", re.I)),
    ("not-yet", re.compile(r"\bnot yet\b", re.I)),
    ("todo", re.compile(r"\bTODO\b")),
    ("contested", re.compile(r"\bCONTESTED\b")),
    ("no-x-exists", re.compile(r"\bno\s+[\w-]+(?:\s+[\w-]+)?\s+exists\b", re.I)),
    ("nothing-does", re.compile(r"\bnothing\s+(?:does|invokes|reads|calls|runs|consumes|fires)\b", re.I)),
    ("as-of", re.compile(r"\bas of\s+\d{4}-\d{2}-\d{2}\b", re.I)),
]
ADDENDUM_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\b", re.M)
SUMMARY_TOKEN_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{2,}(?:[.,]\d+)?%?|\b\d+(?:\.\d+)?%"
                              r"|\b(?:RESOLVED|OPEN|CONTESTED|pending|unfiled|retired)\b")


def _gap_module():
    spec = importlib.util.spec_from_file_location("tree_stale_gap_claim_check",
                                                  SCRIPT_DIR / "tree-stale-gap-claim-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(script, *args):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), cwd=str(PROJECT_ROOT),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "", str(e)
    return proc.returncode, proc.stdout, proc.stderr


def standing_claims(body):
    out = []
    for n, line in enumerate(body.split("\n"), start=1):
        kinds = [k for k, rx in CLAIM_PATTERNS if rx.search(line)]
        if kinds:
            out.append({"line": n, "kinds": kinds, "text": line.strip()[:240]})
    return out


def addenda(body):
    dates = ADDENDUM_RE.findall(body)
    return {"dated_sections": bool(dates), "newest": max(dates) if dates else None}


def summary_drift(summary, body):
    tokens = sorted(set(SUMMARY_TOKEN_RE.findall(summary or "")))
    return {"summary": summary or "", "absent_in_body": [t for t in tokens if t not in body]}


def resolve_node(run, key, world_dir):
    rc, out, err = run("tree-read.sh", "--node", key)
    try:
        meta = json.loads(out or "") if rc == 0 else None
    except ValueError:
        meta = None
    if not isinstance(meta, dict) or not meta.get("file"):
        raise LookupError(f"tree-read.sh --node {key} rc={rc}: {(err or '').strip()[:120]}")
    rel = str(meta["file"])
    path = Path(rel) if Path(rel).is_absolute() else Path(world_dir) / (rel[len("world/"):] if rel.startswith("world/") else rel)
    return path, meta.get("summary", "")


def subsystem_keys(run, text, top=3):
    rc, out, err = run("tree-find-node.sh", "--text", text, "--top", str(top))
    try:
        rows = json.loads(out or "") if rc == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise LookupError(f"tree-find-node.sh --text {text!r} rc={rc}: {(err or '').strip()[:120]}")
    return [r["key"] for r in rows if isinstance(r, dict) and r.get("key")]


def scan(keys, subsystems=(), run=None, world_dir=None, gap=None, read=None):
    run = run or _run
    if world_dir is None:
        from _paths import WORLD_DIR
        world_dir = WORLD_DIR
    gap = gap or _gap_module()
    read = read or (lambda p: Path(p).read_text(encoding="utf-8", errors="replace"))
    read_errors, order = {}, list(dict.fromkeys(keys))
    for text in subsystems:
        try:
            order += [k for k in subsystem_keys(run, text) if k not in order]
        except LookupError as e:
            read_errors[f"subsystem:{text}"] = str(e)
    nodes, pending = [], []
    for key in order:
        try:
            path, summary = resolve_node(run, key, world_dir)
            _fm, body = gap.split_front_matter(read(path))
        except (LookupError, OSError) as e:
            read_errors[key] = str(e)
            continue
        hits = list(gap.scan_node(path, body))
        nodes.append({"key": key, "file": str(path), "standing_claims": standing_claims(body),
                      "terminal_citations": [], "addenda": addenda(body),
                      "summary_drift": summary_drift(summary, body)})
        pending.append(hits)
    index_errors = []
    if any(pending):
        index, errors, _counts = gap.build_goal_status_index()
        index_errors = [f"{k}: {v}" for k, v in sorted(errors.items())]
        for node, hits in zip(nodes, pending):
            contradicted, _open, _unresolved = gap.classify(hits, index)
            node["terminal_citations"] = [{"line": h["line"], "goals": h.get("terminal_goal_ids"),
                                           "status": h.get("cited_goal_status"), "text": h["text"][:240],
                                           "citation_direction": h.get("citation_direction")}
                                          for h in contradicted]
    return {"nodes": nodes, "read_errors": read_errors, "goal_index_errors": index_errors}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--node", action="append", default=[], help="a node key the pass retrieved")
    ap.add_argument("--subsystem", action="append", default=[],
                    help="a subsystem where the session ran a major operation (its top 3 catalog nodes)")
    a = ap.parse_args(argv)
    if not a.node and not a.subsystem:
        print(json.dumps({"error": "give at least one --node or --subsystem"}))
        return 2
    print(json.dumps(scan(a.node, a.subsystem), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
