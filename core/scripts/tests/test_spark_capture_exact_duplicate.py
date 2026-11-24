""" - spark_capture does not re-add a byte-identical relay.

THE DEFECT (foxtrot datum, 2026-11-15): 5 of the 6 entries in a spark_capture slot
were one worker relay -- same goal_id, same 1,672-character observation -- under
five different `_item_ts` stamps. `cmd_append` stamps `_item_ts` on every append, so
a whole-record comparison can never match, and four redundant copies pinned cap
slots. The knowledge_debt half of the same goal (upsert by node_key) landed on
2026-08-06 (g-001-07) in both twins; this pins the spark_capture half.

THE RULE UNDER TEST: key (goal_id, observation, sq_trigger), spark_capture ONLY.
A copy that matches is not appended; a load_bearing flag on the copy is kept on the
held entry. Anything that differs in one key part is a different entry, and other
slots (sensory_buffer repeats carry signal) are untouched.

BOTH TWINS (guard-742): wm_write.py append_slot is the LIVE path, wm.py cmd_append the
CLI copy. Every case runs against both, and each has a positive control in the same
run: a different observation IS appended, so a writer that drops everything fails.

Run:
  STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_spark_capture_exact_duplicate.py -q
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(TESTS_DIR), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import wm  # noqa: E402
import test_wm_append_unflagged_relay_warning as base  # noqa: E402  (its fixtures, not its tests)

BASE_ENTRY = {"goal_id": "g-115-5034", "category": "framework",
              "observation": "ONE RELAY: the same words every time.",
              "sq_trigger": "sq-013"}

# (name, items appended in order, expected observations held after, expected load_bearing flags)
CASES = [
    ("identical copies collapse to one",
     [dict(BASE_ENTRY), dict(BASE_ENTRY), dict(BASE_ENTRY)], 1),
    ("a different observation is a second entry (positive control)",
     [dict(BASE_ENTRY), {**BASE_ENTRY, "observation": "ANOTHER RELAY."}], 2),
    ("a different goal_id is a second entry",
     [dict(BASE_ENTRY), {**BASE_ENTRY, "goal_id": "g-115-5035"}], 2),
    ("a different sq_trigger is a second entry",
     [dict(BASE_ENTRY), {**BASE_ENTRY, "sq_trigger": None}], 2),
]


def _daemon_slot(items):
    """Append items in order to a fresh in-process daemon; return the Body WM's
    spark_capture list as written on disk."""
    from _daemon_fixture import DaemonFixture

    prev = sys.modules.get("body_capture_carrier")
    try:
        with tempfile.TemporaryDirectory() as tmpd:
            world = Path(tmpd) / "world"
            world.mkdir()
            with DaemonFixture(world, agent="alpha") as df:
                cfg = df.project_root / "core" / "config"
                cfg.mkdir(parents=True, exist_ok=True)
                (cfg / "memory-pipeline.yaml").write_text(
                    yaml.safe_dump(base.PRUNING), encoding="utf-8")
                wm_path = (df.project_root / "agents" / "alpha" / "sessions"
                           / base.SID / base.WM_FILE)
                base._seed(wm_path)
                base._seed(df.project_root / "agents" / "alpha" / "session" / base.WM_FILE)
                for item in items:
                    base._post_append(df.port, "spark_capture", dict(item), base.SID)
                doc = yaml.safe_load(wm_path.read_text(encoding="utf-8"))
                return list((doc.get("slots") or {}).get("spark_capture")
                            or doc.get("spark_capture") or [])
    finally:
        if prev is None:
            sys.modules.pop("body_capture_carrier", None)
        else:
            sys.modules["body_capture_carrier"] = prev


def _cli_slot(items, monkeypatch):
    base._real_carrier_with_noop_mirror(monkeypatch)
    with base._BodyWM(body_shaped=True) as b:
        for item in items:
            saved = sys.stdin
            sys.stdin = io.StringIO(json.dumps(item))
            try:
                wm.cmd_append(SimpleNamespace(slot="spark_capture"))
            finally:
                sys.stdin = saved
        import os
        doc = yaml.safe_load(Path(os.environ["BODY_WM_PATH"]).read_text(encoding="utf-8"))
        return list((doc.get("slots") or {}).get("spark_capture")
                    or doc.get("spark_capture") or [])


@pytest.mark.parametrize("name,items,expected", CASES, ids=[c[0] for c in CASES])
def test_live_daemon_slot_length(name, items, expected):
    assert len(_daemon_slot(items)) == expected, name


@pytest.mark.parametrize("name,items,expected", CASES, ids=[c[0] for c in CASES])
def test_cli_twin_slot_length(name, items, expected, monkeypatch):
    assert len(_cli_slot(items, monkeypatch)) == expected, name


def test_a_flag_on_the_copy_is_kept_on_the_held_entry_in_both_twins(monkeypatch):
    items = [dict(BASE_ENTRY), {**BASE_ENTRY, "load_bearing": True}]
    for held in (_daemon_slot(items), _cli_slot(items, monkeypatch)):
        assert len(held) == 1
        assert held[0].get("load_bearing") is True, held


def test_other_slots_are_untouched_by_the_rule():
    """sensory_buffer repeats carry signal: the same item twice stays twice."""
    from _daemon_fixture import DaemonFixture

    prev = sys.modules.get("body_capture_carrier")
    try:
        with tempfile.TemporaryDirectory() as tmpd:
            world = Path(tmpd) / "world"
            world.mkdir()
            with DaemonFixture(world, agent="alpha") as df:
                cfg = df.project_root / "core" / "config"
                cfg.mkdir(parents=True, exist_ok=True)
                (cfg / "memory-pipeline.yaml").write_text(
                    yaml.safe_dump(base.PRUNING), encoding="utf-8")
                wm_path = (df.project_root / "agents" / "alpha" / "sessions"
                           / base.SID / base.WM_FILE)
                base._seed(wm_path)
                base._seed(df.project_root / "agents" / "alpha" / "session" / base.WM_FILE)
                doc = yaml.safe_load(wm_path.read_text(encoding="utf-8"))
                doc["slots"]["exp_capture"] = []
                wm_path.write_text(yaml.safe_dump(doc), encoding="utf-8")
                for _ in range(2):
                    base._post_append(df.port, "exp_capture", dict(BASE_ENTRY), base.SID)
                held = yaml.safe_load(wm_path.read_text(encoding="utf-8"))
                lane = (held.get("slots") or {}).get("exp_capture") or held.get("exp_capture")
                assert len(lane) == 2, lane
    finally:
        if prev is None:
            sys.modules.pop("body_capture_carrier", None)
        else:
            sys.modules["body_capture_carrier"] = prev
