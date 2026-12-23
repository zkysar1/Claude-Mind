#!/usr/bin/env python3
"""Export the open goals of named aspiration lanes as a dedup corpus, by script.

/generate-domain-goals Phase 2 has recon "export the dedup corpus: every open
goal in the brief's lanes (asp|goal-id|status|priority|title per line)", which
generators and verifiers both read. The model built it by reading each lane's
aspiration and keeping the non-terminal goals. This script prints it.

Open = not in _goal_census.TERMINAL_STATUSES (completed, skipped, expired,
decomposed, superseded), the set aspirations.TERMINAL_GOAL_STATUSES mirrors.
A "|" or a newline inside a title is replaced by a space, so each goal stays
one five-field line.

Usage: lane-goals-export.py --lanes asp-1,asp-2[,...] [--source world|agent] [--out FILE]
Prints the corpus (or writes it to --out), then one "# lanes: ..." summary
line on stderr with each lane's open count. A lane that cannot be read is
named on stderr as unreadable, never counted as empty. rc 0, 1 when any
lane was unreadable (the corpus is then partial), 2 bad arguments.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _goal_census import TERMINAL_STATUSES  # noqa: E402

TIMEOUT = 60
ASP_RE = re.compile(r"^asp-[A-Za-z0-9-]+$")


def _run(script, *args):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, timeout=TIMEOUT)


def read_lane(asp_id, source):
    """The aspiration record, or None when it cannot be read."""
    try:
        p = _run("aspirations-read.sh", "--id", asp_id, "--source", source)
        data = json.loads(p.stdout) if p.returncode == 0 else None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    if isinstance(data, list):  # tolerate a one-element list shape
        data = next((d for d in data if isinstance(d, dict) and d.get("id") == asp_id), None)
    return data if isinstance(data, dict) else None


def _field(v):
    return " ".join(str(v if v is not None else "").replace("|", " ").split())


def lane_lines(asp_id, record):
    out = []
    for g in record.get("goals") or []:
        if not isinstance(g, dict) or g.get("status") in TERMINAL_STATUSES:
            continue
        out.append("|".join([asp_id, _field(g.get("id")), _field(g.get("status")),
                             _field(g.get("priority")), _field(g.get("title"))]))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lanes", required=True, help="comma-separated aspiration ids")
    ap.add_argument("--source", default="world", choices=["world", "agent"])
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    lanes = list(dict.fromkeys(x.strip() for x in a.lanes.split(",") if x.strip()))
    bad = [x for x in lanes if not ASP_RE.match(x)]
    if not lanes or bad:
        print(f"lane-goals-export: not aspiration ids: {bad or a.lanes!r}", file=sys.stderr)
        return 2
    lines, counts, unreadable = [], [], []
    for asp in lanes:
        rec = read_lane(asp, a.source)
        if rec is None:
            unreadable.append(asp)
            continue
        got = lane_lines(asp, rec)
        lines += got
        counts.append(f"{asp}={len(got)}")
    text = "\n".join(lines) + ("\n" if lines else "")
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    summary = f"# lanes: {' '.join(counts) or 'none read'}; {len(lines)} open goal(s)"
    if unreadable:
        summary += f"; UNREADABLE (not counted as empty): {', '.join(unreadable)}"
    print(summary, file=sys.stderr)
    return 1 if unreadable else 0


if __name__ == "__main__":
    sys.exit(main())
