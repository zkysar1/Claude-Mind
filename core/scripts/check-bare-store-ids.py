#!/usr/bin/env python3
"""Refuse a bare world-local store id in promoted framework prose ().

Guardrail and reasoning-bank ids are minted per world, so a bare guard-NNN or
rb-NNN in a file that is promoted downstream names an unrelated record on every
other Mind, and resolves cleanly so nothing errors. The convention is to qualify
the id with its world: guard-6621@ayoai-mind.

Scope: .claude/rules/*.md and core/config/conventions/*.md under --root.
Exit 0 = no bare id; 1 = at least one bare id (each printed as path:line:id);
2 = the scan could not run (a scope directory is missing: unreadable is not clean).
"""
import argparse
import re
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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    a = ap.parse_args(argv)
    try:
        hits = scan(Path(a.root))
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
