#!/usr/bin/env python3
"""Detect goal-completion silence across world + agent queues.

Reads all aspiration files (live + archive), finds the latest goal
`completed_date` across all goals, and if `now - latest > silence_hours`
files an Investigate goal asking what's blocking forward motion.

Origin: LifingPolls plan item 3 (2026-05-08).

Distinct from stall-goal-filer.py (which detects loop-hook BLOCK
streaks indicating the loop is crashing) — this measures whether
ANY work is landing, regardless of loop health.

Usage:
  py -3 core/scripts/inactivity-detector.py [--silence-hours N]
                                             [--target-asp asp-001]
                                             [--dry-run]

Self-dedup: if an Investigate goal with title containing "inactivity"
exists in the target aspiration and is not terminal (it parks at birth,
and its title holds the hours), the detector skips. Prevents flooding
when the agent is genuinely idle and signals are accumulating.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _goal_census import TERMINAL_STATUSES  # noqa: E402
from _paths import CORE_ROOT, WORLD_DIR, AGENT_DIR  # noqa: E402
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)

DEFAULT_SILENCE_HOURS = 6
# The framework-maintenance home is RESOLVED per deployment, never hardcoded:
# this is a FRAMEWORK file that travels the promotion chain, so a
# deployment-specific literal either breaks downstream or is clobbered by the
# next sync (). MEASURED HERE 2026-09-07: this site was NOT live-broken —
#  is in the world ARCHIVE and live in the agent queue, and
# _source_for_aspiration() scans LIVE stores only, so it correctly returned
# "agent". The defect is portability plus a latent ordering hazard: that scan is
# world-first with NO status filter, so a deployment whose LIVE world store
# carries a retired  resolves to "world" and files into a queue nothing
# selects from. resolve() applies the liveness filter this one lacks
# (). Only the id is resolved here — _source_for_aspiration() below
# derives the --source and must keep doing so for an operator-supplied
# --target-asp.
try:
    from _escalation_target import resolve as _resolve_asp  # noqa: E402
    DEFAULT_TARGET_ASP, _ASP_VIA = _resolve_asp(CORE_ROOT, WORLD_DIR, AGENT_DIR)
except Exception:
    DEFAULT_TARGET_ASP, _ASP_VIA = "asp-001", "fallback:import-failed"
DEFAULT_PRIORITY = "MEDIUM"
DEFAULT_CATEGORY = "framework-maintenance"


def _iter_files():
    if WORLD_DIR is not None:
        yield WORLD_DIR / "aspirations.jsonl"
        yield WORLD_DIR / "aspirations-archive.jsonl"
    if AGENT_DIR is not None:
        yield AGENT_DIR / "aspirations.jsonl"
        yield AGENT_DIR / "aspirations-archive.jsonl"


def _source_for_aspiration(asp_id: str) -> str | None:
    """Return the queue ('world' or 'agent') that contains asp_id, or None.

    The filing path must tell _rt.aspirations_add_goal which queue the
    aspiration lives in — the daemon defaults to source='world', so an
    agent-source aspiration (e.g. asp-001 in <agent>/aspirations.jsonl)
    fails with 'aspiration_not_found ... not found in world' without this.
    Mirrors the g-001-24 fix pattern (streak-break-reflector.py).
    Returns None when asp_id is in neither queue, in which case the
    caller falls back to 'world'.
    """
    candidates: list[tuple[Path, str]] = []
    if WORLD_DIR is not None:
        candidates.append((WORLD_DIR / "aspirations.jsonl", "world"))
    if AGENT_DIR is not None:
        candidates.append((AGENT_DIR / "aspirations.jsonl", "agent"))
    for path, source in candidates:
        if not path.exists():
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        asp = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if asp.get("id") == asp_id:
                        return source
        except OSError:
            continue
    return None


def _latest_goal_completion() -> tuple[datetime | None, str | None]:
    """Scan all aspiration files for the most-recent goal completed_date.

    Returns (latest_dt, source_goal_id). Either may be None if nothing found.
    """
    latest_dt = None
    latest_id = None
    from _fresh_read import refresh_for_read
    for path in _iter_files():
        if path.name == "aspirations-archive.jsonl":
            # The eager pull never re-pulls an archive ().
            refresh_for_read(path, label="inactivity-detector")
        if not path.exists():
            continue
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    asp = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for g in asp.get("goals", []):
                    cd = g.get("completed_date")
                    if not cd:
                        continue
                    try:
                        dt = datetime.fromisoformat(str(cd))
                    except (ValueError, TypeError):
                        continue
                    if latest_dt is None or dt > latest_dt:
                        latest_dt = dt
                        latest_id = g.get("id")
    return latest_dt, latest_id


def _existing_inactivity_investigate(asp_id: str) -> str | None:
    """Return goal_id of any open Investigate referencing inactivity in the
    target aspiration."""
    if WORLD_DIR is None:
        return None
    paths = [WORLD_DIR / "aspirations.jsonl"]
    if AGENT_DIR is not None:
        paths.append(AGENT_DIR / "aspirations.jsonl")
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                asp = json.loads(line)
            except json.JSONDecodeError:
                continue
            if asp.get("id") != asp_id:
                continue
            for g in asp.get("goals", []):
                title = (g.get("title") or "").lower()
                if "inactivity" not in title:
                    continue
                if g.get("status") not in TERMINAL_STATUSES:
                    return g.get("id")
    return None


def _file_investigate(asp_id: str, silence_hours: float, latest_id: str | None,
                      dry_run: bool) -> tuple[bool, str]:
    title = (f"Investigate: Inactivity — no goal completions in "
             f"{silence_hours:.1f}h")
    description = (
        f"No goal completions detected across world + agent queues in the "
        f"last {silence_hours:.1f} hours"
        f"{f' (most recent: {latest_id})' if latest_id else ''}.\n\n"
        f"Possible causes:\n"
        f"  - Loop blocked at a phase or sleeping past expected wake\n"
        f"  - All goals deferred or claimed elsewhere\n"
        f"  - Selector saturation (cargo-cult / class-balance penalties "
        f"blocking eligible work)\n"
        f"  - Infrastructure dependency unavailable\n"
        f"  - Agent session ended without /stop (stale RUNNING state)\n\n"
        f"Diagnose and produce a short root-cause note. If structural "
        f"(framework drift / config), file a follow-up Idea. If transient "
        f"(in-flight work just hadn't completed yet), close routine."
    )
    payload = {
        "title": title,
        "description": description,
        "priority": DEFAULT_PRIORITY,
        "category": DEFAULT_CATEGORY,
        "participants": ["agent"],
        "verification": {
            "outcomes": ["Root-cause note recorded; transient or "
                         "structural classification made"],
            "checks": [], "preconditions": [],
        },
        "origin_signal": "investigate:inactivity-silence",
    }
    # Resolve which queue asp_id lives in so the daemon add-goal call routes
    # correctly. Without this, _rt.aspirations_add_goal defaults to
    # source="world" and agent-source aspirations (e.g. ) fail with
    # "aspiration_not_found ... not found in world" (, ).
    source = _source_for_aspiration(asp_id) or "world"
    if dry_run:
        print(f"[dry-run] would file Investigate on {asp_id} (source={source}): {title}")
        return True, "dry-run"
    try:
        record = _rt.aspirations_add_goal(asp_id, payload, source=source)
        return True, record.get("goal_id") or record.get("id") or "filed"
    except _rt.RtError as e:
        return False, (e.body or str(e)).strip()[:200]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--silence-hours", type=float, default=DEFAULT_SILENCE_HOURS,
                   help=f"Silence threshold (default {DEFAULT_SILENCE_HOURS}h)")
    p.add_argument("--target-asp", default=DEFAULT_TARGET_ASP,
                   help=f"Aspiration to file Investigate on "
                        f"(default {DEFAULT_TARGET_ASP})")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    latest_dt, latest_id = _latest_goal_completion()
    now = datetime.now()
    if latest_dt is None:
        print("[inactivity] no goal completions found anywhere — fresh world?")
        return 0

    silent_hours = (now - latest_dt).total_seconds() / 3600.0
    print(f"[inactivity] latest completion: {latest_id} at "
          f"{latest_dt.isoformat(timespec='seconds')} "
          f"({silent_hours:.2f}h ago)")

    if silent_hours < args.silence_hours:
        return 0

    # Self-dedup: don't file if a recent inactivity Investigate is open
    existing = _existing_inactivity_investigate(args.target_asp)
    if existing:
        print(f"[inactivity] dedup hit — {existing} already open on "
              f"{args.target_asp}; skipping")
        return 0

    ok, msg = _file_investigate(args.target_asp, silent_hours,
                                  latest_id, args.dry_run)
    if ok:
        print(f"[inactivity] filed Investigate on {args.target_asp}: {msg}")
        return 0
    print(f"[inactivity] WARN: filing failed: {msg}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
