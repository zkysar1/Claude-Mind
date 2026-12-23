#!/usr/bin/env python3
"""Hypothesis Landed-Channel Sweep: list ACTIVE hypotheses whose claim, measurement channel or resolution text names a goal
that has already completed, or a deposit that already exists, so the settled hypothesis is flagged within one review pass.

THE GAP. hypothesis-terminal-goal-check.py looks from an OPEN goal to a TERMINAL hypothesis. Nothing looks the other way:
a goal whose close settles an active hypothesis does not fire anything at the hypothesis, so it waits for its date
(rb-11122). Measured 2026-12-16: three active bus hypotheses named a live play run, and its deposit existed, while the
goal-field probe on their ids found a review goal for one of them only.

REPORT-ONLY. It files, closes and resolves nothing. A flag is a prompt to read the hypothesis against the landed goal or
deposit, never a verdict that it resolved (the goal may have run a different arm). It reports what it could not read:
a goal lookup that failed is `unread`, a goal the store does not hold is `unknown`; neither is `open`, and a zero with
`degraded: true` is a partial scan.

Scope: active and measurement-pending hypotheses; goal ids and audit-reports paths found in claim, measurement_channel,
resolution_criteria and evidence_for. The filer goal (source_goal) is not a named goal. Goals are read through the daemon
query (world and bound-agent queues, plus the archive and eviction tombstones); a deposit is a path under the world store's
audit-reports folder, tested by existence only.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STAGES = ("active", "measurement-pending")
TEXT_FIELDS = ("claim", "measurement_channel", "resolution_criteria", "evidence_for")
GOAL_RE = re.compile(r"\bg-\d+-\d+\b")
DEPOSIT_RE = re.compile(r"audit-reports/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")
LANDED = ("completed",)
TERMINAL = ("completed", "skipped", "expired", "superseded", "decomposed")


def named_refs(rec):
    """(goal ids in first-seen order, deposit paths in first-seen order) named in the record's text fields."""
    text = "\n".join(str(rec.get(f) or "") for f in TEXT_FIELDS)
    own = str(rec.get("source_goal") or "")
    goals, deposits = [], []
    for g in GOAL_RE.findall(text):
        if g != own and g not in goals:
            goals.append(g)
    for d in DEPOSIT_RE.findall(text):
        d = d.rstrip(".-_")
        if d not in deposits:
            deposits.append(d)
    return goals, deposits


def scan(records, goal_status, carrying, deposit_exists):
    """Pure core. goal_status(id) -> list of statuses, or None when unread; carrying(hyp_id) -> list of (goal_id, status), or
    None when unread; deposit_exists(path) -> bool. Returns (flagged entries, counters)."""
    flagged, with_refs, unread = [], 0, []
    cache = {}

    def status_of(gid):
        if gid not in cache:
            cache[gid] = goal_status(gid)
        return cache[gid]

    for rec in records:
        goals, deposits = named_refs(rec)
        if not goals and not deposits:
            continue
        with_refs += 1
        landed, other = [], []
        for gid in goals:
            st = status_of(gid)
            if st is None:
                unread.append(gid)
                other.append({"goal_id": gid, "status": "unread"})
            elif not st:
                other.append({"goal_id": gid, "status": "unknown"})
            elif any(s in LANDED for s in st):
                landed.append({"goal_id": gid, "status": "completed"})
            else:
                other.append({"goal_id": gid, "status": sorted(set(st))[0]})
        present = [d for d in deposits if deposit_exists(d)]
        if not landed and not present:
            continue
        carry = carrying(rec.get("id"))
        flagged.append({
            "hypothesis_id": rec.get("id"), "stage": rec.get("stage"), "resolves_by": rec.get("resolves_by"),
            "landed_goals": landed, "other_named_goals": other,
            "deposits_present": present, "deposits_missing": [d for d in deposits if d not in present],
            "carrying_goals": None if carry is None else [{"goal_id": g, "status": s} for g, s in carry],
            "review_goal": "unread" if carry is None else ("none" if not carry else (
                "pending" if any(s not in TERMINAL for _, s in carry) else "closed")),
        })
    return flagged, {"with_named": with_refs, "unread_goals": sorted(set(unread))}


