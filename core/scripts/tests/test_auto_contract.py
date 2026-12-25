"""test_auto_contract.py — auto-contract recurring intervals via cargo-cult-detector.

Covers LifingPolls plan item 4 (2026-05-08): when a recurring goal's
consecutive_deep counter reaches threshold (default 3), the detector's
--contract-mode shrinks interval_hours by divisor (default 1.5×),
capped at floor_ratio × original_interval_hours (default 0.33×).

Lanes:
  1. Above floor: contract divides interval, resets consecutive_deep
  2. At/below floor: files an Idea proposing rebase, resets counter
  3. Original interval recorded on first contract
  4. Dedup: existing Rebase Idea suppresses re-fire
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
DETECTOR = CORE_SCRIPTS / "cargo-cult-detector.py"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _daemon_fixture import DaemonFixture  # noqa: E402


def _make_world(tmp: Path, *, interval_hours: float = 4.0,
                consecutive_deep: int = 0,
                consecutive_routine: int = 0,
                original_interval_hours: float | None = None,
                calibration_exempt: bool | None = None,
                interval_pinned_by: str | None = None,
                interval_min_hours: float | None = None,
                extra_goals: list | None = None) -> Path:
    world = tmp / "world"
    world.mkdir()
    goal = {
        "id": "g-100-01",
        "title": "Recurring deep-prone goal",
        "description": "Test contract",
        "status": "pending",
        "priority": "MEDIUM",
        "recurring": True,
        "interval_hours": interval_hours,
        "consecutive_routine": consecutive_routine,
        "consecutive_deep": consecutive_deep,
        "achievedCount": consecutive_deep + 1,
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive",
        "participants": ["agent"],
    }
    if original_interval_hours is not None:
        goal["original_interval_hours"] = original_interval_hours
    if calibration_exempt is not None:
        goal["calibration_exempt"] = calibration_exempt
    if interval_pinned_by is not None:
        goal["interval_pinned_by"] = interval_pinned_by
    if interval_min_hours is not None:
        goal["interval_min_hours"] = interval_min_hours
    goals = [goal]
    if extra_goals:
        goals.extend(extra_goals)
    asp = {
        "id": "asp-100",
        "title": "Test asp",
        "motivation": "Test",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-05-08T12:00:00",
        "goals": goals,
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _run_contract(world: Path, goal_id: str, dry_run: bool = False):
    env = os.environ.copy()
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(world.parent / "meta")
    env["MIND_AGENT"] = "alpha"
    args = [sys.executable, str(DETECTOR), goal_id, "--contract-mode",
            "--source", "world"]
    if dry_run:
        args.append("--dry-run")
    proc = subprocess.run(args, capture_output=True, text=True,
                          timeout=15, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def _read_goal(world: Path, goal_id: str):
    text = (world / "aspirations.jsonl").read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.strip():
            continue
        asp = json.loads(line)
        for g in asp.get("goals", []):
            if g.get("id") == goal_id:
                return g, asp
    return None, None


# ---- Tests ----------------------------------------------------------------


def test_above_floor_contracts_and_records_original():
    """4h / 1.5 = 2.67h, floor=0.33×4=1.32h → contract fires, records original."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0,
                            consecutive_deep=3)
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        assert "auto-contracted" in out, out
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 2.67, g["interval_hours"]
        assert g["original_interval_hours"] == 4.0, g.get("original_interval_hours")
        assert g["consecutive_deep"] == 0


def test_repeated_contract_uses_recorded_original():
    """A second contract uses original_interval_hours as cap, not current."""
    with tempfile.TemporaryDirectory() as tmpd:
        # Simulate already-contracted state: 2.67h with original=4.0
        world = _make_world(Path(tmpd), interval_hours=2.67,
                            consecutive_deep=3,
                            original_interval_hours=4.0)
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        # 2.67 / 1.5 = 1.78, floor=0.33×4=1.32 → above floor → contracts
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 1.78, g["interval_hours"]
        assert g["original_interval_hours"] == 4.0


