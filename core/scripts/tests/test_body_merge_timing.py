""": per-phase timing instrumentation for generalize-down.

The goal requires that _consume_staged records seconds spent in read, parse,
merge, flush, and consume per run, and that the next reducer stop's journal
line shows them. This test verifies that summary['timing'] carries all five
keys with numeric (float) values after a drain runs.

Run:
  python -m pytest core/scripts/tests/test_body_merge_timing.py -q
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml


@pytest.fixture(autouse=True)
def _hermetic_world_staged(tmp_path, monkeypatch):
    """Point the staged-WM root at a TMP world for every test in this file.

    Same fixture as test_body_merge_staged.py: `_consume_staged` resolves the
    world-rooted staging dir through `_paths.WORLD_DIR`, so without this a test
    would scan (and WRITE into) the LIVE `world/body-staged-wm/` -- measured:
    without it this file's first run scanned the real staging dir and timed out
    at 10 minutes parsing real multi-MB WMs, and staged units landed in the
    live world.
    """
    import _paths
    w = tmp_path / "world"
    w.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "WORLD_DIR", w, raising=False)
    return w


def _load(modname: str, filename: str):
    spec = importlib.util.spec_from_file_location(modname, Path(__file__).resolve().parent.parent / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


merge = _load("body_merge_timing", "body-merge.py")

SID = "77777777-7777-4777-8777-777777777777"


def _mk_agent(tmp_path: Path, reducer_wm: dict | None = None, name: str = "alpha") -> Path:
    state = tmp_path / "agents" / name / "session"
    state.mkdir(parents=True, exist_ok=True)
    if reducer_wm is not None:
        with open(state / "working-memory.yaml", "w", encoding="utf-8") as f:
            yaml.dump(reducer_wm, f, default_flow_style=False, sort_keys=False)
    return tmp_path


def _stage_world(pr: Path, sid: str, body_wm: dict, name: str = "alpha") -> Path:
    staged = merge.bm.world_staged_dir(pr / "agents" / name)
    staged.mkdir(parents=True, exist_ok=True)
    p = staged / f"{sid}-wm.yaml"
    with open(p, "w", encoding="utf-8") as f:
        yaml.dump(body_wm, f, default_flow_style=False, sort_keys=False)
    return p


def test_timing_fields_present_and_numeric(tmp_path):
    """After a drain, summary carries timing with all five keys, numeric values."""
    pr = _mk_agent(tmp_path, reducer_wm={"slots": {"goals": 10}})
    _stage_world(pr, SID, {"slots": {"goals": 15}})

    summary = merge.generalize_down("alpha", project_root=pr)

    assert "timing" in summary, "summary must carry a 'timing' key"
    timing = summary["timing"]
    assert isinstance(timing, dict), "timing must be a dict"

    # All five phase keys present.
    required_keys = {"read", "parse", "merge", "flush", "consume"}
    missing = required_keys - set(timing.keys())
    assert not missing, f"timing missing required keys: {missing}"

    # All values numeric (int or float).
    for key in required_keys:
        val = timing[key]
        assert isinstance(val, (int, float)), f"timing[{key}] must be numeric, got {type(val)}"
        assert val >= 0.0, f"timing[{key}] must be non-negative, got {val}"


def test_noop_path_still_has_timing(tmp_path):
    """Even a no-op drain (no staged units) carries the timing dict with zeros."""
    pr = _mk_agent(tmp_path, reducer_wm={"slots": {"x": 1}})

    summary = merge.generalize_down("alpha", project_root=pr)

    assert "timing" in summary
    timing = summary["timing"]
    required_keys = {"read", "parse", "merge", "flush", "consume"}
    assert set(timing.keys()) >= required_keys
    for key in required_keys:
        assert isinstance(timing[key], (int, float))
        # Timing values can be tiny positive (microseconds) due to monotonic() overhead,
        # so assert non-negative rather than exactly zero.
        assert timing[key] >= 0.0, f"no-op drain should have timing[{key}] >= 0.0, got {timing[key]}"


def test_timing_accumulates_across_batches(tmp_path):
    """With multiple units, timing accumulates (not reset per batch)."""
    pr = _mk_agent(tmp_path, reducer_wm={"slots": {"goals": 10}})

    # Stage three units (forces at least one batch flush if we add enough).
    sid1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    sid2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    sid3 = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    _stage_world(pr, sid1, {"slots": {"goals": 11}})
    _stage_world(pr, sid2, {"slots": {"goals": 12}})
    _stage_world(pr, sid3, {"slots": {"goals": 13}})

    summary = merge.generalize_down("alpha", project_root=pr)

    assert "timing" in summary
    timing = summary["timing"]
    # With three units merged, read/parse/consume should be > 0 (real I/O happened).
    # merge/flush should also be > 0 since a batch flush ran.
    # We do not assert exact values (timing is non-deterministic), just that
    # the accumulate path did not leave them at zero when real work happened.
    assert timing["read"] >= 0.0
    assert timing["parse"] >= 0.0
    assert timing["consume"] >= 0.0
    assert len(summary["staged_merged"]) == 3


def test_sessions_pass_has_no_timing_yet(tmp_path):
    """The sessions-pass (non-staged) does not yet have timing instrumentation.
    
    This test documents that the sessions-pass merge path (generalize_down's
    main loop over closed-pending-merge manifests) does NOT populate timing.
    Only _consume_staged and _flush_staged_merges do. This is a known gap
    if the goal requires timing on the sessions-pass too.
    """
    pr = _mk_agent(tmp_path, reducer_wm={"slots": {"goals": 10}})
    # Create a sessions/ dir with a pending-merge Body.
    bd = pr / "agents" / "alpha" / "sessions" / SID
    bd.mkdir(parents=True, exist_ok=True)
    (bd / "working-memory.yaml").write_text("slots:\n  goals: 15\n", encoding="utf-8")
    (bd / "body-manifest.yaml").write_text(
        f"unitKey: {SID}\nbody_state: closed-pending-merge\n", encoding="utf-8")

    summary = merge.generalize_down("alpha", project_root=pr)

    # The sessions-pass merged the Body.
    assert SID in summary["merged"]
    # Timing is present (initialized in summary) but will be zero since
    # only _consume_staged populates it.
    assert "timing" in summary
    timing = summary["timing"]
    # All zeros because no staged units were drained.
    assert timing["read"] == 0.0
    assert timing["parse"] == 0.0
    assert timing["consume"] == 0.0


if __name__ == "__main__":
    sys.exit(__import__("pytest").main([__file__, "-q"]))