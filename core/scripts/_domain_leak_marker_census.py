#!/usr/bin/env python3
"""Census of the `domain-leak-exempt` marker: how many framework files claim it ().

WHY THIS FILE EXISTS. Every file that claims the marker is skipped by the
domain-term scanner for EVERY blocklist term, with a one-line rationale as the
only review. The population grew about two files a day while nothing counted it,
so the number was never an input to any decision. This is the instrument: one
count, one by-directory table, one list of rationales to review.

WHAT COUNTS AS A MARKED FILE. A file with at least one line that OPENS A COMMENT
with the token, judged by `_domain_leak_marker.line_claims_exemption` -- the
single source of truth every consumer reads (g-115-10246). A file that only
MENTIONS the token claims nothing and is reported apart (`mention_only_files`),
so the count here is the count of real opt-outs, not of greps.

WHERE IT LOOKS. The tracked files under `core/`, `.claude/`, `mind_api/` and
`CLAUDE.md`: the shipped tier, as git sees it. Two choices follow from that and
both are deliberate:
  * TRACKED, not a directory walk. A walk counts whatever happens to sit in the
    working tree of the box that ran it (scratch files, an unstaged experiment),
    so two boxes at one commit could print two numbers. Tracked content at one
    commit is the same on every box, which is the property a fleet-merged
    baseline needs (guard-6519).
  * WIDER than the scanner's scan dirs. The scanner reads `core/config`,
    `core/scripts`, `.claude/rules`, `.claude/skills` and `mind_api/{src,tests}`;
    other consumers of the marker (the commit gate, the rule-vs-convention gate,
    the seed transforms) have their own scope, so a marker in `core/tests/gates`
    can still suppress something. The by-directory table shows which part of the
    count sits inside the scanner's own dirs.

A CENSUS THAT CANNOT READ ITS POPULATION IS VOID, NEVER ZERO. No git, no tracked
file in scope, nothing readable, or a predicate that disagrees with its own
fixtures: each raises `CensusVoid` and the CLI exits 2 with a message. A bare
`0` would read as the best possible outcome (guard-4957, rb-245).

THIS FILE CARRIES NO MARKER, DELIBERATELY. It names the token only through the
imported constant, so under its own predicate it exempts nothing (guard-6087).

CLI:
    py -3 core/scripts/_domain_leak_marker_census.py [--json] [--list]
    bash core/scripts/domain-leak-marker-census.sh [--json] [--list]
        the by-directory table and the total; --list adds every marker line with
        its rationale (the input for reviewing which opt-outs are still needed).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _domain_leak_marker import FIXTURES, MARKER_TOKEN, line_claims_exemption  # noqa: E402

SCOPE_ROOTS = ("core", ".claude", "mind_api", "CLAUDE.md")
SCOPE_LABEL = "tracked files under core/ .claude/ mind_api/ and CLAUDE.md"
DIR_DEPTH = 3
GIT_TIMEOUT_S = 120


class CensusVoid(RuntimeError):
    """The population could not be read, so any number from it would be vacuous."""


def _git(root: Path, *args: str) -> bytes:
    try:
        out = subprocess.run(["git", "-C", str(root), *args],
                             capture_output=True, timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CensusVoid("cannot run git: %s" % exc) from exc
    if out.returncode != 0:
        raise CensusVoid("git %s exited %d: %s" % (
            args[0], out.returncode, out.stderr.decode("utf-8", "replace").strip()[:200]))
    return out.stdout


def _names(raw: bytes) -> list[str]:
    return sorted(os.fsdecode(p) for p in raw.split(b"\0") if p)


def tracked_scope_paths(root: Path) -> list[str]:
    return _names(_git(root, "ls-files", "-z", "--", *SCOPE_ROOTS))


def rationale_of(line: str) -> str:
    """The text after the token, without the closing `-->` of a markdown marker."""
    tail = line.split(MARKER_TOKEN, 1)[1].strip()
    if tail.endswith("-->"):
        tail = tail[:-3].rstrip()
    return tail


def bucket(rel: str) -> str:
    parts = rel.split("/")[:-1]
    return "/".join(parts[:DIR_DEPTH]) or "."


def predicate_alive() -> bool:
    """The predicate agrees with its own shared fixtures, on THIS run."""
    return all(line_claims_exemption(line) is want for line, want in FIXTURES)


def census(root: Path = PROJECT_ROOT) -> dict:
    root = Path(root)
    if not predicate_alive():
        raise CensusVoid("the marker predicate disagrees with its own fixtures; "
                         "a count made with it would measure nothing")
    files: list[dict] = []
    read = unreadable = mention_only = 0
    for rel in tracked_scope_paths(root):
        try:
            text = (root / rel).read_bytes().decode("utf-8", "replace")
        except OSError:
            unreadable += 1
            continue
        read += 1
        if MARKER_TOKEN not in text:
            continue
        lines = [{"line": n, "rationale": rationale_of(line)}
                 for n, line in enumerate(text.splitlines(), 1)
                 if line_claims_exemption(line)]
        if lines:
            files.append({"path": rel, "lines": lines})
        else:
            mention_only += 1
    if read == 0:
        raise CensusVoid("no tracked file under %s was readable" % ", ".join(SCOPE_ROOTS))
    by_dir: dict[str, int] = {}
    for entry in files:
        key = bucket(entry["path"])
        by_dir[key] = by_dir.get(key, 0) + 1
    return {
        "scope": SCOPE_LABEL,
        "scope_files": read,
        "unreadable_files": unreadable,
        "marked_files": len(files),
        "marker_lines": sum(len(e["lines"]) for e in files),
        "empty_rationale": sum(1 for e in files for l in e["lines"] if not l["rationale"]),
        "mention_only_files": mention_only,
        "by_dir": dict(sorted(by_dir.items(), key=lambda kv: (-kv[1], kv[0]))),
        "files": files,
    }


def provenance(root: Path = PROJECT_ROOT) -> dict:
    """The tree the census read: the commit, and how many in-scope files differ from it."""
    root = Path(root)
    head = _git(root, "rev-parse", "HEAD").decode("utf-8", "replace").strip()
    dirty = len(_names(_git(root, "diff", "--name-only", "-z", "HEAD", "--", *SCOPE_ROOTS)))
    return {"head": head, "dirty": dirty}


def render(c: dict, listing: bool = False) -> str:
    out = [
        "domain-leak-exempt marker census (%s; a marker must open a comment to count)" % c["scope"],
        "  files read: %d (%d unreadable)" % (c["scope_files"], c["unreadable_files"]),
        "  marker lines: %d, of which %d have an empty rationale" % (c["marker_lines"], c["empty_rationale"]),
        "  mention-only files (token present, claims nothing): %d" % c["mention_only_files"],
        "  marked files by directory:",
    ]
    out += ["    %4d  %s" % (n, d) for d, n in c["by_dir"].items()]
    if listing:
        out.append("  marker lines (path:line: rationale):")
        out += ["    %s:%d: %s" % (e["path"], l["line"], l["rationale"] or "(no rationale)")
                for e in c["files"] for l in e["lines"]]
    out.append("TOTAL: %d marked file(s)" % c["marked_files"])
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="emit the full census as JSON")
    ap.add_argument("--list", action="store_true", help="also print every marker line with its rationale")
    args = ap.parse_args(argv)
    try:
        c = census()
    except CensusVoid as exc:
        print("CENSUS VOID: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(c, indent=2) if args.json else render(c, args.list))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
