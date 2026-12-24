"""Tests for the body-diary carrier's COALESCED push ().

The defect: `body_diary_carrier.append_row` did record_local + a whole-file
`push` on EVERY diary append, so one Body session key wrote 718 versions and
549 MB in 24 h for 171 KB of net growth (measured, g-374-2541 progress_note).
The fix coalesces the push to at most once per cadence window, decided by a
box-local marker file OUTSIDE world/ (the daemon sweep never mirrors it); the
daemon's world/ sync sweep (OWNCLOUD_SYNC_INTERVAL, default 120 s) backstops a
Body that goes quiet.

Seams covered:
 1. two rapid appends -> exactly ONE push (the second is inside the window).
 2. an append past the window -> the push fires again.
 3. a FAILED push does not write the marker -> the next append retries.
 4. record_local stays synchronous: the local carrier holds every row
    immediately, even when the push is deferred (the subprocess contract
    test_body_diary_carrier.py::test_worker_append_carries_the_row pins).
 5. the marker lives under agents/<agent>/session/, never under world/.
 6. mutation-proof: removing the marker check makes seam 1 red.

Hermeticity: tmp_path roots, STORAGE_BACKEND=local pin (guard-955), the
module's push is monkeypatched to count calls; nothing touches the live tree.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import body_diary_carrier as bdc  # noqa: E402


def _row(agent: str, sid: str, n: int) -> str:
    return json.dumps({"entry_type": "observation", "goal_id": f"g-{n}",
                       "content": f"row {n}", "body_sid": sid})


def _patch_push(monkeypatch, *, ok=True):
    """Count every push() call; the counter is the seam under test."""
    calls = []

    def fake_push(path):
        calls.append(Path(path))
        return ok

    monkeypatch.setattr(bdc, "push", fake_push)
    return calls


def test_two_rapid_appends_cause_one_push(tmp_path, monkeypatch):
    """Seam 1: the second append is inside the coalescing window."""
    calls = _patch_push(monkeypatch)
    world = tmp_path / "world"
    agent_dir = tmp_path / "agents" / "alpha"
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 1),
                   world_dir=world, agent_dir=agent_dir)
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 2),
                   world_dir=world, agent_dir=agent_dir)
    assert len(calls) == 1, "the second append must not push inside the window"
    # Both rows are in the local carrier immediately (seam 4).
    rows = bdc.read_carrier_lines("alpha", world_dir=world)
    assert len(rows) == 2


def test_append_past_the_window_pushes_again(tmp_path, monkeypatch):
    """Seam 2: once the marker ages past the cadence, the next append pushes."""
    calls = _patch_push(monkeypatch)
    world = tmp_path / "world"
    agent_dir = tmp_path / "agents" / "alpha"
    # A tiny window so the test does not wait 900 s.
    monkeypatch.setenv(bdc._COALESCE_INTERVAL_ENV, "0.05")
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 1),
                   world_dir=world, agent_dir=agent_dir)
    assert len(calls) == 1
    time.sleep(0.12)  # past the 0.05 s window
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 2),
                   world_dir=world, agent_dir=agent_dir)
    assert len(calls) == 2, "an append past the window must push again"


def test_failed_push_retries_on_the_next_append(tmp_path, monkeypatch):
    """Seam 3: a failed push does not write the marker, so the repair contract
    (repair-by-next-append) survives the coalescing."""
    calls = _patch_push(monkeypatch, ok=False)
    world = tmp_path / "world"
    agent_dir = tmp_path / "agents" / "alpha"
    monkeypatch.setenv(bdc._COALESCE_INTERVAL_ENV, "0.0")  # window always open
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 1),
                   world_dir=world, agent_dir=agent_dir)
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 2),
                   world_dir=world, agent_dir=agent_dir)
    assert len(calls) == 2, "a failed push must be retried by the next append"
    marker = bdc._push_marker_path("alpha", "sid-A", agent_dir)
    assert marker is not None and not marker.exists(), \
        "a failed push must not write the marker"


def test_marker_lives_outside_world(tmp_path, monkeypatch):
    """Seam 5: the marker is box-local state under agents/<agent>/session/,
    never under world/ (the daemon sweep must not mirror it)."""
    _patch_push(monkeypatch)
    world = tmp_path / "world"
    agent_dir = tmp_path / "agents" / "alpha"
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 1),
                   world_dir=world, agent_dir=agent_dir)
    marker = bdc._push_marker_path("alpha", "sid-A", agent_dir)
    assert marker is not None
    assert marker.exists(), "a successful push writes the marker"
    assert "world" not in marker.parts, "the marker must never live under world/"
    assert marker.parent.name == "session"


def test_default_interval_is_900():
    """The production cadence matches zeta's modelled lever (a) at >=900 s."""
    assert bdc._COALESCE_INTERVAL_S == 900.0


def test_mutation_no_marker_check_turns_seam1_red(tmp_path, monkeypatch):
    """Seam 6 (mutation-proof, behavioral): if the gate stops reading the
    marker's mtime, every append would push again — the churn this goal fixes.
    Monkeypatch time.time to a fixed instant so a marker written by the first
    push would be seen as infinitely fresh; the gate must still suppress. A
    future edit that drops the mtime comparison makes the second append push,
    and this test fails."""
    calls = _patch_push(monkeypatch)
    world = tmp_path / "world"
    agent_dir = tmp_path / "agents" / "alpha"
    t0 = time.time()
    monkeypatch.setattr(bdc.time, "time", lambda: t0)
    monkeypatch.setenv(bdc._COALESCE_INTERVAL_ENV, "900.0")
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 1),
                   world_dir=world, agent_dir=agent_dir)
    bdc.append_row("alpha", "sid-A", _row("alpha", "sid-A", 2),
                   world_dir=world, agent_dir=agent_dir)
    assert len(calls) == 1, \
        "with a frozen clock the second append must still be inside the window"


def test_source_gate_shapes_present():
    """The gate must resolve its marker path and compare mtimes. Source-level
    tripwire so a refactor that renames the seam is caught, not silent."""
    src = (SCRIPTS / "body_diary_carrier.py").read_text(encoding="utf-8")
    assert "marker.stat().st_mtime" in src, \
        "the coalescing gate must compare the marker's mtime against the cadence"
    assert "_push_marker_path(" in src, "the gate must resolve the marker path"


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))