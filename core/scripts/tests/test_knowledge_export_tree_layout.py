"""Regression tests for the two tree layouts knowledge-export must read ().

The defect: ``read_tree_nodes`` resolved the index at ``<world>/knowledge/tree`` ONLY and
returned ``[]`` silently when it was absent. The mind-sidecar provisioner has written
``<world>/tree`` since 5996fa7 (2026-07-17) and never the conformant path, so 17 of 18
live envs read as empty — and because ``knowledge_projection`` DERIVES its category
allowlist from the exposed tree and fails closed, that empty tree also suppressed every
hypothesis and guardrail sitting at the correct path. One missing input, four zero stores.

``test_empty_conformant_dir_does_not_shadow_populated_sidecar_tree`` is the one that pins
the trap: "just mkdir the conformant path in the provisioner" would have created an empty
directory that shadowed a populated ``<world>/tree`` and re-zeroed every env it touched.
Selection is by presence of the INDEX, never of the directory.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SCRIPTS))
_spec = importlib.util.spec_from_file_location("knowledge_export", _SCRIPTS / "knowledge-export.py")
ke = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(ke)

TREE_YAML = """nodes:
  widget-service-latency:
    file: intelligence/widget-service/latency.md
    summary: One measured note about widget-service latency.
    parent: ''
    children: []
    last_updated: '2026-08-26'
"""
HYPOTHESIS = {
    "id": "2026-08-26_demo",
    "title": "Demo hypothesis",
    "category": "intelligence",
    "stage": "active",
    "position": "YES",
    "confidence": 0.6,
    "formed_date": "2026-08-26",
}


def _plant_tree(world: Path, *parts: str) -> Path:
    tree_dir = world.joinpath(*parts)
    tree_dir.mkdir(parents=True, exist_ok=True)
    (tree_dir / "_tree.yaml").write_text(TREE_YAML, encoding="utf-8")
    node = tree_dir / "intelligence" / "widget-service"
    node.mkdir(parents=True, exist_ok=True)
    (node / "latency.md").write_text("---\ntitle: latency\n---\n\nA note.\n", encoding="utf-8")
    return tree_dir


def _plant_stores(world: Path) -> None:
    (world / "pipeline.jsonl").write_text(json.dumps(HYPOTHESIS) + "\n", encoding="utf-8")


@pytest.mark.parametrize("layout", [("knowledge", "tree"), ("tree",)])
def test_both_layouts_export_the_whole_bundle(tmp_path: Path, layout: tuple[str, ...]) -> None:
    """The framework layout AND the sidecar layout both reach a non-zero bundle.

    The hypothesis assertion is the load-bearing half: it is at the CORRECT path in both
    arms, so a zero there is the derived-allowlist cascade, not a missing store.
    """
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, *layout)
    _plant_stores(world)

    bundle = ke.build_bundle(world, _SCRIPTS.parent.parent, env={})
    counts = bundle.counts()
    assert counts["tree"] == 1, counts
    assert counts["hypotheses"] == 1, counts


def test_empty_conformant_dir_does_not_shadow_populated_sidecar_tree(tmp_path: Path) -> None:
    """An empty ``knowledge/tree/`` must not win over a populated ``tree/``."""
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "tree")
    (world / "knowledge" / "tree").mkdir(parents=True)  # the decoy
    _plant_stores(world)

    assert ke._resolve_tree_dir(world) == world / "tree"
    assert ke.build_bundle(world, _SCRIPTS.parent.parent, env={}).counts()["tree"] == 1


def test_no_index_anywhere_resolves_to_none(tmp_path: Path) -> None:
    world = tmp_path / "world"
    world.mkdir()
    assert ke._resolve_tree_dir(world) is None
    assert ke.read_tree_nodes(world) == []


def test_store_evidence_separates_a_new_world_from_a_broken_export(tmp_path: Path) -> None:
    """The positive control behind the all-zero refusal (guard-2298).

    A world with no stores reports NO evidence, so an all-zero bundle there is honest and
    must still publish. A world holding readable bytes reports them, so an all-zero bundle
    there is a broken export and the caller refuses.
    """
    empty = tmp_path / "empty"
    empty.mkdir()
    assert ke.world_store_evidence(empty) == {}

    holding = tmp_path / "holding"
    holding.mkdir()
    _plant_stores(holding)
    evidence = ke.world_store_evidence(holding)
    assert evidence.get("pipeline.jsonl", 0) > 0, evidence


def test_sidecar_layout_is_announced_on_stderr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A silent compatibility fallback is indistinguishable from the bug it papers over."""
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "tree")
    ke._resolve_tree_dir(world)
    assert "non-conformant" in capsys.readouterr().err


