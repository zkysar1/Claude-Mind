#!/usr/bin/env python3
"""outcome-snapshot-save — save the completion report's outcome-metrics baseline, and prove it landed.

/agent-completion-report Phase 4 step 3 copies world outcome-metrics.yaml to
agents/<agent>/session/last-outcome-snapshot.yaml, so the NEXT report computes
"delta since last report" against it rather than against the live file, which
changes every goal (rb-390). The skill ran that as a shell branch on whether the
live file exists, printed both files' `updated_at` lines, and had the model
compare them by eye: a copy whose echo was trusted once left a 35-hour-old
baseline in place unnoticed (g-001-04).

This command does the copy and the comparison.

PLAIN COPY. shutil.copyfile copies bytes only, so the snapshot's mtime is the
time the baseline was TAKEN, which Phase 3 reads (rb-9037: a copy that keeps the
live file's mtime prints a false "OVER-STATES movement" note). The mtime is
checked after the copy.

Output: `live:` and `saved:` lines with each `updated_at`, then OK, SKIP or
MISMATCH. Exit: 0 saved and matching, or SKIP (no live file, expected on a fresh
world: the next report shows initial deltas); 1 the baseline did not land (the
copy failed, an `updated_at` is empty or they differ, or the copy kept an old
mtime); 3 the agent or world dir is not resolved, so nothing was copied.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

UPDATED_RE = re.compile(r"^updated_at:.*$", re.MULTILINE)
MTIME_SLACK_S = 120


def updated_at(path):
    try:
        m = UPDATED_RE.search(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""
    return m.group(0).strip() if m else ""


def save(live, snapshot, now=None):
    """(rc, lines)."""
    live, snapshot = Path(live), Path(snapshot)
    if not live.is_file():
        return 0, ["SKIP: no live outcome-metrics.yaml (fail-open, expected on a fresh world)"]
    started = now if now is not None else time.time()
    try:
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(live, snapshot)
    except OSError as e:
        return 1, ["MISMATCH: the copy failed (%s); the baseline did not land" % e]
    a, b = updated_at(live), updated_at(snapshot)
    lines = ["live:  %s" % (a or "(no updated_at)"), "saved: %s" % (b or "(no updated_at)")]
    if not a or not b or a != b:
        lines.append("MISMATCH: the updated_at lines differ or one is empty; the baseline did "
                     "not land, so say so in the report")
        return 1, lines
    if snapshot.stat().st_mtime < started - MTIME_SLACK_S:
        lines.append("MISMATCH: the snapshot kept an old mtime, so Phase 3 would misread when the "
                     "baseline was taken (rb-9037)")
        return 1, lines
    lines.append("OK: baseline saved")
    return 0, lines


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="outcome-snapshot-save.sh",
        description="Copy world outcome-metrics.yaml to the agent's session/last-outcome-snapshot.yaml "
                    "and confirm the copy's updated_at matches.")
    ap.add_argument("--live", help="the live file (default: <world>/outcome-metrics.yaml)")
    ap.add_argument("--snapshot", help="the snapshot (default: <agent>/session/last-outcome-snapshot.yaml)")
    args = ap.parse_args(argv)
    live, snapshot = args.live, args.snapshot
    if not live or not snapshot:
        from _paths import AGENT_DIR, WORLD_DIR
        if (not live and WORLD_DIR is None) or (not snapshot and AGENT_DIR is None):
            print("outcome-snapshot-save: the world or agent dir is not resolved; nothing copied",
                  file=sys.stderr)
            return 3
        live = live or str(Path(WORLD_DIR) / "outcome-metrics.yaml")
        snapshot = snapshot or str(Path(AGENT_DIR) / "session" / "last-outcome-snapshot.yaml")
    rc, lines = save(live, snapshot)
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
