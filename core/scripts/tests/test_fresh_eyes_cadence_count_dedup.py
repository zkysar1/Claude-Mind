"""count_completed_goals counts an aspiration id ONCE per queue ().

On 2026-11-06 a force-complete of the ACTIVE asp-115 left a completed archive row beside the
live aspiration. The cadence count summed every row of both files, so the same 88 listed and
7,999 evicted completed goals were counted twice and the world-only figure read 26,272 against
18,185: every cadence ritual keyed on it would have fired early on a number that was not real.
The two rows are copies of one record that only grows, so the larger tally stands.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


@pytest.fixture
def mod(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "fresh_eyes_cadence_check_count_dedup", SCRIPTS / "fresh-eyes-cadence-check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m._paths, "WORLD_DIR", tmp_path)
    import _fresh_read
    monkeypatch.setattr(_fresh_read, "refresh_for_read", lambda *a, **k: None)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    return m


def _asp(aid, listed, evicted=0):
    """An aspiration with `listed` completed goals in the list and `evicted` in the census."""
    rec = {"id": aid, "status": "active",
           "goals": [{"id": f"g-{aid}-{i}", "status": "completed"} for i in range(listed)]
           + [{"id": f"g-{aid}-open", "status": "pending"}]}
    if evicted:
        rec["archived_census"] = {"by_status": {"completed": evicted}}
    return rec


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_distinct_ids_sum_as_before(mod, tmp_path):
    """Control: with nothing in both files the figure is the plain sum, listed plus census."""
    _write(tmp_path / "aspirations.jsonl", [_asp("asp-a", 2, 10)])
    _write(tmp_path / "aspirations-archive.jsonl", [_asp("asp-b", 1, 5)])
    assert mod.count_completed_goals(world_only=True) == 12 + 6


def test_an_id_in_both_files_counts_once_at_the_larger_tally(mod, tmp_path):
    _write(tmp_path / "aspirations.jsonl", [_asp("asp-a", 2, 10), _asp("asp-c", 3)])
    _write(tmp_path / "aspirations-archive.jsonl", [_asp("asp-a", 1, 10), _asp("asp-b", 1, 5)])
    # asp-a: live 12 vs archive 11 -> 12 once; asp-b 6; asp-c 3. Summing every row reads 12+3+11+6 = 32.
    assert mod.count_completed_goals(world_only=True) == 12 + 6 + 3


def test_the_archive_row_wins_when_it_holds_the_larger_tally(mod, tmp_path):
    _write(tmp_path / "aspirations.jsonl", [_asp("asp-a", 3)])
    _write(tmp_path / "aspirations-archive.jsonl", [_asp("asp-a", 7)])
    assert mod.count_completed_goals(world_only=True) == 7


def test_the_asp115_numbers(mod, tmp_path):
    """The measured incident: live 90 listed + 7,999 census, archive 88 + 7,999, 10,096 elsewhere."""
    _write(tmp_path / "aspirations.jsonl", [_asp("asp-115", 90, 7999)])
    _write(tmp_path / "aspirations-archive.jsonl", [_asp("asp-115", 88, 7999), _asp("asp-old", 10096)])
    assert mod.count_completed_goals(world_only=True) == 8089 + 10096


def test_duplicate_rows_of_one_id_inside_the_archive_count_once(mod, tmp_path):
    _write(tmp_path / "aspirations.jsonl", [])
    _write(tmp_path / "aspirations-archive.jsonl", [_asp("asp-a", 4), _asp("asp-a", 4)])
    assert mod.count_completed_goals(world_only=True) == 4


def test_the_world_queue_and_an_agent_queue_are_separate_namespaces(mod, tmp_path, monkeypatch):
    agent_dir = tmp_path / "agent-zeta"
    agent_dir.mkdir()
    _write(tmp_path / "aspirations.jsonl", [_asp("asp-a", 5)])
    _write(tmp_path / "aspirations-archive.jsonl", [])
    _write(agent_dir / "aspirations.jsonl", [_asp("asp-a", 2)])
    _write(agent_dir / "aspirations-archive.jsonl", [])
    monkeypatch.setattr(mod._paths, "agent_dir", lambda name: agent_dir)
    monkeypatch.setenv("MIND_AGENT", "zeta")
    assert mod.count_completed_goals(world_only=True) == 5
    assert mod.count_completed_goals(world_only=False) == 5 + 2
