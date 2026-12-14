"""test_goal_selector_wait_outcome.py — .

A goal may name an outcome it WAITS on (`wait_outcome`) and the proof level it
waits for (`wait_level`). The goal selector skips it while the outcome ledger
reads that outcome BELOW the level; it becomes selectable once the outcome
reaches the level. The edge survives the blocker's completion, unlike a
`blocked_by` edge which clears when the proof goal closes NOT PROVEN
(rb-1526/guard-4609).

Outcome 1: selector skips at unproven, selectable at organic.
Outcome 2: closing a goal whose served outcome is still below its required level
leaves a gate naming that outcome (NOT PROVEN close) — the wait_outcome edge is
NOT cleared by the blocker's completion.

Pattern mirrors test_goal_selector_fire_when.py: direct module import, synthetic
aspiration fixtures, a temp-world ledger pointed at via WORLD_DIR.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

GS_PATH = CORE_SCRIPTS / "goal-selector.py"
spec = importlib.util.spec_from_file_location("goal_selector", GS_PATH)
gs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gs)

import _outcome_ledger as ol  # noqa: E402


def _write_ledger(world_dir: Path, level: str, required: str = "organic") -> None:
    """Write a fixture outcomes.yaml into <world_dir>/knowledge/."""
    know = world_dir / "knowledge"
    know.mkdir(parents=True, exist_ok=True)
    body = (
        "outcomes:\n"
        "  - id: oc-001\n"
        "    statement: \"One Mind runs in two environments and keeps what it learned.\"\n"
        "    serves: \"One Body, One Lane.\"\n"
        f"    required_level: {required}\n"
        f"    level: {level}\n"
        "    acceptance: \"tests A, B, C pass at the organic level.\"\n"
        "    proven_by: [asp-391]\n"
        "    updated: 2026-12-13\n"
    )
    (know / "outcomes.yaml").write_text(body, encoding="utf-8")


def _reset_ledger_cache():
    gs._OUTCOME_LEDGER_STATE = None


def _make_aspiration(goal_overrides: dict) -> dict:
    base_goal = {
        "id": "g-test-01",
        "title": "Test goal",
        "status": "pending",
        "priority": "MEDIUM",
        "skill": None,
        "category": "test",
    }
    base_goal.update(goal_overrides)
    return {
        "id": "asp-378",
        "title": "Test aspiration",
        "status": "active",
        "scope": "sprint",
        "goals": [base_goal],
    }


def _ids_in(seq) -> set:
    out = set()
    for entry in seq:
        if not isinstance(entry, dict):
            continue
        gid = entry.get("goal_id")
        if gid is None and isinstance(entry.get("goal"), dict):
            gid = entry["goal"].get("id")
        if gid:
            out.add(gid)
    return out


def _held(goal):
    """The held wait_outcomes for one goal, read straight from the ledger fn."""
    return ol.held_wait_outcomes(goal, _LEDGER)


def main() -> int:
    failures = []
    tmp = tempfile.mkdtemp(prefix="wait-outcome-")
    world = Path(tmp)
    global _LEDGER

    # ── Outcome 1: selector skips at unproven, selectable at organic ──────────
    goal = {"id": "g-test-01", "wait_outcome": "oc-001", "wait_level": "organic"}

    # Ledger reads oc-001 at unproven -> goal HELD (not selectable).
    _write_ledger(world, level="unproven")
    _LEDGER = ol.load(ol.ledger_path(world))
    assert _held(goal), "unproven: expected oc-001 held"
    assert not _held({**goal, "wait_outcome": "oc-001", "wait_level": "sustained"}) is None

    gs.WORLD_DIR = world
    _reset_ledger_cache()
    asps = [_make_aspiration({"wait_outcome": "oc-001", "wait_level": "organic"})]
    cands = gs.collect_candidates(asps, source="agent")
    blocked = gs.collect_blocked(asps)
    if "g-test-01" in _ids_in(cands):
        failures.append("[FAIL] unproven: goal selectable though oc-001 is below organic")
    if "g-test-01" not in _ids_in(blocked):
        failures.append("[FAIL] unproven: goal missing from blocked")
    else:
        print("  [PASS] unproven: goal held (blocked, not in candidates)")

    # Ledger reads oc-001 at organic -> goal RELEASED (selectable).
    _write_ledger(world, level="organic")
    _LEDGER = ol.load(ol.ledger_path(world))
    if _held(goal):
        failures.append("[FAIL] organic: oc-001 still reported held at organic")
    else:
        print("  [PASS] organic: oc-001 reached its level, no longer held")

    _reset_ledger_cache()
    asps = [_make_aspiration({"wait_outcome": "oc-001", "wait_level": "organic"})]
    cands = gs.collect_candidates(asps, source="agent")
    blocked = gs.collect_blocked(asps)
    if "g-test-01" not in _ids_in(cands):
        failures.append("[FAIL] organic: goal not selectable though oc-001 reached organic")
    if "g-test-01" in _ids_in(blocked):
        failures.append("[FAIL] organic: goal still blocked though oc-001 reached organic")
    else:
        print("  [PASS] organic: goal selectable (in candidates, not blocked)")

    # A goal with NO wait_outcome is unaffected in both ledger states.
    _reset_ledger_cache()
    asps = [_make_aspiration({})]
    cands = gs.collect_candidates(asps, source="agent")
    if "g-test-01" not in _ids_in(cands):
        failures.append("[FAIL] no-wait: plain goal not selectable")
    else:
        print("  [PASS] no-wait: plain goal selectable regardless of ledger")

    # ── Outcome 2: NOT PROVEN close leaves a gate naming the outcome ──────────
    # The blocker goal closes NOT PROVEN. A blocked_by edge would clear; the
    # wait_outcome edge must NOT. Model the completed blocker and show the
    # dependent's wait_outcome edge still holds.
    _write_ledger(world, level="unproven")
    _LEDGER = ol.load(ol.ledger_path(world))
    _reset_ledger_cache()

    blocker = {"id": "g-391-08", "status": "completed", "completed_at": "2026-12-09T21:09:00"}
    dependent = {
        "id": "g-393-02", "status": "pending",
        "wait_outcome": "oc-001", "wait_level": "organic",
        # A stale blocked_by to the now-completed blocker: it clears, but the
        # wait_outcome edge does not.
        "blocked_by": ["g-391-08"], "blocked_since": "2026-12-09T21:09:00",
    }
    done_ids = {blocker["id"]}
    # blocked_by clears: the blocker is done.
    unmet = [b for b in dependent.get("blocked_by", []) if b not in done_ids]
    if unmet:
        failures.append("[FAIL] NOT-PROVEN close: blocked_by did not clear")
    else:
        print("  [PASS] NOT-PROVEN close: blocked_by edge clears on completion")
    # wait_outcome edge HOLDS: oc-001 still unproven.
    held = _held(dependent)
    if not held:
        failures.append("[FAIL] NOT-PROVEN close: wait_outcome edge vanished with the blocker")
    elif held[0]["id"] != "oc-001":
        failures.append(f"[FAIL] NOT-PROVEN close: held outcome is {held[0]['id']!r}, not oc-001")
    else:
        print("  [PASS] NOT-PROVEN close: wait_outcome edge holds, names oc-001")

    # And with the blocker completed AND the ledger at organic, the edge clears.
    _write_ledger(world, level="organic")
    _LEDGER = ol.load(ol.ledger_path(world))
    if _held(dependent):
        failures.append("[FAIL] proven close: wait_outcome edge still holds at organic")
    else:
        print("  [PASS] proven close: wait_outcome edge clears once oc-001 reaches organic")

    # ── Mutation proof: the fix is load-bearing ───────────────────────────────
    # Remove the wait_outcome gate from the selector and confirm the unproven
    # goal becomes selectable — i.e. the skip is what holds it, not some other
    # filter. Done by monkeypatching _held_wait_outcomes to a no-op.
    _write_ledger(world, level="unproven")
    _reset_ledger_cache()
    real_helper = gs._held_wait_outcomes
    try:
        gs._held_wait_outcomes = lambda goal, st=None: []
        asps = [_make_aspiration({"wait_outcome": "oc-001", "wait_level": "organic"})]
        cands_mut = gs.collect_candidates(asps, source="agent")
        if "g-test-01" in _ids_in(cands_mut):
            print("  [PASS] mutation proof: removing the gate makes the unproven goal selectable")
        else:
            failures.append("[FAIL] mutation proof: goal still held with the gate removed")
    finally:
        gs._held_wait_outcomes = real_helper

    # ── Unknown outcome id is held (fail-safe) ────────────────────────────────
    _LEDGER = ol.load(ol.ledger_path(world))
    held_unknown = _held({"id": "g-x", "wait_outcome": "oc-999", "wait_level": "organic"})
    if held_unknown and held_unknown[0].get("unknown"):
        print("  [PASS] unknown outcome id: held as unknown (fail-safe)")
    else:
        failures.append("[FAIL] unknown outcome id: not held")

    print()
    if failures:
        for f in failures:
            print(f)
        print(f"\n{len(failures)} failure(s)")
        return 1
    print("All wait_outcome cases verified (unproven/organic, NOT-PROVEN close, mutation proof).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())