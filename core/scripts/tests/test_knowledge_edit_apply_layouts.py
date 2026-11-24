"""Tests for the member-edit writers on a world with TWO tree layouts ().

The export publishes the notes of every tree layout that carries an index (g-374-901): the
framework layout ``knowledge/tree`` and the sidecar layout ``tree``. Until g-374-951 every
WRITER (edit, forget, undo, and the 30-day erase) worked on the first of them only, so a note
that lived in the second was published, and its handle was refused ``not_addressable``: the
member saw a note they could not correct or forget.

What is pinned here is the contract after the fix. A note is written in the layout it lives in:
its page, its index entry, and the retained record of a forget, which NAMES that layout so an
undo and the erase, up to 30 days later, find the page in the directory it was in whichever
layout is first by then. The first layout is never touched by a write about a second-layout
note, a record that names no layout (one written before layouts were named) is settled against
the first layout as it always was, and a record that names a layout the world no longer has is
left alone rather than redirected to another tree.
"""

from __future__ import annotations

import base64
import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPTS = Path(__file__).resolve().parents[1]
_ROOT = _SCRIPTS.parents[1]
for _p in (str(_SCRIPTS), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import knowledge_erase  # noqa: E402
import knowledge_retention  # noqa: E402
from knowledge_projection import item_handle, view_digest  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


apply_mod = _load("knowledge_edit_apply_layout_tests", "knowledge-edit-apply.py")
export_mod = _load("knowledge_export_layout_tests", "knowledge-export.py")

SECRET = "handle-secret-for-tests"
ENV_ID = "env-under-test"
NOW = knowledge_retention.now_utc()
LATER = NOW + datetime.timedelta(days=31)
# The date is read when a test RUNS, like the code under test stamps it. A module constant is fixed at
# import, so a run that imports before 00:00 UTC and executes after it disagrees with itself ().
def _today():
    return knowledge_retention.now_utc().date().isoformat()

WIDGETS = "---\ntopic: Acme widgets\nlast_updated: 2026-01-01\n---\n\n# Acme widgets\n\nWidgets are blue.\n"
GEARS = "---\ntopic: Acme gears\n---\n\nGears are round.\n"
LONER = "---\ntopic: Loner\n---\n\nThe loner is a secret nobody else knows.\n"
SECRET_PHRASE = "Widgets are blue."
SEED_ROOTS = ("execution", "intelligence", "performance")

FIRST = ("knowledge", "tree")   # the framework layout, first when it has an index
SECOND = ("tree",)              # the sidecar layout


def _entry(file_rel: str, summary: str, **extra) -> dict:
    return {"file": file_rel, "summary": summary, "last_updated": "2026-01-01", **extra}


def _plant_seeded(world: Path) -> Path:
    """The framework layout as the provisioner seeds it: three root headings, no notes."""
    tree = world.joinpath(*FIRST)
    tree.mkdir(parents=True, exist_ok=True)
    nodes = {}
    for root in SEED_ROOTS:
        (tree / f"{root}.md").write_text(f"# {root.title()}\n\nSeeded root.\n", encoding="utf-8")
        nodes[root] = _entry(f"{root}.md", f"Empty - {root} will grow.", parent="root", children=[])
    (tree / "_tree.yaml").write_text(
        yaml.safe_dump({"last_updated": "2026-01-01", "nodes": nodes}, sort_keys=False), encoding="utf-8")
    return tree


def _plant_acme(tree: Path) -> Path:
    """A populated layout: a parent that lists two ordered children, and a leaf with no parent."""
    (tree / "acme").mkdir(parents=True, exist_ok=True)
    for rel, text in {"acme.md": "---\ntopic: Acme\n---\n\nAcme overview.\n",
                      "acme/acme-widgets.md": WIDGETS, "acme/acme-gears.md": GEARS,
                      "loner.md": LONER}.items():
        (tree / rel).write_text(text, encoding="utf-8", newline="\n")   # LF everywhere: pages are compared as bytes
    index = {"last_updated": "2026-01-01", "nodes": {
        "acme": _entry("acme.md", "Acme.", node_type="interior", child_count=2,
                       children=["acme-widgets", "acme-gears"]),
        "acme-widgets": _entry("acme/acme-widgets.md", "Widgets.", parent="acme", node_type="leaf",
                               confidence=0.8),
        "acme-gears": _entry("acme/acme-gears.md", "Gears.", parent="acme", node_type="leaf"),
        "loner": _entry("loner.md", "Alone.", node_type="leaf"),
    }}
    (tree / "_tree.yaml").write_text(yaml.safe_dump(index, sort_keys=False), encoding="utf-8")
    return tree


def _plant_env(world: Path, monkeypatch) -> None:
    (world / "pipeline.jsonl").write_text("", encoding="utf-8")
    (world / "guardrails.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setenv("WORLD_PATH", str(world))
    monkeypatch.setenv(export_mod._GOAL_HANDLE_SECRET_VAR, SECRET)
    monkeypatch.setenv("ENVIRONMENT_ID", ENV_ID)
    monkeypatch.setenv("MIND_SID", "sid-under-test")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Both layouts hold an index: the framework layout is seeded and empty of notes, the notes
    are in the second (the shape of the internal demo env and of 11 sidecar vessels)."""
    w = tmp_path / "world"
    w.mkdir()
    _plant_seeded(w)
    _plant_acme(w.joinpath(*SECOND))
    _plant_env(w, monkeypatch)
    return w


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "spool" / ENV_ID
    path.mkdir(parents=True)
    return path


@pytest.fixture
def retention(env):
    return env / "retention"


def _handle(key: str) -> str:
    return item_handle("node", key, SECRET, ENV_ID)


def _tree(world: Path, layout: tuple[str, ...]) -> Path:
    return world.joinpath(*layout)


def _index(world: Path, layout: tuple[str, ...]) -> dict:
    return yaml.safe_load((_tree(world, layout) / "_tree.yaml").read_text(encoding="utf-8"))


def _page(world: Path, layout: tuple[str, ...], rel: str) -> Path:
    return _tree(world, layout) / rel


def _files(*roots: Path) -> dict:
    return {p: p.read_bytes() for r in roots if r.exists() for p in r.rglob("*") if p.is_file()}


def _base(world: Path, key: str) -> str:
    """The ``base`` a member's edit carries: the digest of the body their row showed."""
    bundle = export_mod.build_bundle(world, _ROOT, env=None)
    row = next(r for r in bundle.tree if r.get("handle") == _handle(key))
    return view_digest(row["body"])


def _forget(retention: Path, key: str, *, report: dict | None = None) -> int:
    return apply_mod.main(["--handle", _handle(key), "--op", "forget",
                           f"--retention-dir={retention}", "--apply"], report)


def _undo(retention: Path, key: str, *, report: dict | None = None) -> int:
    return apply_mod.main(["--handle", _handle(key), "--op", "undo",
                           f"--retention-dir={retention}", "--apply"], report)


def _retained(retention: Path, key: str) -> dict | None:
    return knowledge_retention.read_record(knowledge_retention.record_path(retention, "node", key))


def _sweep(env: Path, retention: Path, *, apply: bool = True) -> dict:
    return knowledge_erase.sweep(env, retention, apply_mod, apply=apply, now=LATER)


def _holders(root: Path, needle: bytes) -> list[Path]:
    return [p for p, data in _files(root).items() if needle in data]


# --- resolve ---------------------------------------------------------------------


def test_a_note_resolves_with_the_name_of_the_layout_it_lives_in(world):
    own = export_mod.resolve_item(world, _handle("acme-widgets"))
    seeded = export_mod.resolve_item(world, _handle("intelligence"))

    assert own is not None and own[:2] == ("node", "acme-widgets")
    assert own[2]["layout"] == "tree"
    assert seeded is not None and seeded[2]["layout"] == "knowledge/tree"
    assert export_mod.tree_dir_for_layout(world, own[2]["layout"]) == world / "tree"


# --- edit ------------------------------------------------------------------------


def test_an_edit_lands_in_the_layout_the_note_lives_in_and_touches_nothing_in_the_first(world, capsys):
    first_before = _files(_tree(world, FIRST))

    rc = apply_mod.main(["--handle", _handle("acme-widgets"), "--op", "edit",
                         "--text=Widgets are green.", f"--base={_base(world, 'acme-widgets')}", "--apply"])

    assert rc == 0, capsys.readouterr().err
    page = _page(world, SECOND, "acme/acme-widgets.md").read_text(encoding="utf-8")
    assert page.endswith("\n\nWidgets are green.\n")
    assert f"last_updated: {_today()}" in page and "type: direct_correction" in page
    assert _index(world, SECOND)["nodes"]["acme-widgets"]["last_updated"] == _today()
    assert _files(_tree(world, FIRST)) == first_before, "no file of the first layout was written"
    bundle = export_mod.build_bundle(world, _ROOT, env=None)
    assert {r["key"]: r["body"].strip() for r in bundle.tree}["acme-widgets"].endswith("Widgets are green.")


def test_a_note_a_list_index_names_can_be_edited_but_not_forgotten(tmp_path, monkeypatch, capsys, retention):
    """A resident hand-writes its index as a LIST of topic/file/summary entries. The edit needs no
    index entry to restore, so it lands; a forget does, and this writer edits only a shape it can
    restore (``index_unsupported``), in the second layout as in the first."""
    w = tmp_path / "world"
    w.mkdir()
    _plant_seeded(w)
    second = _tree(w, SECOND)
    (second / "intelligence").mkdir(parents=True)
    (second / "intelligence" / "resident-note.md").write_text("A resident's note.\n", encoding="utf-8")
    (second / "_tree.yaml").write_text(
        "nodes:\n  - topic: resident-note\n    file: intelligence/resident-note.md\n    summary: About it.\n",
        encoding="utf-8")
    _plant_env(w, monkeypatch)
    first_before = _files(_tree(w, FIRST))
    index_before = _index(w, SECOND)

    rc = apply_mod.main(["--handle", _handle("resident-note"), "--op", "edit",
                         "--text=Corrected.", f"--base={_base(w, 'resident-note')}", "--apply"])
    assert rc == 0, capsys.readouterr().err
    assert (second / "intelligence" / "resident-note.md").read_text(encoding="utf-8").endswith("\n\nCorrected.\n")
    assert _index(w, SECOND) == index_before, "a list index holds no entry to stamp, so its content is unchanged"

    capsys.readouterr()
    assert _forget(retention, "resident-note") == 3
    assert "refused (index_unsupported)" in capsys.readouterr().err
    assert not retention.exists() or not list(retention.iterdir())
    assert _files(_tree(w, FIRST)) == first_before


# --- forget and undo ---------------------------------------------------------------


def test_a_forget_acts_on_the_layout_the_note_lives_in_and_the_record_names_it(world, retention):
    first_before = _files(_tree(world, FIRST))
    original = _page(world, SECOND, "acme/acme-widgets.md").read_bytes()
    report: dict = {}

    rc = _forget(retention, "acme-widgets", report=report)

    assert rc == 0 and report["blanked"] is True
    record = _retained(retention, "acme-widgets")
    assert record["restore"]["layout"] == "tree"
    assert knowledge_retention.retained_content(record) == original
    blank = _page(world, SECOND, "acme/acme-widgets.md").read_text(encoding="utf-8")
    assert blank == f"---\ntopic: forgotten\n---\n\nForgotten by the member on {_today()}.\n"
    nodes = _index(world, SECOND)["nodes"]
    assert "acme-widgets" not in nodes and nodes["acme"]["children"] == ["acme-gears"]
    assert "acme-widgets" not in {n["key"] for n in export_mod.read_tree_nodes(world)}
    assert _files(_tree(world, FIRST)) == first_before, "no file of the first layout was written"
    assert not _holders(world, SECRET_PHRASE.encode()), "the text is held in the retained record alone"


def test_an_undo_restores_the_page_and_the_entry_into_the_layout_the_note_was_in(world, retention):
    original = _page(world, SECOND, "acme/acme-widgets.md").read_bytes()
    index_before = _index(world, SECOND)
    assert _forget(retention, "acme-widgets") == 0
    first_before = _files(_tree(world, FIRST))

    assert _undo(retention, "acme-widgets") == 0

    assert _page(world, SECOND, "acme/acme-widgets.md").read_bytes() == original
    nodes = _index(world, SECOND)["nodes"]
    assert nodes["acme"]["children"] == ["acme-widgets", "acme-gears"], "back in the slot it left"
    assert nodes["acme-widgets"]["parent"] == "acme"
    assert {k: v for k, v in nodes["acme-widgets"].items() if k != "last_updated"} == {
        k: v for k, v in index_before["nodes"]["acme-widgets"].items() if k != "last_updated"}
    assert _files(_tree(world, FIRST)) == first_before, "the undo wrote nothing in the first layout"
    assert export_mod.resolve_item(world, _handle("acme-widgets")) is not None


def test_an_undo_follows_the_layout_the_record_names_when_another_layout_has_become_first(
        tmp_path, monkeypatch, retention):
    """A vessel that held only ``tree/`` when a note was forgotten gets the framework layout
    seeded by a later refresh. The first layout with an index is now ANOTHER directory, and an
    undo inside the window must still put the page back where it was."""
    w = tmp_path / "world"
    w.mkdir()
    _plant_acme(_tree(w, SECOND))
    _plant_env(w, monkeypatch)
    original = _page(w, SECOND, "acme/acme-widgets.md").read_bytes()
    assert _forget(retention, "acme-widgets") == 0
    assert _retained(retention, "acme-widgets")["restore"]["layout"] == "tree"

    _plant_seeded(w)  # the seed refresh: knowledge/tree now has an index and is first
    assert export_mod._resolve_tree_dir(w) == _tree(w, FIRST)
    first_before = _files(_tree(w, FIRST))

    assert _undo(retention, "acme-widgets") == 0

    assert _page(w, SECOND, "acme/acme-widgets.md").read_bytes() == original
    assert "acme-widgets" in _index(w, SECOND)["nodes"]
    assert _files(_tree(w, FIRST)) == first_before, "nothing was restored into the layout that is first now"
    assert not (_tree(w, FIRST) / "acme").exists()


def test_a_record_with_no_layout_is_settled_against_the_first_layout_as_it_always_was(
        tmp_path, monkeypatch, retention):
    """A record written before layouts were named carries none, and its undo goes where every
    writer used to work: the first layout with an index."""
    w = tmp_path / "world"
    w.mkdir()
    _plant_acme(_tree(w, FIRST))
    _plant_env(w, monkeypatch)
    original = _page(w, FIRST, "acme/acme-widgets.md").read_bytes()
    assert _forget(retention, "acme-widgets") == 0
    record = _retained(retention, "acme-widgets")
    assert record["restore"]["layout"] == "knowledge/tree"
    del record["restore"]["layout"]
    knowledge_retention.write_record(retention, record)
    assert "layout" not in _retained(retention, "acme-widgets")["restore"], "positive control"

    assert _undo(retention, "acme-widgets") == 0

    assert _page(w, FIRST, "acme/acme-widgets.md").read_bytes() == original
    assert "acme-widgets" in _index(w, FIRST)["nodes"]


def test_a_record_that_names_a_layout_the_world_no_longer_has_is_left_alone_not_redirected(
        world, env, retention, capsys):
    """The page was in ``tree/``; its index is gone. Falling back to the first layout would settle
    the note against a tree it was never in, so the undo is refused and the erase keeps the record."""
    assert _forget(retention, "acme-widgets") == 0
    (_tree(world, SECOND) / "_tree.yaml").unlink()
    first_before = _files(_tree(world, FIRST))
    capsys.readouterr()

    assert _undo(retention, "acme-widgets") == 3
    assert "refused (index_unsupported)" in capsys.readouterr().err
    assert _files(_tree(world, FIRST)) == first_before and not (_tree(world, FIRST) / "acme").exists()

    out = _sweep(env, retention)
    assert (out["erased"], out["failed"]) == (0, 1)
    assert out["entries"][0]["detail"] == "tree_unavailable"
    assert _retained(retention, "acme-widgets") is not None, "nothing is deleted while the world cannot be read"
    assert _files(_tree(world, FIRST)) == first_before


# --- the erase sweep -------------------------------------------------------------------


def test_the_erase_settles_a_second_layout_note_in_its_own_layout(world, env, retention):
    assert _forget(retention, "acme-widgets") == 0
    first_before = _files(_tree(world, FIRST))
    page = base64.b64encode(WIDGETS.encode("utf-8"))
    assert _holders(env, page), "positive control: the retained record holds the whole page"

    out = _sweep(env, retention)

    assert (out["erased"], out["failed"], out["pending"]) == (1, 0, 0)
    assert _retained(retention, "acme-widgets") is None
    assert not _holders(world, SECRET_PHRASE.encode()) and not _holders(env, page)
    assert _page(world, SECOND, "acme/acme-widgets.md").read_bytes().startswith(
        apply_mod._TOMBSTONE_HEAD.encode("utf-8"))
    assert _files(_tree(world, FIRST)) == first_before


def test_the_erase_blanks_a_second_layout_page_whose_forget_never_blanked_it(
        world, env, retention, monkeypatch):
    """The forget stopped after dropping the index entry and before blanking, so the page still
    holds the text and so does the retained record. The sweep owes the blank, in the layout the
    page is in: found in the first layout it would read as 'no page' and the record would go,
    leaving the member's text in ``tree/`` for good."""
    real = apply_mod._replace_file
    monkeypatch.setattr(apply_mod, "_replace_file", lambda path, data: False)
    assert _forget(retention, "acme-widgets") == 0
    monkeypatch.setattr(apply_mod, "_replace_file", real)
    page = _page(world, SECOND, "acme/acme-widgets.md")
    assert page.read_bytes() == WIDGETS.encode("utf-8"), "positive control: the page still holds the text"
    first_before = _files(_tree(world, FIRST))

    out = _sweep(env, retention)

    assert (out["erased"], out["failed"], out["world_changed"]) == (1, 0, 1)
    assert page.read_bytes().startswith(apply_mod._TOMBSTONE_HEAD.encode("utf-8"))
    assert not _holders(world, SECRET_PHRASE.encode())
    assert _files(_tree(world, FIRST)) == first_before


def test_the_sweep_refuses_a_world_whose_export_cannot_name_a_layout(world, env, retention, monkeypatch):
    """The names the sweep needs are checked before it touches anything, so a drifted export ends
    the pass with the retained record in place."""
    assert _forget(retention, "acme-widgets") == 0
    original_loader = apply_mod._load_export_mod

    def drifted():
        mod = original_loader()
        del mod.tree_dir_for_layout
        return mod

    monkeypatch.setattr(apply_mod, "_load_export_mod", drifted)

    with pytest.raises(knowledge_erase.EraseError, match="tree_dir_for_layout"):
        _sweep(env, retention)
    assert _retained(retention, "acme-widgets") is not None


def test_the_sweep_refuses_a_world_whose_applier_cannot_name_a_layout(world, env, retention, monkeypatch):
    """The same check for the applier. Without it the sweep would find ``_layout_tree_dir`` missing
    only at the first record that names a layout, with the earlier records already settled."""
    assert _forget(retention, "acme-widgets") == 0
    monkeypatch.delattr(apply_mod, "_layout_tree_dir")

    with pytest.raises(knowledge_erase.EraseError, match="applier lacks .*_layout_tree_dir"):
        _sweep(env, retention)
    assert _retained(retention, "acme-widgets") is not None


# --- a world with one layout behaves as it did -------------------------------------


@pytest.mark.parametrize("layout", [FIRST, SECOND])
def test_a_single_layout_world_runs_the_whole_lifecycle_in_its_one_layout(
        tmp_path, monkeypatch, env, retention, layout):
    w = tmp_path / "world"
    w.mkdir()
    _plant_acme(_tree(w, layout))
    _plant_env(w, monkeypatch)
    original = _page(w, layout, "acme/acme-widgets.md").read_bytes()

    assert apply_mod.main(["--handle", _handle("acme-widgets"), "--op", "edit", "--text=Widgets are green.",
                           f"--base={_base(w, 'acme-widgets')}", "--apply"]) == 0
    assert _page(w, layout, "acme/acme-widgets.md").read_text(encoding="utf-8").endswith("Widgets are green.\n")
    edited = _page(w, layout, "acme/acme-widgets.md").read_bytes()

    assert _forget(retention, "acme-widgets") == 0
    assert _retained(retention, "acme-widgets")["restore"]["layout"] == "/".join(layout)
    assert _undo(retention, "acme-widgets") == 0
    assert _page(w, layout, "acme/acme-widgets.md").read_bytes() == edited and edited != original

    assert _forget(retention, "acme-widgets") == 0
    out = _sweep(env, retention)
    assert (out["erased"], out["failed"], out["pending"]) == (1, 0, 0)
    assert not _holders(w, b"Widgets are green.")
    assert sorted(p.name for p in w.iterdir() if p.is_dir()) == [layout[0]]
