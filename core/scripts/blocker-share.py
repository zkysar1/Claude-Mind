#!/usr/bin/env python3
"""Count each known blocker's share of the pending queue.

/aspirations-evolve Step 2.5 (Constraint-Aware Rebalancing) told the model to
read the known_blockers slot, count by hand the pending goals each blocker
blocks, and act on any blocker that blocks more than 30% of pending goals.
The count is arithmetic, and the matching rule already exists: goal-selector's
`blocked` view tags every pending goal an unresolved known_blocker blocks
(skill match, or category match for a goal with no skill) as
`block_reason: infrastructure` with its `blocker_id`. This script reads that
view and the pending total and prints the shares; deciding what to do about a
blocker over the line stays with the model.

Numerator: the selector's infrastructure rows for the blocker. They are
pending goals in active aspirations that this agent may run (the selector
skips user-only and other-agent goals).
Denominator: every goal with status `pending` in an active aspiration, world
and agent queues, read from the store.

Exit 0 with the report. Exit 2 when either read fails (the selector call, its
JSON, or a store read): the shares are then UNMEASURED, and the caller must
skip the step rather than read the silence as "no blocker is over the line".

Usage:
  blocker-share.sh [--json] [--threshold 0.30] [--timeout SECONDS]
  blocker-share.sh --blocked-json PATH --pending N   # offline, for tests
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

DEFAULT_THRESHOLD = 0.30
DEFAULT_TIMEOUT_S = 300
UNNAMED = "(unnamed)"


class ReadError(Exception):
    pass


def read_blocked_view(timeout_s):
    """goal-selector's blocked view, narrowed to the infrastructure class.

    --only-reason infrastructure skips the structured-precondition branch this
    report never reads; --probe keeps the call read-only.
    """
    from _runtime_bash import bash_cmd  # : Windows-safe bash
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "goal-selector.sh", "blocked",
                     "--only-reason", "infrastructure", "--probe"),
            capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError("goal-selector blocked failed: %s" % exc)
    if proc.returncode != 0:
        raise ReadError("goal-selector blocked rc=%s" % proc.returncode)
    return parse_view(proc.stdout)


def parse_view(text):
    try:
        view = json.loads(text)
    except ValueError as exc:
        raise ReadError("blocked view is not JSON: %s" % exc)
    if not isinstance(view, dict) or not isinstance(view.get("blocked_goals"), list):
        raise ReadError("blocked view has no blocked_goals list")
    return view


def count_pending(aspirations):
    """Goals with status pending inside aspirations whose status is active."""
    total = 0
    for asp in aspirations or []:
        if not isinstance(asp, dict) or asp.get("status") != "active":
            continue
        for g in asp.get("goals") or []:
            if isinstance(g, dict) and g.get("status") == "pending":
                total += 1
    return total


def read_pending():
    """Pending total over the world and agent queues. A failed source is fatal:
    one silent empty source would shrink the denominator and inflate shares."""
    import _rt
    total = 0
    for source in ("world", "agent"):
        try:
            raw = _rt.aspirations_read(source=source, active=True)
        except _rt.RtError as exc:
            raise ReadError("%s aspirations read failed: %s"
                            % (source, getattr(exc, "body", None) or exc))
        try:
            data = json.loads(raw) if raw and raw.strip() else []
        except ValueError as exc:
            raise ReadError("%s aspirations read is not JSON: %s" % (source, exc))
        if isinstance(data, dict):
            data = data.get("aspirations")
        if not isinstance(data, list):
            raise ReadError("%s aspirations read has no aspirations list" % source)
        total += count_pending(data)
    return total


def build_report(view, pending, threshold):
    groups = {}
    for row in view.get("blocked_goals") or []:
        if not isinstance(row, dict) or row.get("block_reason") != "infrastructure":
            continue
        bid = row.get("blocker_id") or UNNAMED
        grp = groups.setdefault(bid, {"goal_ids": [], "high": [], "skills": set()})
        gid = row.get("goal_id")
        grp["goal_ids"].append(gid)
        if str(row.get("priority", "")).upper() == "HIGH":
            grp["high"].append(gid)
        if row.get("skill"):
            grp["skills"].add(row["skill"])

    blockers = []
    for bid, grp in groups.items():
        n = len(grp["goal_ids"])
        share = (n / pending) if pending > 0 else 0.0
        blockers.append({
            "blocker_id": bid,
            "goals": n,
            "share": round(share, 4),
            "over_threshold": pending > 0 and share > threshold,
            "goal_ids": grp["goal_ids"],
            "high_goal_ids": grp["high"],
            "skills": sorted(grp["skills"]),
        })
    blockers.sort(key=lambda b: (-b["goals"], b["blocker_id"]))
    return {
        "pending_goals": pending,
        "threshold": threshold,
        "infrastructure_rows": sum(b["goals"] for b in blockers),
        "blockers": blockers,
        "over_threshold": [b["blocker_id"] for b in blockers if b["over_threshold"]],
    }


def render_text(report):
    lines = ["pending goals: %d; threshold %.0f%%"
             % (report["pending_goals"], report["threshold"] * 100)]
    if not report["blockers"]:
        lines.append("no pending goal is blocked by a known blocker")
    for b in report["blockers"]:
        lines.append("%s%s: %d goals (%.1f%%), %d HIGH, skills %s" % (
            "OVER " if b["over_threshold"] else "",
            b["blocker_id"], b["goals"], b["share"] * 100,
            len(b["high_goal_ids"]), ", ".join(b["skills"]) or "-"))
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--json", action="store_true")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    p.add_argument("--blocked-json", help="read the blocked view from this file")
    p.add_argument("--pending", type=int, help="pending total (with --blocked-json)")
    args = p.parse_args(argv)
    if (args.blocked_json is None) != (args.pending is None):
        p.error("--blocked-json and --pending go together")
    try:
        if args.blocked_json is not None:
            try:
                text = Path(args.blocked_json).read_text(encoding="utf-8")
            except OSError as exc:
                raise ReadError("cannot read %s: %s" % (args.blocked_json, exc))
            view, pending = parse_view(text), args.pending
        else:
            view, pending = read_blocked_view(args.timeout), read_pending()
    except ReadError as exc:
        sys.stderr.write("blocker-share: %s (shares UNMEASURED)\n" % exc)
        return 2
    report = build_report(view, pending, args.threshold)
    print(json.dumps(report, indent=2) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