def test_conformant_layout_is_silent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "knowledge", "tree")
    ke._resolve_tree_dir(world)
    assert capsys.readouterr().err == ""


def _run_main(monkeypatch: pytest.MonkeyPatch, world: Path, out: Path) -> int:
    monkeypatch.setenv("WORLD_PATH", str(world))
    monkeypatch.delenv("MIND_WORLD", raising=False)
    monkeypatch.delenv("META_PATH", raising=False)
    return ke.main(["-o", str(out)])


def test_main_refuses_an_all_zero_bundle_over_a_world_holding_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rc=2 AND the previous bundle survives — the property the caller depends on.

    ``knowledge-export.sh`` writes to a tmp file and only ``mv``s it into place when the
    exporter exits 0, so a non-zero rc is what leaves the last good bundle standing. If
    this refusal is ever removed, rc becomes 0, the mv fires, and a hollow bundle replaces
    a good one — which is exactly the failure 17 envs suffered. Asserting the SURVIVING
    CONTENT (not just the rc) is what makes that removal go red (guard-2257).
    """
    world = tmp_path / "world"
    world.mkdir()
    _plant_stores(world)  # readable stores, and deliberately NO tree index

    out = tmp_path / "bundle.json"
    out.write_text('{"previous": "good"}', encoding="utf-8")

    rc = _run_main(monkeypatch, world, out)

    assert rc == 2, rc
    assert json.loads(out.read_text(encoding="utf-8")) == {"previous": "good"}


def test_main_still_publishes_an_honestly_empty_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A brand-new world has no stores, so its all-zero bundle is honest and must ship.

    The refusal keys on EVIDENCE, not on the zeros — without this arm a stricter guard
    ("refuse every all-zero bundle") would pass the test above while breaking every
    freshly-provisioned env.
    """
    world = tmp_path / "world"
    world.mkdir()

    out = tmp_path / "bundle.json"
    rc = _run_main(monkeypatch, world, out)

    assert rc == 0, rc
    assert out.is_file()
    assert json.loads(out.read_text(encoding="utf-8")).get("counts") is not None


def _plant_malformed_tree(world: Path) -> None:
    """A tree index that EXISTS but cannot be parsed — the only input that sets
    ``degraded``. Distinct from ``_plant_stores``' deliberately ABSENT index, which is
    not a degrade at all: absent is an honestly-empty tree, unreadable is a broken one.
    That distinction is what keeps the two refusal tests above untouched by g-368-57."""
    tree = world / "knowledge" / "tree"
    tree.mkdir(parents=True, exist_ok=True)
    (tree / "_tree.yaml").write_text("{[ this: is: not: valid: yaml", encoding="utf-8")


def test_known_cause_hollow_bundle_publishes_when_there_is_nothing_to_preserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cell that made ``degraded`` reachable at all ().

    This is the CONVERSION of the precondition that pinned the emit as dead: it used to
    be true that no input could reach the marker, because the refusal returned ~30 lines
    above it on every input that set ``degraded``. That is now false by construction for
    exactly one cell — hollow, cause KNOWN, and no prior bundle to preserve — and this
    test is what makes the inversion visible in the diff rather than deleted from it.

    Refusing HERE publishes nothing at all: with no previous bundle, rc=2 means the
    consumer cannot tell an export was even attempted. A bundle that names its cause is
    strictly better than absence, so this cell falls through and emits.
    """
    world = tmp_path / "world"
    world.mkdir()
    _plant_malformed_tree(world)
    _plant_stores(world)

    out = tmp_path / "bundle.json"
    assert not out.exists(), "precondition: nothing to preserve"

    rc = _run_main(monkeypatch, world, out)

    assert rc == 0, rc
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert "degraded" in payload, f"the marker must fire here; got keys {list(payload)}"
    assert payload["degraded"][0].get("degraded") is True
    assert payload["degraded"][0].get("error"), "a hollow bundle must NAME its cause"


def test_known_cause_hollow_bundle_still_refuses_when_a_prior_bundle_would_be_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same degraded input as above, one difference: a previous bundle exists.

    The pair is the whole design. Preserving real content outranks publishing a marker,
    because the surviving bundle's stale ``generated_at`` is already a staleness signal —
    so emitting here would trade one detector for another instead of adding one.
    """
    world = tmp_path / "world"
    world.mkdir()
    _plant_malformed_tree(world)
    _plant_stores(world)

    out = tmp_path / "bundle.json"
    out.write_text('{"previous": "good"}', encoding="utf-8")

    rc = _run_main(monkeypatch, world, out)

    assert rc == 2, rc
    assert json.loads(out.read_text(encoding="utf-8")) == {"previous": "good"}


