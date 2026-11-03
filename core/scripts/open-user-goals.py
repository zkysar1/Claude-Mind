#!/usr/bin/env python3
"""open-user-goals.py - : the user-goal recap reads the LIVE store.

Prints the count and the goals that are OPEN (pending / in-progress / blocked /
candidate) and carry `user` in `participants`, so a recap says how many items
wait on the user instead of how many the bounded summary happens to show.

WHY A SCRIPT. The recap sites used to `Read` the path `load-aspirations-compact.sh`
returns. That is the BOUNDED summary (aspirations-compact-summary.json): on
2026-11-02 it listed 8 open user goals while the live store held 32. A full live
read is ~29 MB, which no Read can take, so the participants filter has to run in
a script and only its result reaches the model.

HOW. One `aspirations-query.sh --goal-status <open> --goal-field participants
user --full` call. The endpoint's field filter is a MEMBERSHIP test on list
fields (mind_api/src/endpoints/aspirations_query.py `_goal_matches`), so the
store narrows the read to the user goals. The rows are then filtered AGAIN here
(`waits_on_user`): if the narrowing ever stopped working, `returned=` in the
header would stop matching `count=` and the list would still be right.

SELF-REFUTING OUTPUT (guard-2298). The header prints `returned=` and `bytes=`
beside `count=`, and an unreadable store REFUSES with a non-zero exit - it is
never rendered as `count=0`.

Usage:
  open-user-goals.sh            # one header line, then one block per goal
  open-user-goals.sh --json     # the same, machine-readable
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from typing import Any, Dict, List, Tuple

OPEN_STATUSES = ("pending", "in-progress", "blocked", "candidate")
_PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
_HEAD_CHARS = 160


def waits_on_user(goal: Dict[str, Any]) -> bool:
    """Open, with `user` among its participants. `participants` is null on some rows."""
    participants = goal.get("participants")
    return (goal.get("status") in OPEN_STATUSES
            and isinstance(participants, list) and "user" in participants)


def _description_head(goal: Dict[str, Any]) -> str:
    """First non-empty line of the description, whitespace-collapsed and bounded."""
    for line in (goal.get("description") or "").splitlines():
        line = " ".join(line.split())
        if line:
            return line if len(line) <= _HEAD_CHARS else line[:_HEAD_CHARS - 3] + "..."
    return ""


def _goal_id(goal: Dict[str, Any]) -> str:
    return str(goal.get("goal_id") or goal.get("id") or "")


def build_recap(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure: keep the open user goals, ordered HIGH -> LOW then by id."""
    goals = [g for g in rows if waits_on_user(g)]
    goals.sort(key=lambda g: (_PRIORITY_RANK.get(g.get("priority"), len(_PRIORITY_RANK)),
                              _goal_id(g)))
    return {
        "count": len(goals),
        "returned": len(rows),
        "goals": [{
            "goal_id": _goal_id(g),
            "priority": g.get("priority"),
            "status": g.get("status"),
            "asp_id": g.get("asp_id"),
            "source": g.get("source"),
            "title": g.get("title"),
            "description_head": _description_head(g),
        } for g in goals],
    }


def _load_rows(timeout: int) -> Tuple[List[Dict[str, Any]], int]:
    """The open user goals via the daemon-routed query (authoritative store).

    Any failure REFUSES: an unreadable store is NOT an empty recap (guard-2298)."""
    from _paths import CORE_ROOT, PROJECT_ROOT
    from _runtime_bash import bash_cmd  # resolved bash + posix path (guard-581)
    script = os.path.join(str(CORE_ROOT), "scripts", "aspirations-query.sh")
    proc = subprocess.run(
        bash_cmd(script, "--goal-status", ",".join(OPEN_STATUSES),
                 "--goal-field", "participants", "user", "--full"),
        cwd=str(PROJECT_ROOT), capture_output=True, encoding="utf-8", timeout=timeout,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise SystemExit(
            f"REFUSING: aspirations-query.sh --goal-status {','.join(OPEN_STATUSES)} "
            f"--goal-field participants user --full failed (rc={proc.returncode}). "
            f"An unreadable store is NOT an empty recap (guard-2298).\n"
            f"stderr tail: {proc.stderr[-600:]}")
    try:
        rows = json.loads(proc.stdout)
    except ValueError as exc:
        raise SystemExit(f"REFUSING: the query output is not JSON ({exc}); "
                         f"bytes={len(proc.stdout.encode('utf-8'))}")
    if not isinstance(rows, list):
        raise SystemExit("REFUSING: the query returned a non-list; shape changed?")
    return rows, len(proc.stdout.encode("utf-8"))


def _render(recap: Dict[str, Any]) -> None:
    print(f"[open-user-goals] count={recap['count']} returned={recap['returned']} "
          f"bytes={recap['bytes']} statuses={','.join(recap['statuses'])}")
    for g in recap["goals"]:
        print(f"- {g['goal_id']} [{g['priority']} {g['status']}] {g['title']}")
        if g["description_head"]:
            print(f"    {g['description_head']}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Open goals that wait on the user, read from the live store (g-115-13848).")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    rows, nbytes = _load_rows(args.timeout)
    recap = build_recap(rows)
    recap["bytes"] = nbytes
    recap["statuses"] = list(OPEN_STATUSES)
    if args.json:
        print(json.dumps(recap, indent=2))
    else:
        _render(recap)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
