#!/usr/bin/env python3
"""Build the handoff's critical_path from `goal-selector.sh blocked`.

Consolidation Step 9 had the model compose `critical_path` by hand: re-read
world/aspirations.jsonl, pick the primary blocker, quote its cause under a
four-arm sourcing rule, count blocked goals for blocked_fraction, and rank
bottlenecks by downstream edges. `goal-selector.sh blocked` already walks every
blocked goal to its root and groups the roots into `bottlenecks` sorted by
downstream_count, so this script reads that output and only adds the verbatim
cause, from each root's own record.

Cause, by the root goal's status (the Step 9 sourcing rule):
  pending with a defer_reason  -> the defer_reason, verbatim
  blocked                      -> blocker_ref.why (dict); else
                                  "<blocker_ref.type>:<blocker_ref.external_id>"; else
                                  "blocked by <blocked_by>" (a bare-string blocker_ref
                                  counts as blocked_by); else
                                  "blocked since <blocked_since>"; else
                                  "status: blocked"
  anything else, or the record cannot be read -> the selector's own cause label
Nothing is composed beyond those strings, so no cause is ever narrated.

Output (stdout, JSON): the critical_path object.
  {}  only when the selector reports total_blocked == 0, the one value /boot
      Step 0.5 4c shows as an all-clear.
  else {primary_blocker, top_bottlenecks (up to --top), blocked_fraction,
        total_blocked, total_active_goals}
blocked_fraction = total_blocked / total_active_goals from the selector summary,
which counts every block class the selector knows (dependency, deferred,
precondition, explicit status, ...), not only the three the old prose named.

Read-only. Exit 2 with {"error": ...} when the selector cannot be run or read.

Usage: handoff-critical-path.py [--top N] [--blocked-file PATH]
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

SELECTOR_TIMEOUT = 600
QUERY_TIMEOUT = 60


class CriticalPathError(RuntimeError):
    pass


def _run(script, *args, timeout):
    from _runtime_bash import bash_cmd
    try:
        return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args),
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CriticalPathError(f"{script} timed out after {timeout}s")


def read_blocked():
    p = _run("goal-selector.sh", "blocked", timeout=SELECTOR_TIMEOUT)
    if p.returncode != 0:
        raise CriticalPathError(f"goal-selector blocked exit {p.returncode}: {p.stderr.strip()[:200]}")
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise CriticalPathError("goal-selector blocked printed no JSON")


def fetch_goal(goal_id):
    """The goal's live record, or None (unreadable or absent)."""
    p = _run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full", timeout=QUERY_TIMEOUT)
    if p.returncode != 0:
        return None
    try:
        rows = json.loads(p.stdout)
    except ValueError:
        return None
    if isinstance(rows, dict):
        rows = rows.get("goals") or rows.get("rows") or []
    live = [r for r in rows if isinstance(r, dict) and r.get("id") == goal_id
            and r.get("status") != "superseded"]
    return live[0] if live else None


# ---- pure parts -------------------------------------------------------------

def _as_list(v):
    if v is None or v == "":
        return []
    return v if isinstance(v, list) else [v]


def cause_for(goal, selector_cause):
    """(cause, cause_source) under the Step 9 sourcing rule."""
    if not isinstance(goal, dict):
        return selector_cause, "selector"
    status = goal.get("status")
    if status == "pending" and goal.get("defer_reason"):
        return str(goal["defer_reason"]), "defer_reason"
    if status == "blocked":
        ref = goal.get("blocker_ref")
        blocked_by = _as_list(goal.get("blocked_by"))
        if isinstance(ref, dict):
            if ref.get("why"):
                return str(ref["why"]), "blocker_ref.why"
            if ref.get("type") and ref.get("external_id"):
                return f"{ref['type']}:{ref['external_id']}", "blocker_ref.type"
        elif isinstance(ref, str) and ref and ref not in blocked_by:
            blocked_by = blocked_by + [ref]
        if blocked_by:
            return "blocked by " + ", ".join(str(b) for b in blocked_by), "blocked_by"
        if goal.get("blocked_since"):
            return f"blocked since {goal['blocked_since']}", "blocked_since"
        return "status: blocked", "status"
    return selector_cause, "selector"


def build(blocked, fetch, top=5):
    if not isinstance(blocked, dict):
        raise CriticalPathError("selector output is not an object")
    summary = blocked.get("summary") or {}
    total_blocked = int(summary.get("total_blocked") or 0)
    total_active = int(summary.get("total_active_goals") or 0)
    if total_blocked == 0:
        return {}
    rows = []
    for b in (blocked.get("bottlenecks") or [])[:max(top, 1)]:
        if not isinstance(b, dict) or not b.get("goal_id"):
            continue
        cause, source = cause_for(fetch(b["goal_id"]), b.get("cause"))
        rows.append({"goal_id": b["goal_id"], "title": b.get("title", ""),
                     "aspiration_id": b.get("aspiration_id", ""), "cause": cause,
                     "cause_source": source,
                     "downstream_count": int(b.get("downstream_count") or 0)})
    return {
        "primary_blocker": rows[0] if rows else None,
        "top_bottlenecks": rows,
        "blocked_fraction": round(total_blocked / total_active, 3) if total_active else None,
        "total_blocked": total_blocked,
        "total_active_goals": total_active,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--top", type=int, default=5, help="bottlenecks kept (default 5)")
    ap.add_argument("--blocked-file", help="read selector output from this file instead of running it")
    a = ap.parse_args()
    try:
        if a.blocked_file:
            blocked = json.loads(Path(a.blocked_file).read_text(encoding="utf-8"))
        else:
            blocked = read_blocked()
        out = build(blocked, fetch_goal, a.top)
    except (CriticalPathError, OSError, ValueError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
