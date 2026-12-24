"""The two daemon appends spelled `path.open("a")` fetch the shared copy of their log first ().

meta/evolution-log.jsonl and world/tree-debt.jsonl are both kept on the shared storage. An append does not read the
file, so on a box whose copy is behind, the row used to go on top of the old one. The sweep that forbids this for the
daemon, core/scripts/tests/test_raw_append_ensure_local_sweep.py, only knew `open(path, "a")` and passed both.

A fake stands in for the storage, as in test_board_segment_refresh.py: a fetch writes what the storage holds.

Run: STORAGE_BACKEND=local python3 -m pytest mind_api/tests/test_shared_log_append_base.py -q
"""
import json
from types import SimpleNamespace

import pytest

from mind_api.src.endpoints import aspirations_write
from mind_api.src.world import tree_write

MINE = {"date": "2026-12-23", "event": "mine", "details": "appended here"}
OLD, PEER = ({**MINE, "event": e} for e in ("old", "from another box"))


def _evolution(ctx):
    ctx.body = json.dumps(MINE).encode("utf-8")
    return aspirations_write.evolution_append(ctx)


def _tree_debt(ctx):
    return tree_write._write_tree_debt_entry(ctx, MINE)


@pytest.fixture
def ctx(tmp_path):
    for name in ("world", "meta", "agent"):
        (tmp_path / name).mkdir()
    paths = SimpleNamespace(world=tmp_path / "world", meta=tmp_path / "meta", agent=tmp_path / "agent",
                            agent_name="alpha", project_root=tmp_path)
    return SimpleNamespace(paths=paths, query={}, headers={"x-mind-agent": "alpha"}, body=b"")


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("root,name,append", [("meta", "evolution-log.jsonl", _evolution),
                                              ("world", "tree-debt.jsonl", _tree_debt)])
def test_the_row_goes_on_top_of_the_shared_copy(ctx, monkeypatch, root, name, append):
    import storage_backend
    log = getattr(ctx.paths, root) / name
    _write(log, [OLD])
    monkeypatch.setattr(storage_backend, "ensure_local_before_append",
                        lambda path, **_: _write(path, [OLD, PEER]) if path == log else None)
    append(ctx)
    assert _rows(log) == [OLD, PEER, MINE]


def test_a_failed_fetch_keeps_the_row_and_says_so(ctx, monkeypatch):
    import storage_backend
    monkeypatch.setattr(storage_backend, "ensure_local_before_append", lambda path, **_: "TimeoutError: no answer")
    body = json.loads(_evolution(ctx).body)
    assert _rows(ctx.paths.meta / "evolution-log.jsonl") == [MINE]
    assert body == {"ok": True, "event": MINE, "stale_base": "TimeoutError: no answer"}


def test_a_plain_answer_has_no_stale_base(ctx):
    assert json.loads(_evolution(ctx).body) == {"ok": True, "event": MINE}
