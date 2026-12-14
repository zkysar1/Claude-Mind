""": a post stays converted after its goal is evicted, and a digest of
only converted posts is not filed.

Run: py -3 -m pytest core/scripts/tests/test_insight_trigger_sweep_evicted_origins.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(mod_name, file_name):
    spec = importlib.util.spec_from_file_location(mod_name, CORE_SCRIPTS / file_name)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


its = _load("its_evicted_origins_under_test", "insight-trigger-sweep.py")
evictor = _load("evictor_for_sweep_origins", "aspirations-evict-completed.py")


@pytest.fixture
def world(monkeypatch, tmp_path: Path):
    root = tmp_path / "world"
    (root / "board").mkdir(parents=True)
    (root / "aspirations.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "agents").mkdir()
    monkeypatch.setattr(its, "BOARD_DIR", root / "board")
    monkeypatch.setattr(its, "WORLD_ASPS", root / "aspirations.jsonl")
    monkeypatch.setattr(its, "SWEEP_LOCK", tmp_path / "insight-trigger-sweep.lock")
    monkeypatch.setattr(its, "_agents_root", lambda: tmp_path / "agents")
    monkeypatch.setattr(its, "ENV_REGISTRY_DIR", tmp_path / "no-environments")
    monkeypatch.setattr(its, "_self_env", lambda: "test-env")
    monkeypatch.setattr(its, "_local_roster", lambda: (set(), "empty"))
    return root


def _write_asps(world, *asps):
    (world / "aspirations.jsonl").write_text(
        "".join(json.dumps(a) + "\n" for a in asps), encoding="utf-8")


def test_evicted_goals_still_count_their_posts_as_converted(world):
    asp = {"id": "asp-378", "goals": [
        {"id": "g-378-1", "status": "completed", "completed_at": "2026-12-05T10:00:00",
         "origin_signal": "insight_trigger:msg-20261204-000000-echo-001"},
        {"id": "g-378-2", "status": "skipped", "completed_at": "2026-12-05T10:00:00",
         "origin_signal": "board_post:msg-20261204-000000-echo-002"},
    ]}
    evictor._make_evictor(datetime(2026, 12, 6))([asp])
    assert asp["goals"] == []
    _write_asps(world, asp)

    assert its.load_converted_ids() == {"msg-20261204-000000-echo-001",
                                        "msg-20261204-000000-echo-002"}


def test_ledger_counts_a_post_whose_goal_left_no_origin_behind(world):
    """A goal evicted before origins were kept is known only from the ledger row."""
    row = {"ts": "2026-12-05T10:00:00",
           "justification": ("insight-trigger conversion (sweep): msg-20261204-000000-echo-003 "
                             "from echo (msg-id dedup'd; source post is the investigation artifact)"),
           "context": {"goal_id": "g-378-3", "asp_id": "asp-378"}}
    (world / "override-bypass-ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")

    assert its.load_converted_ids() == {"msg-20261204-000000-echo-003"}


def _digest(msg_id, *carried):
    ts = (datetime.now() - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
    tags = ["insight-trigger-out-of-window", "requires_action_by:alpha",
            f"action_type:{its.DIGEST_ACTION}"]
    return json.dumps({"id": msg_id, "author": "zeta", "type": "status", "text": f"test {msg_id}",
                       "tags": tags + [f"{its.OOW_TAG_PREFIX}{m}" for m in carried],
                       "timestamp": ts}) + "\n"


def test_digest_of_only_converted_posts_is_not_filed(world, monkeypatch, capsys):
    _write_asps(world, {"id": "asp-378", "goals": [
        {"id": "g-378-1", "status": "pending", "origin_signal": "insight_trigger:msg-aged-1"}]})
    (world / "board" / "coordination.jsonl").write_text(
        _digest("msg-digest-moot", "msg-aged-1")
        + _digest("msg-digest-mixed", "msg-aged-1", "msg-aged-2"), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["insight-trigger-sweep.py", "--dry-run", "--json"])

    its.main()
    summary = json.loads(capsys.readouterr().out)

    assert [f["trigger"]["msg_id"] for f in summary["filed_details"]] == ["msg-digest-mixed"]
    assert summary["skipped_already_converted"] == 1
    assert summary["conservation"]["holds"] is True