# --- both layouts at once ()------------------------------------------------
#
#  made the exporter find the index in EITHER layout, and selected the first one that
# has an index. That left the case where BOTH have one: the provisioner seeds the framework
# layout with the three root headings and no notes, the resident keeps writing into the other
# layout, and the seed shadowed every note (164 in 11 sidecar vessels, 12 in the internal demo
# env, ). The export now reads every layout that has an index.

SEED_ROOTS = ("execution", "intelligence", "performance")
SECRET = "layout-test-secret"
ENV_ID = "layout-test-env"


def _plant_seeded_framework_layout(world: Path) -> Path:
    """The framework layout as the provisioner seeds it: three root headings, no notes."""
    tree_dir = world / "knowledge" / "tree"
    tree_dir.mkdir(parents=True, exist_ok=True)
    lines = ["nodes:"]
    for root in SEED_ROOTS:
        lines += [
            f"  {root}:",
            f"    file: {root}.md",
            f"    summary: Empty - {root} will grow as the resident learns.",
            "    parent: root",
            "    children: []",
        ]
        (tree_dir / f"{root}.md").write_text(f"# {root.title()}\n\nSeeded root.\n", encoding="utf-8")
    (tree_dir / "_tree.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tree_dir


def _plant_resident_list_layout(world: Path, topics: list[str]) -> Path:
    """The other layout as a resident writes it by hand: a LIST of ``topic:`` / ``file:`` /
    ``summary:`` entries, no ``key:``, each with its article beside the index."""
    tree_dir = world / "tree"
    (tree_dir / "intelligence").mkdir(parents=True, exist_ok=True)
    lines = ["nodes:"]
    for topic in topics:
        lines += [
            f"  - topic: {topic}",
            f"    file: intelligence/{topic}.md",
            f"    summary: About {topic}.",
        ]
        (tree_dir / "intelligence" / f"{topic}.md").write_text(
            f"---\ntitle: {topic}\n---\n\nBody of {topic}.\n", encoding="utf-8"
        )
    (tree_dir / "_tree.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tree_dir


def _write_index(tree_dir: Path, text: str) -> None:
    tree_dir.mkdir(parents=True, exist_ok=True)
    (tree_dir / "_tree.yaml").write_text(text, encoding="utf-8")


def test_seeded_framework_index_does_not_hide_a_populated_list_layout(tmp_path: Path) -> None:
    """The internal demo env's shape: 3 roots in one layout, 12 resident notes in the other.

    Before the fix this exported 3 nodes. The load-bearing halves are the key and title
    assertions — the list branch read only ``key:``, so lifting the shadow alone published
    twelve nodes named ''.
    """
    world = tmp_path / "world"
    world.mkdir()
    _plant_seeded_framework_layout(world)
    topics = [f"note-{i:02d}" for i in range(1, 13)]
    _plant_resident_list_layout(world, topics)

    nodes = ke.read_tree_nodes(world)

    assert len(nodes) == 15, [n["key"] for n in nodes]
    assert all(n["key"] and n["title"] for n in nodes), [(n["key"], n["title"]) for n in nodes]
    assert {n["key"] for n in nodes} == set(SEED_ROOTS) | set(topics)
    by_key = {n["key"]: n for n in nodes}
    assert all(f"Body of {t}." in by_key[t]["body"] for t in topics)
    assert ke.build_bundle(world, _SCRIPTS.parent.parent, env={}).counts()["tree"] == 15


@pytest.mark.parametrize("layout", [("knowledge", "tree"), ("tree",)])
def test_a_single_layout_exports_the_same_nodes_as_before(tmp_path: Path, layout: tuple[str, ...]) -> None:
    """One layout holding an index is read exactly as it was, and the writers' view of the same
    nodes differs from the export's by the name of the layout and by nothing else (g-374-951)."""
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, *layout)

    nodes = ke.read_tree_nodes(world)

    writer_nodes = ke._read_item_stores(world, for_writer=True)[0]
    assert writer_nodes == [{**node, "layout": "/".join(layout)} for node in nodes]
    assert ke._read_item_stores(world)[0] == nodes, "the export's own view carries no layout"
    assert len(nodes) == 1
    node = nodes[0]
    assert node["key"] == "widget-service-latency"
    assert node["title"] == "Widget service latency"
    assert node["summary"] == "One measured note about widget-service latency."
    assert node["body"].strip() == "A note."
    assert node["category"] == "intelligence/widget-service/latency.md"
    assert node["last_updated"] == "2026-08-26"


def test_the_framework_layout_wins_a_key_clash(tmp_path: Path) -> None:
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "knowledge", "tree")
    _write_index(
        world / "tree",
        "nodes:\n"
        "  widget-service-latency:\n"
        "    file: intelligence/widget-service/latency.md\n"
        "    summary: THE OTHER LAYOUT'S COPY.\n"
        "  only-in-sidecar:\n"
        "    file: intelligence/only.md\n"
        "    summary: Only here.\n",
    )

    nodes = {n["key"]: n for n in ke.read_tree_nodes(world)}

    assert sorted(nodes) == ["only-in-sidecar", "widget-service-latency"]
    assert nodes["widget-service-latency"]["summary"] == "One measured note about widget-service latency."


