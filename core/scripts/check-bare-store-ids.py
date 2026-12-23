#!/usr/bin/env python3
"""Refuse a bare world-local store id in promoted framework prose ().

Guardrail and reasoning-bank ids are minted per world, so a bare guard-NNN or
rb-NNN in a file that is promoted downstream names an unrelated record on every
other Mind, and resolves cleanly so nothing errors. The convention is to qualify
the id with its world: guard-6621@ayoai-mind.

Scope: .claude/rules/*.md and core/config/conventions/*.md under --root.
Exit 0 = no bare id; 1 = at least one bare id (each printed as path:line:id);
2 = the scan could not run (a scope directory is missing: unreadable is not clean).

--staged (g-115-15980): scan the STAGED CONTENT of the given paths instead of
the working tree, so a pre-commit gate refuses what a commit is ABOUT to carry
and never blocks on an unrelated uncommitted edit. The paths must come from
`git diff --cached --name-only --diff-filter=d` (deletions carry no content).
A file missing from the index (deleted after staging) is a plumbing fault of
the CALLER's path list, not a bare id: it exits 0 with a warning, because a
hook that refuses on its own plumbing wedges every commit (guard-4349).
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

SCOPE = (".claude/rules", "core/config/conventions")
# A trailing @ means qualified; -letter or .letter means a filename or field
# (rb-349-prose-filter.md, rb-334.preventive_guardrail), not a citation.
BARE = re.compile(r"\b((?:guard|rb)-\d+)\b(?![@]|-[a-z]|\.[a-z])")


def scan(root: Path):
    hits = []
    for rel in SCOPE:
        d = root / rel
        if not d.is_dir():
            raise FileNotFoundError(str(d))
        for f in sorted(d.glob("*.md")):
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                for m in BARE.finditer(line):
                    hits.append((f.relative_to(root).as_posix(), n, m.group(1)))
    return hits


def _in_scope(rel: str) -> bool:
    return rel.startswith(".claude/rules/") or rel.startswith("core/config/conventions/")


def scan_staged(root: Path, paths):
    """Bare ids in the STAGED content of `paths` (pre-commit shape, ).

    Returns (hits, missing). `paths` is whatever the caller staged; this
    function filters to the checker's scope, reads each via `git show
    :<path>` (the index blob, not the working tree), and reports a path that
    has no index entry as missing rather than as a violation.
    """
    hits, missing = [], []
    for rel in paths:
        if not _in_scope(rel) or not rel.endswith(".md"):
            continue
        r = subprocess.run(["git", "-C", str(root), "show", ":" + rel],
                           capture_output=True, text=True)
        if r.returncode != 0:
            missing.append(rel)
            continue
        for n, line in enumerate(r.stdout.splitlines(), 1):
            for m in BARE.finditer(line):
                hits.append((rel, n, m.group(1)))
    return hits, missing


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--staged", action="store_true",
                    help="scan the staged content of the paths named on stdin "
                         "(one path per line) instead of the working tree; "
                         "used by core/githooks/pre-commit (g-115-15980)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    if a.staged:
        paths = [p for p in sys.stdin.read().splitlines() if p.strip()]
        hits, missing = scan_staged(root, paths)
        for rel in missing:
            print("check-bare-store-ids: WARNING: staged path has no index "
                  "entry, not scanned: %s" % rel, file=sys.stderr)
        for path, n, ident in hits:
            print("%s:%d:%s" % (path, n, ident))
        if hits:
            print("check-bare-store-ids: %d bare id citation(s) in STAGED "
                  "content; qualify each as <id>@<world>, e.g. %s@ayoai-mind"
                  % (len(hits), hits[0][2]))
            return 1
        print("check-bare-store-ids: 0 bare id citations in staged content "
              "(%d path(s) checked)" % len(paths))
        return 0
    try:
        hits = scan(root)
    except FileNotFoundError as e:
        print("check-bare-store-ids: scope directory missing: %s (cannot scan, not a pass)" % e)
        return 2
    for path, n, ident in hits:
        print("%s:%d:%s" % (path, n, ident))
    if hits:
        print("check-bare-store-ids: %d bare id citation(s); qualify each as <id>@<world>, e.g. %s@ayoai-mind"
              % (len(hits), hits[0][2]))
        return 1
    print("check-bare-store-ids: 0 bare id citations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
