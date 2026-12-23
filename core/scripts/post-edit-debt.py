#!/usr/bin/env python3
"""post-edit-debt.py: file respond Step 6.5's post-edit knowledge debt in one call.

respond Step 6.5 had the model sort every path it edited this turn against two
hand-written glob lists (skip: the tree, the board, audit trails, agent-private
state, ephemeral files; flag: framework and convention paths, the product
workspace), then write one null-node_key knowledge_debt entry per flagged path
with wm-append.sh, then a diary line. This script does that bookkeeping.

Input (stdin, JSON): a list of edits, or {"edits": [...]}, where each edit is
    {"path": "<edited path>", "summary": "<one line>", "flag": true}
"summary" is optional. "flag": true files debt for a path the rules leave
unclassified, after the model judged it tree-documented; it never overrides a
skip.

Debt that is already open for the same path (an unresolved knowledge_debt
entry with the same edited_path) is not filed again: a node_key=null entry is
never upserted by wm-append, so a second edit of one file used to file a
duplicate.

Prints {flagged, skipped, unclassified, filed, already_open, errors}.
Fail-open: a write error is reported and the rest still run; exit 0. Exit 2
only for unreadable input. --dry-run classifies and writes nothing.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

SOURCE_GOAL = "respond-step-6.5"

# One rules table. Checked in order: skip first, then flag. Paths are matched
# in their virtual form (world/..., core/..., agents/<name>/...).
SKIP = [
    ("world/knowledge/tree/*", "the tree itself; its hook and /encode-session Lane 1.1 cover it"),
    ("world/board/*", "message board, not knowledge"),
    ("world/changelog.jsonl", "audit trail"),
    ("world/.history/*", "audit trail"),
    ("agents/*", "agent-private state; tree nodes describe shared things"),
    ("*.tmp", "ephemeral"),
    ("*.log", "ephemeral"),
    ("*.cache", "ephemeral"),
    ("*.lock", "ephemeral"),
]
FLAG = [
    "core/scripts/*",
    "core/config/*",
    ".claude/skills/*",
    ".claude/rules/*",
    "world/conventions/*",
    "world/scripts/*",
]


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _roots():
    """(virtual prefix, absolute root) pairs, longest root first."""
    out = []
    try:
        import _paths
        for prefix, d in (("world", getattr(_paths, "WORLD_DIR", None)),
                          ("meta", getattr(_paths, "META_DIR", None)),
                          ("agents", _paths.agents_root())):
            if d:
                out.append((prefix, Path(d).resolve()))
    except Exception:
        pass
    out.append(("", PROJECT_ROOT.resolve()))
    return sorted(out, key=lambda x: len(str(x[1])), reverse=True)


def virtual(path, roots=None):
    """Map an edited path to its virtual form; None when outside every root."""
    p = Path(path)
    if not p.is_absolute():
        s = str(path).replace("\\", "/")
        while s.startswith("./"):
            s = s[2:]
        return None if s.startswith("../") else s
    p = p.resolve()
    for prefix, root in (roots if roots is not None else _roots()):
        try:
            rel = p.relative_to(root).as_posix()
        except ValueError:
            continue
        return "%s/%s" % (prefix, rel) if prefix else rel
    return None


def classify(path, roots=None, workspace=None):
    """Return ("skip"|"flag"|"unclassified", reason)."""
    ws = workspace if workspace is not None else os.environ.get("AGENT_WRITE_PATH", "")
    if ws and Path(path).is_absolute():
        try:
            Path(path).resolve().relative_to(Path(ws).resolve())
            return "flag", "product workspace (AGENT_WRITE_PATH)"
        except ValueError:
            pass
    v = virtual(path, roots)
    if v is None:
        return "unclassified", "outside the project, world, meta and agent roots"
    for pat, why in SKIP:
        if fnmatch.fnmatch(v, pat):
            return "skip", why
    for pat in FLAG:
        if fnmatch.fnmatch(v, pat):
            return "flag", pat
    return "unclassified", "no rule matches"


def _open_paths(run):
    rc, out, _ = run("wm-read.sh", "knowledge_debt", "--json")
    if rc != 0:
        return None
    try:
        items = json.loads((out or "").strip() or "[]")
    except ValueError:
        return None
    if isinstance(items, dict):
        items = items.get("value") or items.get("items") or []
    return {i.get("edited_path") for i in items
            if isinstance(i, dict) and not i.get("resolved") and i.get("edited_path")}


def file_debt(edits, run=_run, today=None, dry_run=False, roots=None, workspace=None):
    res = {"flagged": [], "skipped": [], "unclassified": [], "filed": [],
           "already_open": [], "errors": []}
    seen = set()
    todo = []
    for e in edits:
        path = str(e.get("path") or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        kind, why = classify(path, roots, workspace)
        if kind == "unclassified" and e.get("flag"):
            kind, why = "flag", "judged tree-documented"
        if kind == "skip":
            res["skipped"].append({"path": path, "why": why})
        elif kind == "unclassified":
            res["unclassified"].append({"path": path, "why": why})
        else:
            res["flagged"].append(path)
            todo.append((path, str(e.get("summary") or "").strip()))
    if dry_run or not todo:
        return res
    open_paths = _open_paths(run)
    if open_paths is None:
        res["errors"].append("wm-read.sh knowledge_debt failed; filing without the open-debt check")
        open_paths = set()
    stamp = (today or date.today()).isoformat()
    for path, summary in todo:
        if path in open_paths:
            res["already_open"].append(path)
            continue
        entry = {"node_key": None, "reason": "post-edit reconciliation: %s" % path,
                 "source_goal": SOURCE_GOAL, "priority": "MEDIUM", "created": stamp,
                 "edited_path": path, "edit_summary": summary}
        rc, out, err = run("wm-append.sh", "knowledge_debt", stdin=json.dumps(entry))
        if rc == 0:
            res["filed"].append(path)
        else:
            res["errors"].append("wm-append.sh %s exit %s: %s" % (path, rc, (err or out or "").strip()[:120]))
    note = {"entry_type": "observation",
            "content": "Step 6.5 post-edit debt filed for %d flagged paths (%d already open, %d errors)"
                       % (len(res["filed"]), len(res["already_open"]), len(res["errors"]))}
    rc, out, err = run("execution-diary.sh", "append", stdin=json.dumps(note))
    if rc != 0:
        res["errors"].append("execution-diary.sh exit %s: %s" % (rc, (err or out or "").strip()[:120]))
    return res


def main(argv=None, run=_run, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="classify only; write nothing")
    a = ap.parse_args(argv)
    raw = stdin if stdin is not None else sys.stdin.read()
    try:
        data = json.loads(raw or "[]")
    except ValueError as exc:
        print(json.dumps({"errors": ["stdin is not JSON: %s" % exc]}))
        return 2
    edits = data.get("edits") if isinstance(data, dict) else data
    if not isinstance(edits, list) or not all(isinstance(e, dict) for e in edits):
        print(json.dumps({"errors": ["stdin must be a list of {path, summary, flag} objects"]}))
        return 2
    print(json.dumps(file_debt(edits, run, dry_run=a.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