def test_entries_with_no_derivable_key_never_clash(tmp_path: Path) -> None:
    """An empty key is the absence of an identity, so two of them are two nodes."""
    world = tmp_path / "world"
    world.mkdir()
    _write_index(world / "knowledge" / "tree", "nodes:\n  - summary: first keyless entry\n")
    _write_index(world / "tree", "nodes:\n  - summary: second keyless entry\n")

    nodes = ke.read_tree_nodes(world)

    assert [n["summary"] for n in nodes] == ["first keyless entry", "second keyless entry"]


def test_a_list_entry_takes_its_key_from_topic_then_the_file_stem(tmp_path: Path) -> None:
    world = tmp_path / "world"
    world.mkdir()
    _write_index(
        world / "tree",
        "nodes:\n"
        "  - key: explicit-key\n"
        "    topic: ignored when a key is present\n"
        "    file: intelligence/a.md\n"
        "  - topic: Topic Without A Key\n"
        "    file: intelligence/b.md\n"
        "  - file: intelligence/stem-only-note.md\n",
    )

    nodes = ke.read_tree_nodes(world)

    assert [n["key"] for n in nodes] == ["explicit-key", "Topic Without A Key", "stem-only-note"]
    assert [n["title"] for n in nodes] == ["Explicit key", "Topic Without A Key", "Stem only note"]


def test_a_body_missing_from_its_own_layout_is_read_from_the_other(tmp_path: Path) -> None:
    """The article sits under the other layout's directory, in either direction."""
    world = tmp_path / "world"
    world.mkdir()
    framework = world / "knowledge" / "tree"
    sidecar = world / "tree"
    _write_index(framework, "nodes:\n  indexed-here:\n    file: intelligence/here.md\n    summary: s\n")
    _write_index(sidecar, "nodes:\n  indexed-there:\n    file: intelligence/there.md\n    summary: s\n")
    (sidecar / "intelligence").mkdir(parents=True)
    (sidecar / "intelligence" / "here.md").write_text("Written beside the other index.\n", encoding="utf-8")
    (framework / "intelligence").mkdir(parents=True)
    (framework / "intelligence" / "there.md").write_text("Written beside the first index.\n", encoding="utf-8")

    bodies = {n["key"]: n["body"].strip() for n in ke.read_tree_nodes(world)}

    assert bodies == {
        "indexed-here": "Written beside the other index.",
        "indexed-there": "Written beside the first index.",
    }


