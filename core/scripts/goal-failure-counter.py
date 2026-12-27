#!/usr/bin/env python3
"""goal-failure-counter.py: the circuit-breaker counter pair, written under the WM lock.

The aspirations loop's circuit breaker (digest Phase 5.3 and 5.5) counts how
many times in a row the SAME goal failed verify, and trips at three. Until
this script the model kept the pair (consecutive_goal_failures,
last_failed_goal_id) in its context, did the arithmetic by hand, and the
learning gate overlaid the two values onto loop_state at LOOP_CONTINUE. Every
other loop_state counter already had a bash writer; this was the last pair
without one (recurring-close.sh and the learning-gate comment both say so).

Subcommands
  record --goal-id G --verify-outcome V [--outcome deep|routine]
      Phase 5.3. V != completed: same goal as last_failed_goal_id adds one
      (consecutive_goal_failures += 1), a new goal starts the count at 1.
      V == completed with --outcome deep and G != last_failed_goal_id resets
      the count to 0 (the digest's Phase 4.1 Block B reset, which neither
      bash streak writer carried). Any other completed close leaves it alone.
  reset
      Phase 5.5, after the escalation is posted: consecutive_goal_failures = 0.
  read
      Print the pair without writing.

Every subcommand prints one JSON object on stdout:
  {"action", "consecutive_goal_failures", "last_failed_goal_id",
   "threshold", "trip"}
trip is true when the count is at or above the threshold (3). The model reads
trip instead of comparing the counter itself.

Locking: the same WM lock and CAS retry as loop-state-bump-counters.py's
single-field ops, so a concurrent bash writer cannot lose this write.
Fail-open: any error prints {"error": ..., "trip": false} and exits 0; a broken
counter must never stall the loop (the breaker then simply does not trip).
"""

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

THRESHOLD = 3


def _to_int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _update_modified(wm):
    """Advance slot_meta.loop_state (updated_at + update_count, the CAS token),
    as loop-state-bump-counters.py's _update_modified does, so wm-prune's
    stale check and the CAS retry both see this write."""
    from datetime import datetime
    slot_meta = wm.setdefault("slot_meta", {})
    if not isinstance(slot_meta.get("loop_state"), dict):
        slot_meta["loop_state"] = {"updated_at": None, "accessed_at": None, "update_count": 0}
    m = slot_meta["loop_state"]
    m["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    m["update_count"] = _to_int(m.get("update_count", 0)) + 1


def _signals(wm):
    slots = wm.get("slots") if isinstance(wm, dict) else None
    loop_state = (slots or {}).get("loop_state")
    signals = (loop_state or {}).get("signals") if isinstance(loop_state, dict) else None
    return signals if isinstance(signals, dict) else {}


def apply(signals, action, goal_id=None, verify_outcome=None, outcome=None):
    """Mutate signals in place. Return (changed, action_label)."""
    count = _to_int(signals.get("consecutive_goal_failures", 0))
    last = signals.get("last_failed_goal_id")
    if action == "reset":
        if count == 0:
            return False, "unchanged"
        signals["consecutive_goal_failures"] = 0
        return True, "reset"
    if action != "record":
        return False, "unchanged"
    if verify_outcome != "completed":
        if goal_id and goal_id == last:
            count += 1  # consecutive_goal_failures += 1 (same goal failed again)
            label = "incremented"
        else:
            signals["last_failed_goal_id"] = goal_id
            count = 1
            label = "started"
        signals["consecutive_goal_failures"] = count
        return True, label
    if outcome == "deep" and goal_id != last and count != 0:
        signals["consecutive_goal_failures"] = 0
        return True, "reset"
    return False, "unchanged"


def _result(signals, label):
    count = _to_int(signals.get("consecutive_goal_failures", 0))
    return {
        "action": label,
        "consecutive_goal_failures": count,
        "last_failed_goal_id": signals.get("last_failed_goal_id"),
        "threshold": THRESHOLD,
        "trip": count >= THRESHOLD,
    }


def run(wm_path, action, goal_id=None, verify_outcome=None, outcome=None):
    """Lock + CAS read-modify-write of loop_state.signals. Returns the result dict."""
    import yaml
    from _fileops import acquire_lock, release_lock, loop_state_cas_retry, durable_write_text

    wm_path = Path(wm_path)
    if not wm_path.exists():
        return {"error": f"no working memory at {wm_path}", "trip": False}

    def _read():
        return yaml.safe_load(wm_path.read_text(encoding="utf-8")) or {}

    if action == "read":
        return _result(_signals(_read()), "read")

    box = {}

    def _mutate(wm):
        if not isinstance(wm, dict):
            return False
        slots = wm.get("slots") or {}
        loop_state = slots.get("loop_state")
        if not isinstance(loop_state, dict):
            from _loop_state_defaults import defaults as _loop_state_defaults
            loop_state = _loop_state_defaults()
        signals = loop_state.get("signals")
        if not isinstance(signals, dict):
            signals = {}
        changed, label = apply(signals, action, goal_id, verify_outcome, outcome)
        box["result"] = _result(signals, label)
        if not changed:
            return False
        loop_state["signals"] = signals
        slots["loop_state"] = loop_state
        wm["slots"] = slots
        _update_modified(wm)
        return True

    def _write(wm):
        tmp = wm_path.with_suffix(wm_path.suffix + ".tmp")
        durable_write_text(tmp, yaml.safe_dump(wm, sort_keys=False))
        tmp.replace(wm_path)

    lock_path = wm_path.with_suffix(".lock")
    acquire_lock(lock_path, stale_seconds=10)
    try:
        loop_state_cas_retry(_read, _mutate, _write)
    finally:
        release_lock(lock_path)
    return box.get("result") or {"error": "no result", "trip": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    rec = sub.add_parser("record", help="Phase 5.3: record a verify outcome")
    rec.add_argument("--goal-id", required=True)
    rec.add_argument("--verify-outcome", required=True,
                     help="completed | blocked | skipped | released | ...")
    rec.add_argument("--outcome", choices=["deep", "routine"], default=None)
    sub.add_parser("reset", help="Phase 5.5: zero the count after escalating")
    sub.add_parser("read", help="print the pair without writing")
    for p in sub.choices.values():
        p.add_argument("--wm-path", default=None,
                       help="working-memory file (default: this process's WM)")
    args = parser.parse_args(argv)

    try:
        if args.wm_path:
            wm_path = Path(args.wm_path)
        else:
            from wm import wm_path as _resolve_wm_path
            wm_path = _resolve_wm_path()
        result = run(wm_path, args.action,
                     getattr(args, "goal_id", None),
                     getattr(args, "verify_outcome", None),
                     getattr(args, "outcome", None))
    except Exception as e:  # fail-open: never stall the loop
        result = {"error": f"{type(e).__name__}: {e}", "trip": False}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