def test_at_floor_files_rebase_idea():
    """4h with already-contracted to 1.5h → next contract would be 1.0h, below floor 1.32h → Idea."""
    with tempfile.TemporaryDirectory() as tmpd:
        # interval already at 1.5, original 4.0 → proposed 1.5/1.5=1.0, floor=1.32
        # 1.0 < 1.32 → floor hit
        world = _make_world(Path(tmpd), interval_hours=1.5,
                            consecutive_deep=3,
                            original_interval_hours=4.0)
        with DaemonFixture(world) as df:
            rc, out, err = _run_contract(world, "g-100-01")
            assert rc == 0, err
            assert "floor HIT" in out or "Rebase original" in out, out
            g, asp = _read_goal(world, "g-100-01")
            # interval unchanged
            assert g["interval_hours"] == 1.5
            # consecutive_deep reset after Idea filed
            assert g["consecutive_deep"] == 0
            # Idea filed on the aspiration
            idea_titles = [g.get("title", "") for g in asp["goals"]]
            assert any("Rebase original interval" in t for t in idea_titles), idea_titles


def test_dedup_existing_rebase_idea_suppresses():
    """If a Rebase Idea already exists, second floor-hit doesn't double-file."""
    with tempfile.TemporaryDirectory() as tmpd:
        # Pre-existing Rebase Idea (status pending)
        existing_idea = {
            "id": "g-100-99",
            "title": "Idea: Rebase original interval for g-100-01",
            "description": "pre-existing",
            "status": "pending",
            "priority": "MEDIUM",
            "blocked_by": [],
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
            "origin_signal": "investigate:contract-floor:g-100-01",
            "participants": ["agent"],
        }
        world = _make_world(Path(tmpd), interval_hours=1.5,
                            consecutive_deep=3,
                            original_interval_hours=4.0,
                            extra_goals=[existing_idea])
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        assert "dedup hit" in out, out
        # Counter still reset
        g, asp = _read_goal(world, "g-100-01")
        assert g["consecutive_deep"] == 0
        # Only one Rebase idea
        rebase_count = sum(
            1 for g in asp["goals"]
            if "Rebase original interval" in g.get("title", "")
        )
        assert rebase_count == 1


def test_dry_run_no_writes():
    """--dry-run prints what would happen but doesn't write."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0,
                            consecutive_deep=3)
        rc, out, err = _run_contract(world, "g-100-01", dry_run=True)
        assert rc == 0, err
        assert "DRY-RUN" in out, out
        g, _ = _read_goal(world, "g-100-01")
        # Unchanged
        assert g["interval_hours"] == 4.0
        assert g["consecutive_deep"] == 3


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))


# ---- calibration_exempt () ---------------------------------------
#
# These two are a PAIR and must be read together. They feed the detector
# byte-identical worlds except for one flag, and assert OPPOSITE outcomes --
# guard-3292: a flag that selects between two paths differing in SEMANTICS is
# only verified by an input on which those paths MUST disagree. Asserting the
# exempt case alone would still pass if the flag were ignored and some other
# condition happened to block the contraction.


def test_calibration_exempt_blocks_contraction():
    """Same world as test_above_floor_contracts_and_records_original, plus the
    flag: the goal must NOT be contracted.

    calibration_exempt already opted a goal out of auto-EXTENSION
    (_propose_new_interval, g-115-2049). It was not read on the contract path,
    so an exempt goal could still be auto-SHORTENED one divisor step at a time
    down to floor_ratio x original -- a half-wired opt-out that reads as a full
    exemption at the call site. Measured on g-369-14 (12.0h already walked to
    8.0h, next step 5.33h).
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0,
                            consecutive_deep=3, calibration_exempt=True)
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        assert "EXEMPT" in out, out
        # The contraction line (detector line ~1296) is the only place the goal
        # id follows "auto-contracted" with a colon. Match THAT, not the bare
        # word -- the exempt message itself says "not auto-contracted", so a
        # substring check on the word alone fails against a correct run.
        assert "auto-contracted g-100-01:" not in out, out
        g, _ = _read_goal(world, "g-100-01")
        # Untouched: interval held AND the streak counter is not consumed, so a
        # later un-exempting does not start from a silently-reset counter.
        assert g["interval_hours"] == 4.0, g["interval_hours"]
        assert g["consecutive_deep"] == 3, g["consecutive_deep"]