def test_a_node_of_the_other_layout_resolves_to_a_record_that_names_its_layout(
    tmp_path: Path,
) -> None:
    """A note the export publishes from either layout resolves, and the record says which layout
    it lives in, because the writers (edit, forget, undo, erase) work in that directory and must
    never settle a note against a tree it is not in (g-374-951). Until then a handle to a note of
    the second layout resolved to nothing: the member saw a note they could not correct or forget."""
    from knowledge_projection import item_handle

    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "knowledge", "tree")
    _plant_resident_list_layout(world, ["resident-note"])
    env = {"KNOWLEDGE_HANDLE_SECRET": SECRET, "ENVIRONMENT_ID": ENV_ID}

    bundle = ke.build_bundle(world, _SCRIPTS.parent.parent, env=env)
    published = {row["key"]: row for row in bundle.tree}
    assert set(published) == {"widget-service-latency", "resident-note"}
    assert published["resident-note"]["handle"] == item_handle("node", "resident-note", SECRET, ENV_ID)
    assert all("layout" not in row for row in published.values()), "the layout is not published"

    own = ke.resolve_item(world, item_handle("node", "widget-service-latency", SECRET, ENV_ID), env=env)
    assert own is not None and own[:2] == ("node", "widget-service-latency")
    assert own[2]["layout"] == "knowledge/tree"
    other = ke.resolve_item(world, item_handle("node", "resident-note", SECRET, ENV_ID), env=env)
    assert other is not None and other[:2] == ("node", "resident-note")
    assert other[2]["layout"] == "tree"
    assert ke.tree_dir_for_layout(world, other[2]["layout"]) == world / "tree"


def test_a_clashing_key_resolves_to_the_layout_the_export_published_it_from(tmp_path: Path) -> None:
    """The framework layout wins a key clash in the export, so a handle for that key names it."""
    from knowledge_projection import item_handle

    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "knowledge", "tree")
    _plant_tree(world, "tree")
    env = {"KNOWLEDGE_HANDLE_SECRET": SECRET, "ENVIRONMENT_ID": ENV_ID}

    hit = ke.resolve_item(world, item_handle("node", "widget-service-latency", SECRET, ENV_ID), env=env)

    assert hit is not None and hit[2]["layout"] == "knowledge/tree"


def test_a_hypothesis_whose_category_only_the_other_layout_carries_resolves(tmp_path: Path) -> None:
    """The exposure allowlist is DERIVED from the tree, so reading the writers' tree from one layout
    hid every hypothesis whose category only the other layout carries, though the bundle published
    it. The resolver reads what the bundle published (rb-10157)."""
    from knowledge_projection import item_handle

    world = tmp_path / "world"
    world.mkdir()
    _plant_seeded_framework_layout(world)
    _write_index(world / "tree", "nodes:\n  hive-note:\n    file: honeybees/hive.md\n    summary: About hives.\n")
    (world / "tree" / "honeybees").mkdir()
    (world / "tree" / "honeybees" / "hive.md").write_text("Hives hum.\n", encoding="utf-8")
    hypothesis = {**HYPOTHESIS, "id": "2026-08-26_bees", "category": "honeybees", "claim": "Bees vote on a site."}
    (world / "pipeline.jsonl").write_text(json.dumps(hypothesis) + "\n", encoding="utf-8")
    env = {"KNOWLEDGE_HANDLE_SECRET": SECRET, "ENVIRONMENT_ID": ENV_ID}

    handle = item_handle("hypothesis", "2026-08-26_bees", SECRET, ENV_ID)
    published = {row.get("handle") for row in ke.build_bundle(world, _SCRIPTS.parent.parent, env=env).hypotheses}
    assert handle in published, "positive control: the bundle publishes it"

    hit = ke.resolve_item(world, handle, env=env)
    assert hit is not None and hit[:2] == ("hypothesis", "2026-08-26_bees")


def test_tree_dir_for_layout_resolves_only_a_known_name_whose_index_exists(tmp_path: Path) -> None:
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "knowledge", "tree")
    _plant_tree(world, "tree")

    assert ke.tree_dir_for_layout(world, "knowledge/tree") == world / "knowledge" / "tree"
    assert ke.tree_dir_for_layout(world, "tree") == world / "tree"
    # A record is data. Anything but a known name is nothing, never a path built from it.
    for bad in (None, "", "other", "../tree", "/tmp", str(world / "tree"), "tree/", "Tree", 1, ["tree"]):
        assert ke.tree_dir_for_layout(world, bad) is None, bad
    (world / "tree" / "_tree.yaml").unlink()
    assert ke.tree_dir_for_layout(world, "tree") is None, "a layout whose index is gone is not redirected"
    assert ke.tree_dir_for_layout(world, "knowledge/tree") == world / "knowledge" / "tree"


def test_the_non_conformant_layout_is_announced_when_a_writer_is_sent_there(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "tree")

    assert ke.tree_dir_for_layout(world, "tree") == world / "tree"
    assert "non-conformant" in capsys.readouterr().err