def _daemon_rows(**query):
    import _rt
    out = _rt.rt_call("GET", "/v1/aspirations/query", query=query)
    data = json.loads(out) if out and out.strip() else []
    if isinstance(data, dict):
        data = data.get("goals") or data.get("results") or []
    return [r for r in data if isinstance(r, dict)]


def _row_status(row):
    """A live row carries status; an evicted or archived tombstone row carries terminal_status instead (measured on an evicted goal)."""
    return str(row.get("status") or row.get("terminal_status") or "unknown")


def daemon_goal_status(gid):
    try:
        return [_row_status(r) for r in _daemon_rows(goal_field_name="id", goal_field_value=gid)]
    except Exception as exc:  # noqa: BLE001 -- an unreadable goal is reported as unread, never as open
        print("[hypothesis-landed-channel-sweep] goal %s read failed: %s" % (gid, exc), file=sys.stderr)
        return None


def daemon_carrying(hyp_id):
    try:
        rows = _daemon_rows(goal_field_name="hypothesis_id", goal_field_value=str(hyp_id))
    except Exception as exc:  # noqa: BLE001
        print("[hypothesis-landed-channel-sweep] carrying goals of %s read failed: %s" % (hyp_id, exc), file=sys.stderr)
        return None
    return [(r.get("goal_id") or r.get("id"), _row_status(r)) for r in rows]


def read_stage(stage):
    import _rt
    out = _rt.rt_call("GET", "/v1/pipeline/read", query="stage=%s" % _rt._q(stage))
    data = _rt.tolerant_decode_aggregate("hypothesis-landed-channel-sweep: pipeline %s" % stage, out)
    recs = data.get("records") if isinstance(data, dict) else data
    return [r for r in (recs or []) if isinstance(r, dict)]


def main(argv=None):
    ap = argparse.ArgumentParser(description="List active hypotheses whose named goal completed or whose named deposit exists.")
    ap.add_argument("--output", choices=("json", "human"), default="json")
    args = ap.parse_args(argv)
    import _paths
    world = Path(str(_paths.WORLD_DIR)) if _paths.WORLD_DIR else None
    records, failed = [], []
    for stage in STAGES:
        try:
            records.extend(read_stage(stage))
        except (Exception, SystemExit) as exc:  # noqa: BLE001 -- tolerant_decode_aggregate exits on a malformed body
            print("[hypothesis-landed-channel-sweep] pipeline stage %s read failed: %s" % (stage, exc), file=sys.stderr)
            failed.append(stage)
    exists = (lambda p: (world / p).exists()) if world else (lambda p: False)
    flagged, counts = scan(records, daemon_goal_status, daemon_carrying, exists)
    result = {
        "scanned": len(records), "stages": list(STAGES), "pipeline_read_failed": failed, "world_store_found": bool(world),
        "with_named_refs": counts["with_named"], "flagged": flagged, "unread_goals": counts["unread_goals"],
        "degraded": bool(failed or counts["unread_goals"] or not world),
        "scope": "active and measurement-pending hypotheses; goals read through the daemon query (world, bound agent, archive)",
    }
    if args.output == "human":
        print("scanned=%d with_named=%d flagged=%d%s" % (result["scanned"], result["with_named_refs"], len(flagged),
              "  [DEGRADED: partial scan]" if result["degraded"] else ""))
        for e in flagged:
            print("  %s (%s, resolves_by %s) review_goal=%s" % (e["hypothesis_id"], e["stage"], e["resolves_by"], e["review_goal"]))
            for g in e["landed_goals"]:
                print("      landed goal %s" % g["goal_id"])
            for d in e["deposits_present"]:
                print("      deposit present %s" % d)
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