def test_without_the_flag_the_same_world_still_contracts():
    """The positive control for the test above: identical inputs, flag absent,
    contraction MUST fire. If this ever goes green-by-accident (the world stops
    being contractable for an unrelated reason), the exempt test above proves
    nothing and this one says so."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0,
                            consecutive_deep=3)
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        assert "auto-contracted g-100-01:" in out, out
        assert "EXEMPT" not in out, out
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 2.67, g["interval_hours"]


# ---- : interval_pinned_by (human-pinned cadence) -----------------
# auto-contract lowered a 6h user-directed interval to 4h TWICE; nothing
# distinguished a loop-tuned cadence from a human-pinned one. interval_pinned_by
# carries the directive id and BOTH tuners must refuse to cross it. Each e2e
# decline test is paired with a positive control (same world, unpinned, DOES
# tune), so an over-broad implementation that declined everything fails here
# rather than passing silently (guard-4166).

def _run_extend(world: Path, goal_id: str, dry_run: bool = False):
    """The auto-EXTEND path: main() with no --contract-mode."""
    env = os.environ.copy()
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(world.parent / "meta")
    env["MIND_AGENT"] = "alpha"
    args = [sys.executable, str(DETECTOR), goal_id, "--source", "world"]
    if dry_run:
        args.append("--dry-run")
    proc = subprocess.run(args, capture_output=True, text=True,
                          timeout=15, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def test_pin_declines_tuning_helper(capsys):
    """Unit: the single predicate both tuners consult. Pinned -> True + a decline
    log naming the pin; unpinned (absent OR empty) -> False, no log."""
    import importlib.util as _u
    _spec = _u.spec_from_file_location("cargo_cult_detector", DETECTOR)
    _mod = _u.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    assert _mod._pin_declines_tuning(
        {"interval_pinned_by": "g-115-5767"}, "g-100-01", 6.0, "[cargo-cult]") is True
    out = capsys.readouterr().out
    assert "DECLINED (pinned)" in out and "g-115-5767" in out, out
    assert _mod._pin_declines_tuning({}, "g-100-01", 6.0, "[cargo-cult]") is False
    assert _mod._pin_declines_tuning(
        {"interval_pinned_by": ""}, "g-100-01", 6.0, "[cargo-cult]") is False
    assert capsys.readouterr().out == "", "no log line when unpinned"


def test_pinned_goal_declines_contraction():
    """auto-contract must not cross the pin. Same world as
    test_above_floor_contracts_and_records_original plus the pin -> DECLINED,
    interval unchanged, streak NOT reset (decline is before any side effect)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0, consecutive_deep=3,
                            interval_pinned_by="g-115-5767")
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        assert "DECLINED (pinned)" in out, out
        assert "auto-contracted" not in out, out
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 4.0, g["interval_hours"]
        assert g["consecutive_deep"] == 3, g["consecutive_deep"]


def test_interval_min_hours_declines_contraction_below_floor():
    """: a contraction that would cross interval_min_hours declines
    before any side effect (interval unchanged, streak NOT reset)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0, consecutive_deep=3,
                            interval_min_hours=3.0)
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        assert "DECLINED (floor)" in out, out
        assert "auto-contracted" not in out, out
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 4.0, g["interval_hours"]
        assert g["consecutive_deep"] == 3, g["consecutive_deep"]


def test_interval_min_hours_below_proposal_still_contracts():
    """Positive control for the floor decline: identical world, floor at 2.0h,
    below the 2.67h proposal -> contraction fires. Proves the floor is what
    declines above, not an unrelated reason (guard-4166)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0, consecutive_deep=3,
                            interval_min_hours=2.0)
        rc, out, err = _run_contract(world, "g-100-01")
        assert rc == 0, err
        assert "auto-contracted g-100-01:" in out, out
        assert "DECLINED (floor)" not in out, out
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 2.67, g["interval_hours"]


def test_pinned_goal_declines_extension():
    """auto-extend must not cross the pin -> DECLINED, interval unchanged."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0, consecutive_routine=3,
                            interval_pinned_by="g-115-5767")
        rc, out, err = _run_extend(world, "g-100-01")
        assert rc == 0, err
        assert "DECLINED (pinned)" in out, out
        assert "auto-extended" not in out, out
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 4.0, g["interval_hours"]


def test_unpinned_goal_still_extends():
    """Positive control for the extend decline: identical world, no pin ->
    auto-extend fires (4.0h -> 6.0h). Proves the pin is what declines, not an
    unrelated reason the goal became un-extendable (guard-4166)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), interval_hours=4.0, consecutive_routine=3)
        rc, out, err = _run_extend(world, "g-100-01")
        assert rc == 0, err
        assert "auto-extended" in out, out
        assert "DECLINED (pinned)" not in out, out
        g, _ = _read_goal(world, "g-100-01")
        assert g["interval_hours"] == 6.0, g["interval_hours"]
