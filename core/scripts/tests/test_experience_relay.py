"""experience_relay: a new experience record written on a box without the agent's
runner claim reaches the claim holder through world/ (g-399-08)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import experience_relay  # noqa: E402

RID = "exp-g-1-2-x"


@pytest.fixture(autouse=True)
def pushed(monkeypatch):
    """A fresh process memory, and a carrier push that only records the path."""
    import body_capture_carrier
    monkeypatch.setattr(experience_relay, "_done", set())
    monkeypatch.setattr(experience_relay, "_reported", set())
    paths = []
    monkeypatch.setattr(body_capture_carrier, "push", lambda p: paths.append(Path(p)) or True)
    return paths


def _boxes(tmp_path):
    root = tmp_path / "proj"
    agent_dir = root / "agents" / "ag"
    agent_dir.mkdir(parents=True)
    world = tmp_path / "world"
    world.mkdir()
    return root, agent_dir, world


def _record(rec_id=RID, created="2026-01-01T00:00:00"):
    return {"id": rec_id, "type": "research", "category": "c", "summary": "a summary line",
            "content_path": f"agents/ag/experience/{rec_id}.md", "created": created}


def _rows(agent_dir):
    p = agent_dir / "experience.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _intake(root, agent_dir, world, backend=None):
    return experience_relay.intake("ag", agent_dir, world, backend=backend, project_root=root)


def test_pushed_record_is_registered_once(tmp_path, pushed):
    root, agent_dir, world = _boxes(tmp_path)
    path, delivered = experience_relay.push("ag", _record(), "the trace\nline two\n", world)
    assert delivered and pushed == [path]
    assert path.parent == world / "experience-relay" / "ag" and path.name.startswith(RID + ".")

    assert _intake(root, agent_dir, world) == {"added": [RID], "errors": []}
    [row] = _rows(agent_dir)
    assert row["content_path"] == f"agents/ag/experience/{RID}.md"
    assert row["reconciled_by"] == "experience-relay"
    assert (agent_dir / "experience" / f"{RID}.md").read_text(encoding="utf-8") == "the trace\nline two\n"

    experience_relay._done.clear()  # a restarted daemon reads the item again
    assert _intake(root, agent_dir, world) == {"added": [], "errors": []}
    assert len(_rows(agent_dir)) == 1


@pytest.mark.parametrize("index", ["experience.jsonl", "experience-archive.jsonl"])
def test_an_id_already_indexed_is_left_alone(tmp_path, index):
    root, agent_dir, world = _boxes(tmp_path)
    (agent_dir / index).write_text(json.dumps({"id": RID}) + "\n", encoding="utf-8")
    experience_relay.push("ag", _record(), "md\n", world)
    assert _intake(root, agent_dir, world)["added"] == []
    assert not (agent_dir / "experience" / f"{RID}.md").exists()


def test_two_copies_of_one_id_make_one_row(tmp_path):
    root, agent_dir, world = _boxes(tmp_path)
    experience_relay.push("ag", _record(), "md\n", world)
    experience_relay.push("ag", _record(created="2026-01-02T00:00:00"), "md\n", world)
    assert len(list((world / "experience-relay" / "ag").glob("*.json"))) == 2
    assert _intake(root, agent_dir, world) == {"added": [RID], "errors": []}
    assert len(_rows(agent_dir)) == 1


def test_other_text_under_the_md_name_is_reported_once_and_kept(tmp_path):
    root, agent_dir, world = _boxes(tmp_path)
    md = agent_dir / "experience" / f"{RID}.md"
    md.parent.mkdir()
    md.write_text("the holder's own text\n", encoding="utf-8")
    experience_relay.push("ag", _record(), "another box's text\n", world)
    first = _intake(root, agent_dir, world)
    assert first["added"] == [] and len(first["errors"]) == 1 and "other text" in first["errors"][0]
    assert _intake(root, agent_dir, world) == {"added": [], "errors": []}
    assert md.read_text(encoding="utf-8") == "the holder's own text\n"
    assert _rows(agent_dir) == []


def test_an_item_that_exists_only_in_the_store_is_registered(tmp_path):
    """The writer is another box: its item is in the store, not in this mirror."""
    root, agent_dir, world = _boxes(tmp_path)
    path, _ = experience_relay.push("ag", _record(), "md\n", world)
    data = path.read_bytes()
    path.unlink()

    class Store:
        def list_dir(self, p):
            return [path.name] if Path(p) == path.parent else []

        def read_authoritative_bytes(self, p):
            if Path(p) == path:
                return data
            raise FileNotFoundError(p)

    assert _intake(root, agent_dir, world, backend=Store()) == {"added": [RID], "errors": []}


def test_push_refuses_an_id_that_is_not_an_experience_id(tmp_path):
    _, _, world = _boxes(tmp_path)
    with pytest.raises(ValueError):
        experience_relay.push("ag", {"id": "../x"}, "md", world)
    assert not list(world.rglob("*.json"))


def test_an_index_row_holding_a_unicode_line_separator_keeps_its_id(tmp_path, capsys):
    # guard-7881: a JSON string may carry U+2028 raw, so only LF ends a row.
    index = tmp_path / "experience.jsonl"
    row = json.dumps({"id": RID, "summary": "a\u2028b\u2029c\x85d"}, ensure_ascii=False)
    index.write_text(row + "\n{torn\n", encoding="utf-8")
    assert experience_relay._index_ids(index, None) == {RID}
    assert "1 unreadable line" in capsys.readouterr().err


def test_only_an_agent_held_on_a_live_claim_is_registered(monkeypatch, tmp_path):
    import owncloud_sync
    root, agent_dir, world = _boxes(tmp_path)
    (agent_dir / "self.md").write_text("x", encoding="utf-8")
    calls = []
    monkeypatch.setattr(experience_relay, "intake", lambda name, d, w, backend=None:
                        calls.append(name) or {"added": ["exp-a"], "errors": []})
    monkeypatch.setattr(owncloud_sync, "_roots", lambda be, only:
                        [(root / "agents", "agents")] if only == "agents" else [(world, "world")])
    monkeypatch.setattr(owncloud_sync, "_owned_agents_with_provenance",
                        lambda be: ({"ag", "no-dir-here"}, "live-claims"))
    assert owncloud_sync.intake_experience_relay_held(object())["added"] == ["exp-a"]
    assert calls == ["ag"]

    monkeypatch.setattr(owncloud_sync, "_owned_agents_with_provenance",
                        lambda be: ({"ag"}, "stale-cache"))
    assert "skipped" in owncloud_sync.intake_experience_relay_held(object())
    assert calls == ["ag"]
