""": a closure pointer (superseded_by) written on a terminal goal must
survive its eviction.

THE DEFECT. Eviction drops the goal record and keeps a bare id in
archived_census.evicted_ids; the archive row is a whole-aspiration snapshot from
the aspiration's archive time and is never refreshed by eviction. So a
superseded_by written after that snapshot was lost, and goal-resolve.py read the
stale archive row ('skipped', no pointer). The index is
archived_census.evicted_superseded_by {target: [ids]}.

Mutation contract: `test_eviction_records_pointer` fails on the evictor without
_bump_superseded_by; `test_resolver_reads_pointer_past_stale_archive_row` fails on a
resolver that reads only the record; `test_merge_unions_pointer_index` fails when
the key is missing from CENSUS_ID_SET_KEYS (last-writer-wins would drop one side).

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_evicted_superseded_by.py -q
"""
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SCRIPTS.parents[1]
for p in (str(SCRIPTS), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _load(mod_name, file_name):
    spec = importlib.util.spec_from_file_location(mod_name, str(SCRIPTS / file_name))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


import _goal_census as census  # noqa: E402
import coordination_merge as cm  # noqa: E402
_evict = _load("aspirations_evict_completed_g15791", "aspirations-evict-completed.py")
_resolve = _load("goal_resolve_g15791", "goal-resolve.py")

NOW = datetime(2026, 6, 1, 12, 0, 0)
CUTOFF = NOW - timedelta(days=45)
OLD = "2026-01-02T00:00:00"


def _superseded(gid, target):
    return {"id": gid, "status": "superseded", "title": "t-" + gid, "recurring": False,
            "created_at": "2026-01-01T00:00:00", "completed_at": OLD,
            "superseded_by": target}


def test_eviction_records_pointer():
    asp = {"id": "asp-374", "goals": [_superseded("g-374-744", "g-384-24"),
                                     _superseded("g-374-731", "g-384-24")]}
    _evict._make_evictor(CUTOFF)([asp])
    assert asp["goals"] == []
    c = asp["archived_census"]
    assert c["evicted_superseded_by"] == {"g-384-24": ["g-374-731", "g-374-744"]}
    assert c["evicted_ids"]  # the id-set census is still written
    assert census.evicted_superseded_by_of([asp], "g-374-744") == "g-384-24"
    assert census.evicted_superseded_by_of([asp], "g-374-999") is None


def test_goal_without_pointer_adds_no_index():
    g = _superseded("g-374-1", None)
    g.pop("superseded_by")
    asp = {"id": "asp-374", "goals": [g]}
    _evict._make_evictor(CUTOFF)([asp])
    assert "evicted_superseded_by" not in asp["archived_census"]


def _write(world, fname, records):
    (Path(world) / fname).write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    w.mkdir()
    _write(w, "aspirations.jsonl", [{
        "id": "asp-374", "goals": [],
        "archived_census": {"evicted_ids": {"skipped": ["g-374-744"]},
                            "evicted_superseded_by": {"g-384-24": ["g-374-744"]}}}])
    # the stale snapshot that masked the pointer: skipped, no superseded_by
    _write(w, "aspirations-archive.jsonl", [{
        "id": "asp-374",
        "goals": [{"id": "g-374-744", "status": "skipped", "title": "old snapshot"}]}])
    return str(w)


def test_resolver_reads_pointer_past_stale_archive_row(world):
    r = _resolve.resolve("g-374-744", world)
    assert r["disposition"] == "archived" and r["status"] == "skipped"
    assert r["superseded_by"] == "g-384-24", (
        "the archive row is older than the pointer; a record-only resolver loses it")


def test_resolver_record_pointer_wins_and_unknown_has_none(world):
    _write(world, "aspirations.jsonl", [{"id": "asp-374", "goals": [
        {"id": "g-374-5", "status": "superseded", "title": "live",
         "superseded_by": "g-9-9"}]}])
    assert _resolve.resolve("g-374-5", world)["superseded_by"] == "g-9-9"
    assert "superseded_by" not in _resolve.resolve("g-999-9999", world) or \
        not _resolve.resolve("g-999-9999", world)["superseded_by"]


def test_merge_unions_pointer_index():
    a = {"evicted_superseded_by": {"g-384-24": ["g-374-1"]}}
    b = {"evicted_superseded_by": {"g-384-24": ["g-374-2"], "g-5-5": ["g-374-3"]}}
    m = cm._merge_archived_census(a, b)
    assert m == cm._merge_archived_census(b, a)
    assert m["evicted_superseded_by"] == {"g-384-24": ["g-374-1", "g-374-2"],
                                          "g-5-5": ["g-374-3"]}


def test_restore_flag_refuses_unevicted_id_and_restores_evicted(tmp_path, monkeypatch, capsys):
    w = tmp_path / "w"
    w.mkdir()
    _write(w, "aspirations.jsonl", [{
        "id": "asp-374", "goals": [],
        "archived_census": {"evicted_ids": {"skipped": ["g-374-744"]}}}])
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(_evict, "WORLD_DIR", str(w))
    argv = ["x", "--restore-superseded-by", "g-384-24", "g-374-744", "g-374-777"]
    monkeypatch.setattr(sys, "argv", argv)
    assert _evict.main() == 1                      #  was never evicted
    assert "evicted_superseded_by" not in json.loads(
        (w / "aspirations.jsonl").read_text()).get("archived_census", {})
    monkeypatch.setattr(sys, "argv", ["x", "--restore-superseded-by", "g-384-24",
                                      "g-374-744"])
    assert _evict.main() == 0                      # dry-run: no write
    assert "evicted_superseded_by" not in json.loads(
        (w / "aspirations.jsonl").read_text())["archived_census"]
    monkeypatch.setattr(sys, "argv", ["x", "--restore-superseded-by", "g-384-24",
                                      "g-374-744", "--apply"])
    assert _evict.main() == 0
    row = json.loads((w / "aspirations.jsonl").read_text())
    assert row["archived_census"]["evicted_superseded_by"] == {"g-384-24": ["g-374-744"]}
