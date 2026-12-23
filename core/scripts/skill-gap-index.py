#!/usr/bin/env python3
"""skill-gap-index.py — one line per skill gap, read-only, instead of printing the store.

/forge-skill list and dismiss had the model print meta/skill-gaps.yaml with
meta-read.sh. The store is megabytes of encounter logs, so a printed capture ends
long before the last gap (guard-7990: a capture cut at 1,048,016 of 2,550,643
characters). This script parses the WHOLE store through the writer's own read
(skill-gap-record.py `_read_gaps`: meta-read.sh skill-gaps.yaml --json, the same
meta path resolution, the same refusals) and prints what a list is read for.

"Is this procedure already a gap?" is the writer's own lookup, not this script's:
skill-gap-record.sh {"find": "<procedure name + steps>"} prints the nearest gaps.

  skill-gap-index.sh                    every gap, store order
  skill-gap-index.sh --status S         only gaps with that status, others counted
  skill-gap-index.sh --id gap-NNN       that gap's line

Line: gap-NNN gaps[i] status enc=<times_encountered> val=<estimated_value> src=<source> | procedure_name
The --id line adds ": <description, first 100 chars>". gaps[i] is the
gap's list path: the dotpath meta-set.sh writes (gaps[i].status) and the one
record to read in full: meta-read.sh skill-gaps.yaml --field "gaps[i]".

Exit 0 printed, 1 --id or --status names no gap, 2 refused: bad arguments, or an
unreadable or unparsable store (never an empty index).
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from collections import Counter
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("skill_gap_record", _HERE / "skill-gap-record.py")
_sgr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_sgr)

DESC_CHARS = 100
_GAP_ID_RE = re.compile(r"^gap-\d+$")
NOTE = "# One full record: meta-read.sh skill-gaps.yaml --field \"gaps[i]\""


def _one_line(text, limit=None):
    s = " ".join(str(text or "").split())
    return s if limit is None or len(s) <= limit else s[:limit - 3] + "..."


def _line(i, gap, with_desc):
    enc = gap.get("times_encountered")
    head = "{} gaps[{}] {} enc={} val={} src={} | {}".format(
        gap.get("id") or "<no-id>", i, gap.get("status") or "-", "-" if enc is None else enc,
        _one_line(gap.get("estimated_value") or "-", 20), _one_line(gap.get("source") or "-", 30),
        _one_line(gap.get("procedure_name") or "<no procedure_name>"))
    desc = _one_line(gap.get("description"), DESC_CHARS) if with_desc else ""
    return head + (": " + desc if desc else "")


def run(argv=None, read_gaps=None):
    ap = argparse.ArgumentParser(prog="skill-gap-index.sh", description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--id", metavar="GAP_ID", help="the line of one gap")
    mode.add_argument("--status", metavar="STATUS", help="only gaps with this status; the first line counts the others")
    args = ap.parse_args(argv)
    if args.id is not None and not _GAP_ID_RE.match(args.id):
        ap.error("--id must look like gap-NNN")
    try:
        gaps = (read_gaps or _sgr._read_gaps)()
    except _sgr._Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    rows = [(i, g) for i, g in enumerate(gaps) if isinstance(g, dict)]
    n = len(rows)
    if args.id is not None:
        hits = [(i, g) for i, g in rows if g.get("id") == args.id]
        if not hits:
            print(f"no gap carries id {args.id} ({n} gaps searched)")
            return 1
        if len(hits) > 1:
            print(f"# {len(hits)} gaps carry id {args.id}")
        for i, g in hits:
            print(_line(i, g, True))
        print(NOTE)
        return 0
    if args.status is None:
        print(f"skill-gaps: {n} gaps")
    else:
        by = Counter(str(g.get("status") or "-") for _i, g in rows)
        if args.status not in by:
            print(f"no gap has status {args.status!r}; the {n} gaps have: "
                  + ", ".join(f"{k} {v}" for k, v in by.most_common()))
            return 1
        rows = [(i, g) for i, g in rows if str(g.get("status") or "-") == args.status]
        rest = ", ".join(f"{k} {v}" for k, v in by.most_common() if k != args.status)
        print(f"skill-gaps: {len(rows)} of {n} gaps are {args.status} (not listed: {rest or 'none'})")
    for i, g in rows:
        print(_line(i, g, False))
    print(NOTE)
    return 0


if __name__ == "__main__":
    sys.exit(run())
