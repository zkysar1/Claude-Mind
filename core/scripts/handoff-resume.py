#!/usr/bin/env python3
"""Read the carried handoff for boot Step 0.5's resume sub-steps (3, 4b, 4c).

Boot Step 0.5 had the model apply three fixed rules to handoff.yaml by hand
before it is consumed:
  3   decisions_locked: drop an entry when current_session - made_session > 3;
      a world_claim with evidence_strength weak goes at a delta of 1, moderate
      at 2. Every entry must carry `kind`.
  4b  knowledge_debts_pending: seed the knowledge_debt working-memory slot,
      promoting any debt with sessions_deferred >= 2 to priority HIGH.
  4c  critical_path: render the CRITICAL PATH lines.
This script applies them and prints JSON. Clearing a goal's defer that cites an
expired world_claim stays with the model: which goal "references" a decision
is a reading, not a field.

current_session is handoff.session_number + 1: consolidation writes the ended
session's session_count there, and the loop increments session_count only at
its first iteration after boot. --current-session overrides it.

--seed-debts writes the promoted debt list to the knowledge_debt slot with
wm-set.sh (only when the handoff carries debts). Without it nothing is written.

Usage: handoff-resume.py [--handoff PATH] [--current-session N] [--seed-debts]
Exit 0 with JSON ({"present": false} when there is no handoff); exit 2 with
{"error": ...} when the handoff cannot be parsed or a debt seed fails.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

GENERAL_TTL = 3
WORLD_CLAIM_TTL = {"weak": 1, "moderate": 2}
PROMOTE_AT = 2


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def split_decisions(entries, current):
    """(kept, expired, missing_kind) under the sub-step 3 rules."""
    kept, expired, missing_kind = [], [], []
    for d in entries or []:
        if not isinstance(d, dict):
            continue
        if not d.get("kind"):
            missing_kind.append(d)
        made = _int(d.get("made_session"))
        delta = current - made if made is not None and current is not None else None
        reason = None
        if delta is not None and delta > GENERAL_TTL:
            reason = f"age {delta} > {GENERAL_TTL} sessions"
        elif d.get("kind") == "world_claim" and delta is not None:
            ttl = WORLD_CLAIM_TTL.get(str(d.get("evidence_strength") or "").lower())
            if ttl is not None and delta >= ttl:
                reason = f"{d.get('evidence_strength')} evidence, age {delta} >= {ttl}"
        if reason:
            expired.append({**d, "expired_because": reason})
        else:
            kept.append(d)
    return kept, expired, missing_kind


def promote_debts(debts):
    out, promoted = [], 0
    for e in debts or []:
        if isinstance(e, dict):
            e = dict(e)
            if (_int(e.get("sessions_deferred")) or 0) >= PROMOTE_AT and str(e.get("priority", "")).upper() != "HIGH":
                e["priority"] = "HIGH"
                promoted += 1
        out.append(e)
    high = sum(1 for e in out if isinstance(e, dict) and str(e.get("priority", "")).upper() == "HIGH")
    return out, promoted, high


def critical_path_lines(cp):
    if not isinstance(cp, dict):
        return []
    pb = cp.get("primary_blocker")
    if not isinstance(pb, dict):
        return []
    lines = [f"CRITICAL PATH: {pb.get('title', '')} [{pb.get('goal_id', '')}] — blocks "
             f"{pb.get('downstream_count', cp.get('downstream_count', '?'))} goals "
             f"({cp.get('blocked_fraction', '?')} of active work)",
             f"  Cause: {pb.get('cause', '')}"]
    tops = cp.get("top_bottlenecks") or []
    if len(tops) > 1:
        for b in tops[1:]:
            if isinstance(b, dict):
                lines.append(f"  Also blocking: {b.get('title', '')} ({b.get('downstream_count', '?')} downstream)")
    return lines


def resume(handoff, current=None):
    session_number = _int(handoff.get("session_number"))
    if current is None:
        current = session_number + 1 if session_number is not None else None
    kept, expired, missing_kind = split_decisions(handoff.get("decisions_locked"), current)
    debts, promoted, high = promote_debts(handoff.get("knowledge_debts_pending"))
    return {
        "present": True,
        "session_number": session_number,
        "current_session": current,
        "decisions_locked": kept,
        "decisions_expired": expired,
        "decisions_missing_kind": len(missing_kind),
        "knowledge_debts": debts,
        "debts_carried": len(debts),
        "debts_promoted": promoted,
        "debts_high": high,
        "critical_path_lines": critical_path_lines(handoff.get("critical_path")),
    }


def seed_debts(debts):
    from _runtime_bash import bash_cmd
    p = subprocess.run(bash_cmd(SCRIPT_DIR / "wm-set.sh", "knowledge_debt"), input=json.dumps(debts),
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stderr.strip()[:200]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--handoff", help="handoff file (default: <agent>/session/handoff.yaml)")
    ap.add_argument("--current-session", type=int)
    ap.add_argument("--seed-debts", action="store_true")
    a = ap.parse_args()
    if a.handoff:
        path = Path(a.handoff)
    else:
        from _paths import AGENT_DIR
        path = Path(AGENT_DIR) / "session" / "handoff.yaml"
    if not path.exists():
        print(json.dumps({"present": False, "handoff": str(path)}))
        return 0
    try:
        import yaml
        handoff = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(handoff, dict):
            raise ValueError("handoff is not a mapping")
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"error": f"handoff unreadable: {e}", "handoff": str(path)}))
        return 2
    out = resume(handoff, a.current_session)
    out["debts_seeded"] = False
    if a.seed_debts and out["knowledge_debts"]:
        rc, err = seed_debts(out["knowledge_debts"])
        if rc != 0:
            out["error"] = f"wm-set knowledge_debt exit {rc}: {err}"
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 2
        out["debts_seeded"] = True
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