def test_two_layouts_are_announced_by_the_export_and_not_repeated_by_a_writer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = tmp_path / "world"
    world.mkdir()
    _plant_tree(world, "knowledge", "tree")
    _plant_resident_list_layout(world, ["resident-note"])

    ke.read_tree_nodes(world)
    err = capsys.readouterr().err
    assert "2 tree layouts carry an index" in err
    # The notice used to say a member's edit or forget reaches only the first layout. It reaches
    # the layout the note lives in now, and a notice that says otherwise is a false claim (guard-417).
    assert "reaches only" not in err

    ke._read_item_stores(world, for_writer=True)
    assert "tree layouts carry an index" not in capsys.readouterr().err


def test_an_unreadable_layout_degrades_the_bundle_without_hiding_the_healthy_one(tmp_path: Path) -> None:
    """Either order: the healthy layout's notes still export, and ``status`` names the failure."""
    for broken, healthy in ((("tree",), ("knowledge", "tree")), (("knowledge", "tree"), ("tree",))):
        world = tmp_path / ("w-" + "-".join(broken))
        world.mkdir()
        _plant_tree(world, *healthy)
        _write_index(world.joinpath(*broken), "{[ this: is: not: valid: yaml")
        status: dict[str, object] = {}

        nodes = ke.read_tree_nodes(world, status=status)

        assert [n["key"] for n in nodes] == ["widget-service-latency"], broken
        assert status.get("degraded") is True, broken
        assert str(world.joinpath(*broken)) in str(status.get("path")), broken


def _plant_resident_guardrail(world: Path) -> None:
    """A rule the resident filed itself, under a topic slug no tree node carries.

    Shaped as the note tool writes it: ``source`` is the mark
    ``knowledge_projection.is_resident_authored`` reads. Since g-374-947 it is exposed
    WITHOUT the tree, so a degraded tree read no longer comes back all-zero.
    """
    rule = {
        "id": "guard-1",
        "rule": "Check the hive entrance before counting scouts.",
        "category": "honeybee-quorum-dispersion",
        "status": "active",
        "source": "autonomous-research",
    }
    (world / "guardrails.jsonl").write_text(json.dumps(rule) + "\n", encoding="utf-8")


def test_a_degraded_tree_that_still_yields_entries_does_not_replace_a_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal above must not hang on the degraded read coming back all-zero ().

    Until then it did: the category allowlist is derived from the tree, so a tree that
    could not be read emptied every other store, and "all four counts are zero" stood in
    for "the tree is broken". Entries the resident filed itself are now exposed without
    the allowlist, so the same degraded read returns counts, skips the all-zero branch, and
    would overwrite a bundle that has its whole tree with one that has none.

    The control is what keeps this test from passing for the old reason (guard-6327): a
    refusal because the bundle was all-zero would satisfy every assertion below, so the
    fixture is first shown to be degraded AND not all-zero.
    """
    world = tmp_path / "world"
    world.mkdir()
    _plant_malformed_tree(world)
    _plant_stores(world)
    _plant_resident_guardrail(world)

    status: dict[str, object] = {}
    probe = ke.build_bundle(world, tmp_path, tree_status=status)
    assert status.get("degraded") is True, "the fixture must degrade the tree read"
    assert probe.counts()["guardrails"] == 1, probe.counts()

    out = tmp_path / "bundle.json"
    out.write_text('{"previous": "good"}', encoding="utf-8")

    rc = _run_main(monkeypatch, world, out)

    assert rc == 2, rc
    assert json.loads(out.read_text(encoding="utf-8")) == {"previous": "good"}


def test_a_degraded_tree_that_still_yields_entries_publishes_them_when_nothing_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other arm of that pair: no previous bundle, so the partial bundle ships.

    It carries what the resident filed and NAMES why its tree is empty. Refusing here
    would publish nothing at all, which is strictly worse (the reasoning of
    ``test_known_cause_hollow_bundle_publishes_when_there_is_nothing_to_preserve``).
    """
    world = tmp_path / "world"
    world.mkdir()
    _plant_malformed_tree(world)
    _plant_stores(world)
    _plant_resident_guardrail(world)

    out = tmp_path / "bundle.json"
    assert not out.exists(), "precondition: nothing to preserve"

    rc = _run_main(monkeypatch, world, out)

    assert rc == 0, rc
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["counts"]["guardrails"] == 1, payload["counts"]
    assert payload["counts"]["tree"] == 0, payload["counts"]
    assert payload["degraded"][0].get("error"), "a bundle without its tree must NAME its cause"
