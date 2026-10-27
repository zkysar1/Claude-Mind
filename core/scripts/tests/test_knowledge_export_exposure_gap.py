"""The exposure gap: an export that drops what the stores hold must say so ().

The defect class. A vessel's bundle can come back as three seeded root headings and nothing
else while its stores hold notes, hypotheses and guardrails (g-374-896: the internal demo env
exported 3/0/0/0 over 12 notes, 13 hypotheses and 15 active guardrails; 92 of 209 vessels sat
at the empty-shape size). Nothing noticed, because the only check, the all-zero refusal in
``main()``, cannot fire on a seeded vessel: the three roots make ``counts.tree`` 3.

The fix is a detector, not a change to the refusal. ``exposure_gap`` counts what each store
HOLDS (the by-design cuts applied, the gate under test not) against what the bundle carries,
and the export writes one stderr line and one head-of-file key when they differ. The refusal
is deliberately untouched: a seeded vessel with genuinely empty stores must still write.

Two of the original defects are fixed (g-374-901 reads every layout with an index; g-374-947
exposes resident-filed records by provenance), so the original fixture no longer drops
anything on the current exporter. These tests therefore plant what the current exporter STILL
drops (a layout of notes with no index, records with no provenance mark), and REPLAY the
fixed defects by monkeypatch to show the detector would have caught them.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SCRIPTS))
import knowledge_projection as kp  # noqa: E402

_spec = importlib.util.spec_from_file_location("knowledge_export", _SCRIPTS / "knowledge-export.py")
ke = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(ke)

SEED_ROOTS = ("execution", "intelligence", "performance")
RESIDENT_POSITION = "open question captured while researching "


# --- fixtures ------------------------------------------------------------------------


def _plant_seeded_framework_layout(world: Path) -> Path:
    """The framework layout as the provisioner seeds it, no notes: three domain headings and
    the framework root's own ``system.md`` (measured on two seeded vessels, 2026-10-26)."""
    tree_dir = world / "knowledge" / "tree"
    tree_dir.mkdir(parents=True, exist_ok=True)
    lines = ["nodes:"]
    for root in (*SEED_ROOTS, "system"):
        lines += [f"  {root}:", f"    file: {root}.md", "    summary: Empty.", "    parent: root"]
        (tree_dir / f"{root}.md").write_text(f"# {root.title()}\n", encoding="utf-8")
    (tree_dir / "_tree.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tree_dir


def _plant_notes(world: Path, names: list[str], *, indexed: bool, layout: str = "tree") -> Path:
    """Notes under ``<world>/<layout>/intelligence/``, with or without an index listing them."""
    tree_dir = world / layout
    (tree_dir / "intelligence").mkdir(parents=True, exist_ok=True)
    lines = ["nodes:"]
    for name in names:
        (tree_dir / "intelligence" / f"{name}.md").write_text(f"Body of {name}.\n", encoding="utf-8")
        lines += [f"  - topic: {name}", f"    file: intelligence/{name}.md", f"    summary: About {name}."]
    if indexed:
        (tree_dir / "_tree.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tree_dir


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _hypothesis(i: int, **over: object) -> dict[str, object]:
    return {
        "id": f"2026-10-01_hyp-{i}",
        "title": f"Hypothesis {i}",
        "category": f"topic-{i}",
        "stage": "active",
        "position": "YES",
        **over,
    }


def _guardrail(i: int, **over: object) -> dict[str, object]:
    return {
        "id": f"guard-{i}",
        "rule": f"Rule {i}: check the widget before shipping.",
        "category": f"topic-{i}",
        "status": "active",
        **over,
    }


def _lesson(i: int, **over: object) -> dict[str, object]:
    return {
        "id": f"rb-{i}",
        "title": f"Lesson {i}",
        "content": f"Lesson {i} body.",
        "category": f"topic-{i}",
        "applies_to": "domain",
        **over,
    }


def _stamp(**over: object) -> dict[str, object]:
    """The provenance mark the resident's note tools write."""
    return {"source": kp.RESIDENT_SOURCE, **over}


def _seeded_vessel_with_dropped_records(world: Path) -> None:
    """The internal demo env's shape, with what the CURRENT exporter still drops.

    Seeded index (3 roots), 12 notes in a second layout that has no index, 13 hypotheses and
    15 active guardrails that carry no provenance mark and sit under categories no tree node
    carries. The notes and records are real; nothing about them is exported.
    """
    world.mkdir(parents=True, exist_ok=True)
    _plant_seeded_framework_layout(world)
    _plant_notes(world, [f"note-{i:02d}" for i in range(1, 13)], indexed=False)
    _write_jsonl(world / "pipeline.jsonl", [_hypothesis(i) for i in range(1, 14)])
    _write_jsonl(world / "guardrails.jsonl", [_guardrail(i) for i in range(1, 16)])


def _healthy_vessel(world: Path) -> None:
    """A vessel whose bundle carries everything its stores hold, by all three routes in."""
    world.mkdir(parents=True, exist_ok=True)
    _plant_seeded_framework_layout(world)
    _plant_notes(world, ["alpha-note", "beta-note", "gamma-note", "delta-note"], indexed=True)
    _write_jsonl(
        world / "pipeline.jsonl",
        [
            _hypothesis(1, position=RESIDENT_POSITION + "widgets"),  # provenance, odd category
            _hypothesis(2, position=RESIDENT_POSITION + "gadgets"),
            _hypothesis(3, category="intelligence"),  # allowlisted category, no mark
        ],
    )
    _write_jsonl(
        world / "guardrails.jsonl",
        [_guardrail(1, **_stamp()), _guardrail(2, **_stamp()), _guardrail(3, category="intelligence")],
    )
    _write_jsonl(
        world / "reasoning-bank.jsonl",
        [_lesson(1, category="intelligence"), _lesson(2, **_stamp())],
    )


def _run_main(monkeypatch: pytest.MonkeyPatch, world: Path, out: Path | None, *extra: str) -> int:
    monkeypatch.setenv("WORLD_PATH", str(world))
    monkeypatch.delenv("MIND_WORLD", raising=False)
    monkeypatch.delenv("META_PATH", raising=False)
    args = ["-o", str(out)] if out is not None else []
    return ke.main([*args, *extra])


def _bundle(out: Path) -> dict[str, object]:
    return json.loads(out.read_text(encoding="utf-8"))


GAP_LINE = "exposure gap"


# --- the pure predicates --------------------------------------------------------------


def test_seeded_roots_are_the_three_the_provisioner_plants() -> None:
    assert kp.SEEDED_TREE_ROOTS == SEED_ROOTS


@pytest.mark.parametrize(
    ("kind", "entry", "expected"),
    [
        ("guardrail", _guardrail(1), True),
        ("guardrail", _guardrail(1, status="retired"), False),
        ("guardrail", _guardrail(1, status=None), False),
        ("guardrail", _guardrail(1, rule="Planted by g-374-123 as its marker."), False),
        ("guardrail", _guardrail(1, category="system"), False),
        ("guardrail", _guardrail(1, category=""), False),
        ("hypothesis", _hypothesis(1), True),
        ("hypothesis", _hypothesis(1, forgotten_at="2026-10-02T00:00:00"), False),
        ("hypothesis", _hypothesis(1, prediction="Closes g-12-3."), False),
        ("hypothesis", _hypothesis(1, category="system/x"), False),
        ("lesson", _lesson(1), True),
        ("lesson", _lesson(1, applies_to="any"), True),
        ("lesson", _lesson(1, applies_to="framework"), False),
        ("lesson", _lesson(1, failure_lesson="Fixed under g-9-9."), False),
        ("lesson", _lesson(1, category=""), False),
        ("note", _lesson(1), False),
    ],
)
def test_exposure_candidate_applies_only_the_by_design_cuts(
    kind: str, entry: dict[str, object], expected: bool
) -> None:
    """A live record under a real category is a candidate with NO provenance mark and NO
    allowlisted category: those are the gate, and counting them out would zero every gap."""
    assert kp.exposure_candidate(kind, entry) is expected


def test_cites_framework_goal_reads_the_fields_the_provenance_probe_reads() -> None:
    assert kp.cites_framework_goal("guardrail", {"rule": "see g-1-2"})
    assert kp.cites_framework_goal("hypothesis", {"prediction": "g-1-2"})
    assert kp.cites_framework_goal("lesson", {"failure_lesson": "g-1-2"})
    assert not kp.cites_framework_goal("guardrail", {"title": "g-1-2"})  # not a probed field
    assert not kp.cites_framework_goal("node", {"rule": "g-1-2"})  # unknown kind reads nothing


def test_exposure_counts_agree_with_what_project_publishes() -> None:
    """``exported`` is taken from the projection's own predicates, so it must equal what
    ``project`` actually publishes. Three exposed by category or mark, three dropped."""
    nodes = [{"category": "intelligence/a.md", "file": "intelligence/a.md"}]
    hyps = [
        _hypothesis(1, category="intelligence"),
        _hypothesis(2, position=RESIDENT_POSITION + "x"),
        _hypothesis(3, category="intelligence"),
        _hypothesis(4),
        _hypothesis(5),
        _hypothesis(6),
    ]
    counts = kp.exposure_counts(tree_nodes=nodes, hypotheses=hyps, guardrails=[], reasoning=[])
    bundle = kp.project(
        tree_nodes=nodes,
        reasoning=[],
        guardrails=[],
        hypotheses=hyps,
        redactor=kp.Redactor(agent_names=(), workspace_paths=(), secret_values=()),
    )
    assert counts["hypotheses"] == {"present": 6, "exported": 3}
    assert len(bundle.hypotheses) == counts["hypotheses"]["exported"]


# --- the tree census ------------------------------------------------------------------


def test_only_notes_count_as_held_tree_files(tmp_path: Path) -> None:
    """Index, hidden and underscore files, non-markdown, the framework subtree and the seeded
    headings at the top of a layout are not notes; a nested file with a seed's name IS."""
    world = tmp_path / "world"
    base = world / "tree"
    for rel in (
        "intelligence/real.md",
        "intelligence/execution.md",  # nested: a note that happens to share a seed's name
        "execution.md",  # the seeded heading
        "performance.md",
        "system.md",  # the framework root's own heading
        "loose-note.md",  # top level, not a seed: a note
        "intelligence/_draft.md",
        "intelligence/.hidden.md",
        "intelligence/readme.txt",
        "system/framework.md",
        ".history/old.md",
    ):
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_text("x\n", encoding="utf-8")
    other = world / "knowledge" / "tree" / "intelligence"
    other.mkdir(parents=True)
    (other / "real.md").write_text("same relative path in the other layout\n", encoding="utf-8")
    (other / "second.md").write_text("x\n", encoding="utf-8")

    assert ke._tree_note_paths(world) == {
        "intelligence/real.md",
        "intelligence/execution.md",
        "loose-note.md",
        "intelligence/second.md",
    }


def test_seeded_headings_with_no_index_are_not_a_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The headings are on disk before any index lists them. A vessel in that state holds
    nothing the resident wrote, so it must not read as three unexported notes."""
    world = tmp_path / "world"
    tree_dir = world / "tree"
    tree_dir.mkdir(parents=True)
    for root in (*SEED_ROOTS, "system"):
        (tree_dir / f"{root}.md").write_text(f"# {root}\n", encoding="utf-8")
    out = tmp_path / "bundle.json"

    assert _run_main(monkeypatch, world, out) == 0

    assert "exposure_gap" not in _bundle(out)


# --- the export -----------------------------------------------------------------------


def test_a_seeded_vessel_that_exports_nothing_it_holds_names_the_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outcome 1. The bundle is the 3/0/0/0 the demo env published, and now it says why."""
    world = tmp_path / "world"
    _seeded_vessel_with_dropped_records(world)
    out = tmp_path / "bundle.json"

    rc = _run_main(monkeypatch, world, out)

    assert rc == 0, rc
    bundle = _bundle(out)
    counts = bundle["counts"]
    assert (counts["tree"], counts["hypotheses"], counts["guardrails"], counts["lessons"]) == (3, 0, 0, 0)
    assert bundle["exposure_gap"] == {
        "tree": {"present": 12, "exported": 0, "gap": 12},
        "hypotheses": {"present": 13, "exported": 0, "gap": 13},
        "guardrails": {"present": 15, "exported": 0, "gap": 15},
    }
    err = capsys.readouterr().err
    lines = [ln for ln in err.splitlines() if GAP_LINE in ln]
    assert len(lines) == 1, err
    assert lines[0].startswith("[knowledge-export] WARNING:")
    assert "tree 12 of 12" in lines[0] and "hypotheses 13 of 13" in lines[0] and "guardrails 15 of 15" in lines[0]


def test_the_gap_sits_at_the_head_of_the_file_before_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = tmp_path / "world"
    _seeded_vessel_with_dropped_records(world)
    out = tmp_path / "bundle.json"
    _run_main(monkeypatch, world, out)

    keys = list(_bundle(out))
    assert keys.index("generated_at") < keys.index("exposure_gap") < keys.index("counts")
    text = out.read_text(encoding="utf-8")
    assert text.index('"exposure_gap"') < text.index('"counts"') < text.index('"tree": [')
    assert text.index('"counts"') < 600, "a head-of-file read reaches the gap before any item"


def test_the_original_defects_replayed_are_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The demo env as it really was: its notes indexed in the second layout and its records
    stamped by the note tools. The current exporter carries all of it, so there is no gap.
    Replaying the two fixed defects (first index wins; provenance does not count) brings the
    3/0/0/0 back, and the detector names it."""
    world = tmp_path / "world"
    world.mkdir()
    _plant_seeded_framework_layout(world)
    _plant_notes(world, [f"note-{i:02d}" for i in range(1, 13)], indexed=True)
    _write_jsonl(world / "pipeline.jsonl", [_hypothesis(i, position=RESIDENT_POSITION + "x") for i in range(1, 14)])
    _write_jsonl(world / "guardrails.jsonl", [_guardrail(i, **_stamp()) for i in range(1, 16)])

    fixed_out = tmp_path / "fixed.json"
    assert _run_main(monkeypatch, world, fixed_out) == 0
    fixed = _bundle(fixed_out)
    assert "exposure_gap" not in fixed
    assert fixed["counts"]["tree"] == 15 and fixed["counts"]["hypotheses"] == 13
    assert fixed["counts"]["guardrails"] == 15
    assert GAP_LINE not in capsys.readouterr().err

    # First index wins: only the first layout that carries an index is read, which is what the
    # exporter did before  and what hid the second layout's notes.
    real_layouts_present = ke._tree_layouts_present
    monkeypatch.setattr(ke, "_tree_layouts_present", lambda w: real_layouts_present(w)[:1])
    monkeypatch.setattr(kp, "is_resident_authored", lambda kind, entry: False)
    replay_out = tmp_path / "replay.json"
    assert _run_main(monkeypatch, world, replay_out) == 0
    replay = _bundle(replay_out)
    assert (replay["counts"]["tree"], replay["counts"]["hypotheses"], replay["counts"]["guardrails"]) == (3, 0, 0)
    assert replay["exposure_gap"] == {
        "tree": {"present": 12, "exported": 0, "gap": 12},
        "hypotheses": {"present": 13, "exported": 0, "gap": 13},
        "guardrails": {"present": 15, "exported": 0, "gap": 15},
    }
    assert GAP_LINE in capsys.readouterr().err


def test_a_healthy_vessel_emits_neither_the_line_nor_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outcome 2, first clause: items present equal items exported."""
    world = tmp_path / "world"
    _healthy_vessel(world)
    out = tmp_path / "bundle.json"

    assert _run_main(monkeypatch, world, out) == 0

    bundle = _bundle(out)
    assert "exposure_gap" not in bundle
    counts = bundle["counts"]
    assert (counts["tree"], counts["hypotheses"], counts["guardrails"], counts["lessons"]) == (7, 3, 3, 2)
    assert GAP_LINE not in capsys.readouterr().err


def test_a_seeded_vessel_with_genuinely_empty_stores_still_writes_its_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outcome 2, second clause. What stays in the stores here is the seed: three headings and
    the birth guardrail, which carries the resident's mark and cites the goal that planted it.
    The detector must not count either, and the refusal must not start refusing. The rule sits
    under a category no tree node carries, so the projection hides it by its goal id alone:
    a detector that forgot that cut would report a gap on every freshly provisioned vessel."""
    world = tmp_path / "world"
    world.mkdir()
    _plant_seeded_framework_layout(world)
    _write_jsonl(
        world / "guardrails.jsonl",
        [_guardrail(1, rule="Planted by g-374-123; this is its marker.", **_stamp())],
    )
    out = tmp_path / "bundle.json"

    rc = _run_main(monkeypatch, world, out)

    assert rc == 0, rc
    bundle = _bundle(out)
    assert bundle["counts"]["tree"] == 3
    assert "exposure_gap" not in bundle
    assert GAP_LINE not in capsys.readouterr().err


def test_what_the_design_hides_is_never_counted_as_a_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A retired rule, a forgotten hypothesis, a framework-scoped lesson, an untagged record and
    the framework subtree are hidden on purpose. None of them is a gap."""
    world = tmp_path / "world"
    _healthy_vessel(world)
    system_dir = world / "knowledge" / "tree" / "system"
    system_dir.mkdir()
    (system_dir / "plumbing.md").write_text("framework\n", encoding="utf-8")
    pipeline = [_hypothesis(1, position=RESIDENT_POSITION + "x")]
    pipeline += [_hypothesis(2, forgotten_at="2026-10-02T00:00:00"), _hypothesis(3, category="")]
    _write_jsonl(world / "pipeline.jsonl", pipeline)
    _write_jsonl(
        world / "guardrails.jsonl",
        [_guardrail(1, **_stamp()), _guardrail(2, status="retired"), _guardrail(3, category="system")],
    )
    _write_jsonl(
        world / "reasoning-bank.jsonl",
        [_lesson(1, category="intelligence"), _lesson(2, applies_to="framework", category="intelligence")],
    )
    out = tmp_path / "bundle.json"

    assert _run_main(monkeypatch, world, out) == 0

    assert "exposure_gap" not in _bundle(out)
    assert GAP_LINE not in capsys.readouterr().err


def test_a_note_no_index_lists_and_a_key_clash_are_held_not_exported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = tmp_path / "world"
    world.mkdir()
    framework = world / "knowledge" / "tree"
    (framework / "intelligence").mkdir(parents=True)
    (framework / "_tree.yaml").write_text(
        "nodes:\n  shared-key:\n    file: intelligence/first.md\n    summary: s\n", encoding="utf-8"
    )
    (framework / "intelligence" / "first.md").write_text("x\n", encoding="utf-8")
    (framework / "intelligence" / "unlisted.md").write_text("x\n", encoding="utf-8")  # no index entry
    sidecar = world / "tree"
    (sidecar / "intelligence").mkdir(parents=True)
    (sidecar / "_tree.yaml").write_text(
        "nodes:\n  shared-key:\n    file: intelligence/second.md\n    summary: dropped\n", encoding="utf-8"
    )
    (sidecar / "intelligence" / "second.md").write_text("x\n", encoding="utf-8")  # its key clashes
    out = tmp_path / "bundle.json"

    assert _run_main(monkeypatch, world, out) == 0

    assert _bundle(out)["exposure_gap"] == {"tree": {"present": 3, "exported": 1, "gap": 2}}


def test_okf_mode_warns_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = tmp_path / "world"
    _seeded_vessel_with_dropped_records(world)

    rc = _run_main(monkeypatch, world, None, "--format", "okf", "--out-dir", str(tmp_path / "okf"))

    assert rc == 0, rc
    assert GAP_LINE in capsys.readouterr().err


def test_the_report_is_counts_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The line goes to a journal and the key to a bundle a fleet read opens by its head. Neither
    may carry a name, a path or a word of an item."""
    world = tmp_path / "world"
    _seeded_vessel_with_dropped_records(world)
    secret = "zz9-private-plan"
    (world / "tree" / "intelligence" / f"{secret}.md").write_text(f"{secret}\n", encoding="utf-8")
    _write_jsonl(
        world / "pipeline.jsonl", [_hypothesis(1, title=secret, category=secret, claim=secret)]
    )
    out = tmp_path / "bundle.json"

    assert _run_main(monkeypatch, world, out) == 0

    gap = _bundle(out)["exposure_gap"]
    assert secret not in json.dumps(gap)
    assert secret not in capsys.readouterr().err
    assert all(
        type(v) is int for store in gap.values() for v in store.values()
    ), "every leaf of the report is a number"


# --- controls: the silence above is produced by the cuts, not by a blind detector ------


def test_control_the_detector_flags_the_by_design_fixture_if_the_cuts_were_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect injection. Make every record a candidate and the fixture that reports no gap
    reports one: the zero in the by-design test comes from ``exposure_candidate``."""
    world = tmp_path / "world"
    _healthy_vessel(world)
    _write_jsonl(world / "guardrails.jsonl", [_guardrail(1, **_stamp()), _guardrail(2, status="retired")])
    clean = tmp_path / "clean.json"
    assert _run_main(monkeypatch, world, clean) == 0
    assert "exposure_gap" not in _bundle(clean)

    monkeypatch.setattr(kp, "exposure_candidate", lambda kind, entry: True)
    broken = tmp_path / "broken.json"
    assert _run_main(monkeypatch, world, broken) == 0
    assert _bundle(broken)["exposure_gap"]["guardrails"] == {"present": 2, "exported": 1, "gap": 1}


def test_control_the_detector_flags_the_healthy_fixture_if_the_gate_stopped_exposing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect injection on the other side: a gate that stops recognising provenance and
    categories is exactly what the detector exists for, and the healthy fixture turns red."""
    world = tmp_path / "world"
    _healthy_vessel(world)
    monkeypatch.setattr(kp, "is_resident_authored", lambda kind, entry: False)
    monkeypatch.setattr(kp, "is_exposed_by_category", lambda entry, allow: False)
    out = tmp_path / "bundle.json"

    assert _run_main(monkeypatch, world, out) == 0

    gap = _bundle(out)["exposure_gap"]
    assert gap["hypotheses"] == {"present": 3, "exported": 0, "gap": 3}
    assert gap["guardrails"] == {"present": 3, "exported": 0, "gap": 3}
    assert gap["lessons"] == {"present": 2, "exported": 0, "gap": 2}
