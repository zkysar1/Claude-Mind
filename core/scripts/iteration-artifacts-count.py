#!/usr/bin/env python3
"""iteration-artifacts-count -- reasoning-bank entries the closing goal wrote this iteration.

state-update-audit's learning_value takes an --artifacts-count quality input.
The digest (core/config/state-update-audit-digest.md) has the model count
"reasoning_bank + guardrails + pattern_sigs created this iteration" by hand,
and iteration-close.sh forwards whatever the caller passed. When the caller
passes nothing, the close gets no artifacts credit at all: guard-399's silent
miss, the reason iteration-close already derives --findings-count from the
execution diary (g-115-3844).

The reasoning bank is the one of the three stores that records who wrote an
entry: the daemon stamps `origin_goal_id` with the goal the requesting session
is executing, and `source_goal` with the same goal unless the caller chose
another (store_registry._rb_inject_source_goal, g-325-06). Guardrails and
pattern signatures carry no such stamp, and a created-time window alone would
count other agents' entries in a shared world store. So this counts
reasoning-bank entries only, and the caller treats the number as a floor.

An entry counts when `origin_goal_id` or `source_goal` names the goal AND its
`created` is at or after --since (the iteration anchor). The time bound matters
for a recurring goal, whose earlier runs carry the same id.

Usage:
    iteration-artifacts-count.py --goal GOAL_ID --since ISO [--recent N]

Reads `reasoning-bank-read.sh --recent N` (newest active entries first,
default 50). Output: one JSON line, {goal_id, since, count, ids, scanned,
window_full}. window_full is true when every scanned entry is at or after
--since, so older matches may lie beyond the window and count is a floor.
Exit 0 with an answer, 2 when the read fails or prints no list.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

SUBPROCESS_TIMEOUT = 60


def read_recent(n):
    from _runtime_bash import bash_cmd
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "reasoning-bank-read.sh", "--recent", str(n)),
            capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"reasoning-bank-read timed out after {SUBPROCESS_TIMEOUT}s")
    if proc.returncode != 0:
        raise RuntimeError(f"reasoning-bank-read exit {proc.returncode}: {proc.stderr.strip()[:200]}")
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        raise RuntimeError("reasoning-bank-read printed no JSON")
    if not isinstance(rows, list):
        raise RuntimeError("reasoning-bank-read did not return a list")
    return rows


def _iso(val):
    s = str(val or "").strip()
    return s.replace(" ", "T", 1) if len(s) > 10 else s


def count(rows, goal_id, since):
    since = _iso(since)
    ids, at_or_after = [], 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        created = _iso(r.get("created"))
        if not created or created < since:
            continue
        at_or_after += 1
        if goal_id in (r.get("origin_goal_id"), r.get("source_goal")):
            ids.append(r.get("id"))
    return {"goal_id": goal_id, "since": since, "count": len(ids), "ids": ids,
            "scanned": len(rows), "window_full": bool(rows) and at_or_after == len(rows)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--since", required=True)
    ap.add_argument("--recent", type=int, default=50)
    a = ap.parse_args(argv)
    try:
        rows = read_recent(max(1, a.recent))
    except RuntimeError as e:
        print(json.dumps({"goal_id": a.goal, "error": str(e)}))
        return 2
    print(json.dumps(count(rows, a.goal, a.since)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
