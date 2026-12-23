"""Dogfood suite for claim_artifact_sweep (forge-skill Step 3.6, ).

FIXTURE SEAM — what these tests DO and DO NOT cover (guard-1462).

Two seams are used deliberately, because a single seam would leave the layer
that actually carried a real bug untested:

  seam A — classify() directly.  Covers the three-way verdict logic only.
           EXCLUDES: file enumeration, glob patterns, JSONL parsing, the
           nested-goal flatten, window building, adjacency merge, coverage
           accounting. A classify-only suite would have passed green through
           the measured 2026-08-01 defect where the goals surface scanned 28
           aspiration wrappers instead of 4,687 nested goals — that bug lives
           entirely upstream of classify().

  seam B — sweep() against a tmp WORLD_DIR/PROJECT_ROOT.  Covers enumeration,
           parsing, the nested flatten, coverage counting, and the UNREADABLE
           verdict. EXCLUDES: the argparse/CLI layer, the text renderer, and
           the real-corpus scale. Those are covered by the LIVE run recorded in
           the goal's verify summary, not here.

Anti-vacuity: the PASS / FAIL / EDGE fixtures must produce THREE DISTINCT
verdicts. A suite where PASS and FAIL agree proves nothing (guard-1220). Each
assertion below is per-fixture rather than an aggregate count, so a defect that
corrupts one axis cannot hide behind a summary line that happens to stay green
(guard-1793).
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import claim_artifact_sweep as mod  # noqa: E402


TOKENS = ["WidgetWatch", "delimiter", "processed"]


# ---------------------------------------------------------------- seam A ----

def test_pass_fixture_asserts():
    """PASS: tokens co-occur, no retraction marker -> ASSERTS."""
    excerpt = "WidgetWatch counts the whole prefix without a delimiter, so processed items inflate it."
    verdict, why = mod.classify(excerpt, TOKENS, TOKENS, 2)
    assert verdict == "ASSERTS", why


def test_fail_fixture_already_corrected():
    """FAIL: same tokens, retraction marker present -> ALREADY_CORRECTED.

    Differs from the PASS fixture in exactly one respect (the marker), so the
    verdict split is attributable to the marker and nothing else.
    """
    excerpt = ("CORRECTED: WidgetWatch counts the whole prefix without a delimiter, "
               "so processed items inflate it. This mechanism was FALSIFIED.")
    verdict, why = mod.classify(excerpt, TOKENS, TOKENS, 2)
    assert verdict == "ALREADY_CORRECTED", why


def test_edge_fixture_unrelated():
    """EDGE: only one token present -> UNRELATED (same words, other subject)."""
    excerpt = "The processed order queue drains nightly."
    verdict, why = mod.classify(excerpt, ["processed"], TOKENS, 2)
    assert verdict == "UNRELATED", why


def test_three_fixtures_are_mutually_distinct():
    """Anti-vacuity: the three fixtures must not collapse to one verdict."""
    a = mod.classify("WidgetWatch delimiter processed", TOKENS, TOKENS, 2)[0]
    b = mod.classify("retracted: WidgetWatch delimiter processed", TOKENS, TOKENS, 2)[0]
    c = mod.classify("processed only", ["processed"], TOKENS, 2)[0]
    assert len({a, b, c}) == 3, f"verdicts collapsed: {a},{b},{c}"


def test_min_tokens_threshold_is_load_bearing():
    """Raising min_tokens must be able to flip ASSERTS -> UNRELATED."""
    excerpt = "WidgetWatch uses a delimiter."
    assert mod.classify(excerpt, ["WidgetWatch", "delimiter"], TOKENS, 2)[0] == "ASSERTS"
    assert mod.classify(excerpt, ["WidgetWatch", "delimiter"], TOKENS, 3)[0] == "UNRELATED"


def test_append_only_stores_get_mark_never_remove_shape():
    """guard-1072: union-by-id stores must never be told to remove."""
    for surface in ("reasoning_bank", "guardrails", "goals", "goals_agent_queue"):
        assert "NEVER pop/remove" in mod.correction_shape(surface)
    assert mod.correction_shape("knowledge_tree") == "edit-in-place"


# ---------------------------------------------------------------- seam B ----

@pytest.fixture
def tmp_world(tmp_path, monkeypatch):
    """Minimal world + project tree, wired into the module's resolved paths."""
    world = tmp_path / "world"
    proj = tmp_path / "proj"
    (world / "knowledge" / "tree" / "sys").mkdir(parents=True)
    (world / "conventions").mkdir(parents=True)
    for sub in ("core/config/conventions", "core/scripts", ".claude/rules", ".claude/skills",
                "mind_api/src/endpoints", "mind_api/tests"):
        (proj / sub).mkdir(parents=True)
    (world / "scripts").mkdir(parents=True)

    (world / "knowledge" / "tree" / "sys" / "node.md").write_text(
        "# Node\nWidgetWatch counts the whole prefix with no delimiter, so processed keys count.\n",
        encoding="utf-8")
    # Every real tree has an index; a quiet one keeps the tree_index surface readable.
    (world / "knowledge" / "tree" / "_tree.yaml").write_text(
        "nodes:\n  sys:\n    summary: a quiet index summary\n", encoding="utf-8")

    rb = [
        {"id": "rb-001", "title": "asserting entry",
         "content": "WidgetWatch has no delimiter and therefore counts processed keys."},
        {"id": "rb-002", "title": "corrected entry",
         "content": "FALSIFIED: WidgetWatch does use a delimiter; processed keys are excluded."},
        {"id": "rb-003", "title": "unrelated entry",
         "content": "The processed order queue drains nightly."},
    ]
    (world / "reasoning-bank.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rb), encoding="utf-8")
    (world / "guardrails.jsonl").write_text(
        json.dumps({"id": "guard-001", "rule": "unrelated rule"}), encoding="utf-8")

    # ONE aspiration wrapper holding TWO goals. The asserting text lives only in
    # the NESTED goal — a non-flattening reader scans 1 record and finds nothing.
    (world / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-001", "title": "wrapper", "description": "nothing here",
        "goals": [
            {"id": "g-1", "title": "nested asserting goal",
             "description": "WidgetWatch counts processed keys because it lacks a delimiter."},
            {"id": "g-2", "title": "quiet goal", "description": "unrelated work"},
        ],
    }), encoding="utf-8")

    # The board and the meta store are scanned surfaces (): both roots must exist, or the
    # fixture's CLEAN-path tests would read UNREADABLE_SURFACES. The meta store is the sibling of the
    # world dir; raising=False keeps the older tests importable against a module that lacks META_DIR.
    (world / "board").mkdir()
    meta = tmp_path / "meta"
    meta.mkdir()
    monkeypatch.setattr(mod, "WORLD_DIR", world)
    monkeypatch.setattr(mod, "PROJECT_ROOT", proj)
    monkeypatch.setattr(mod, "META_DIR", meta, raising=False)
    # sweep() also scans every real repo agents/*/aspirations.jsonl via agents_root()
    # (goals_agent_* surfaces). Without isolating that, the fixture's CLEAN-path tests
    # read the LIVE agent queues — which carry goals with content in unread narrative
    # fields — and the verdict answers INCOMPLETE_FIELDS instead of CLEAN ().
    # agents_root() reads _paths.PROJECT_ROOT at CALL time, so patch the module the
    # function actually resolves through (mod imported it directly, but the function
    # body closes over _paths.PROJECT_ROOT), and point it at an empty tmp dir.
    import _paths as _ap
    monkeypatch.setattr(_ap, "PROJECT_ROOT", proj)
    (proj / "proj_agents_empty").mkdir(exist_ok=True)
    monkeypatch.setattr(_ap, "AGENTS_PARENT_DIR", "proj_agents_empty")
    monkeypatch.delenv("MIND_AGENT", raising=False)
    return world, proj


def test_sweep_finds_nested_goal_descriptions(tmp_world):
    """Regression: goals must be FLATTENED out of their aspiration wrapper.

    Measured 2026-08-01 — the pre-fix reader scanned 28 wrappers and missed
    4,687 nested goals, i.e. 99.4% of the goal-description surface, while
    reporting a healthy-looking non-zero coverage count.
    """
    res = mod.sweep(TOKENS, min_tokens=2)
    assert res["coverage"]["goals"]["scanned"] == 2, "nested goals not flattened"
    ids = [h["record_id"] for h in res["asserts"] if h["surface"] == "goals"]
    assert "g-1" in ids


def _goal_verdicts(world, goals):
    (world / "aspirations.jsonl").write_text(json.dumps(
        {"id": "asp-002", "title": "wrapper", "description": "nothing here", "goals": goals}),
        encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    return {h["record_id"]: h["verdict"] for h in res["all_hits"] if h["surface"] == "goals"}


def test_progress_note_is_a_swept_goal_field(tmp_world):
    """: an assertion that sits ONLY in progress_note is reported ASSERTS.

    Anti-vacuity: the same text in a field the sweep does not read (`scratch`) is not reported,
    so a pass cannot come from the sweep matching on the whole record.
    """
    world, _ = tmp_world
    claim = "WidgetWatch counts processed keys because it lacks a delimiter."
    got = _goal_verdicts(world, [
        {"id": "g-pn", "title": "quiet", "progress_note": claim},
        {"id": "g-other", "title": "quiet", "scratch": claim},
    ])
    assert got.get("g-pn") == "ASSERTS"
    assert "g-other" not in got


def test_a_phrase_only_in_a_precondition_description_reads_corrections_required(tmp_world):
    """, outcome 2 (the positive control that failed on 2026-11-23): the claim
    text stands ONLY in verification.preconditions[].description — the field the sweep used
    to leave unread — and must now read ASSERTS. Anti-vacuity: the same text in an unknown
    field (`scratch`) is NOT reported, so the pass cannot come from whole-record matching."""
    world, _ = tmp_world
    claim = "WidgetWatch counts processed keys because it lacks a delimiter."
    got = _goal_verdicts(world, [
        {"id": "g-pc-dict", "title": "quiet", "verification": {
            "preconditions": [{"id": "pc-1", "type": "command_succeeds",
                               "command": "true", "description": claim}]}},
        {"id": "g-pc-string", "title": "quiet", "verification": {
            "preconditions": [claim]}},
        {"id": "g-other", "title": "quiet", "scratch": claim},
    ])
    assert got.get("g-pc-dict") == "ASSERTS", got
    assert got.get("g-pc-string") == "ASSERTS", got
    assert "g-other" not in got


def test_a_corrected_precondition_reads_already_corrected(tmp_world):
    """The retraction lands in the precondition description like any other unit: the
    latest block that speaks to the claim decides."""
    world, _ = tmp_world
    got = _goal_verdicts(world, [
        {"id": "g-pc-fixed", "title": "quiet", "verification": {
            "preconditions": [{"id": "pc-1", "type": "file_exists_after",
                               "description": "FALSIFIED: WidgetWatch does use a delimiter; "
                                              "processed keys are excluded."}]}},
    ])
    assert got.get("g-pc-fixed") == "ALREADY_CORRECTED", got


def test_unread_narrative_field_forces_incomplete_fields(tmp_world):
    """, outcome 1: a scanned goal holding content in a NAMED-UNREAD narrative
    field makes a CLEAN verdict a vacuous zero for that field, so the verdict answers
    INCOMPLETE_FIELDS, the coverage names the fields read and unread, and the per-field
    counts say how many scanned records carry content in each."""
    world, _ = tmp_world
    (world / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-inf", "title": "wrapper", "description": "nothing here",
        "goals": [
            {"id": "g-rn", "title": "quiet", "release_negatives": [
                {"box": "cc-01", "agent": "alpha", "kind": "progress",
                 "reason": "WidgetWatch processed keys count with no delimiter"}]},
            {"id": "g-fh", "title": "quiet", "fire_when": "WidgetWatch processed keys fire"},
        ],
    }), encoding="utf-8")
    res = mod.sweep(["ZZZnotpresent", "QQQabsent"], min_tokens=2)
    assert res["counts"]["ASSERTS"] == 0
    assert res["verdict"] == "INCOMPLETE_FIELDS"
    assert "goals" in res["goal_surfaces_with_unread_fields"]
    cov = res["coverage"]["goals"]
    assert "verification.preconditions" in cov["fields_read"]
    assert "release_negatives" in cov["fields_unread"]
    assert "fire_when" in cov["fields_unread"]
    assert cov["unread_field_counts"]["release_negatives"] == 1
    assert cov["unread_field_counts"]["fire_when"] == 1


def test_precondition_reading_does_not_force_incomplete_fields(tmp_world):
    """The field the fix READS is never counted unread: a goal whose only narrative content
    is a precondition description keeps the CLEAN verdict (the unread counts are zero)."""
    world, _ = tmp_world
    (world / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-pconly", "title": "wrapper", "description": "nothing here",
        "goals": [{"id": "g-pconly", "title": "quiet", "verification": {
            "preconditions": [{"id": "pc-1", "type": "command_succeeds",
                               "command": "true", "description": "a precondition note"}]}}],
    }), encoding="utf-8")
    res = mod.sweep(["ZZZnotpresent", "QQQabsent"], min_tokens=2)
    assert res["verdict"] == "CLEAN"
    cov = res["coverage"]["goals"]
    assert not cov["unread_field_counts"]


def test_goal_coverage_table_names_the_fields_it_reads_and_leaves(tmp_world):
    """guard-3489's design-time complement: the coverage table itself must name the goal
    fields the sweep reads and the ones it does not — a field list is a hidden premise
    unless the table prints it (the PRODUCT_REPO_GLOBS precedent)."""
    res = mod.sweep(TOKENS, min_tokens=2)
    cov = res["coverage"]["goals"]
    assert "verification.preconditions" in cov["fields_read"]
    assert set(mod._GOAL_FIELDS) <= set(cov["fields_read"])
    assert "release_negatives" in cov["fields_unread"]
    assert "verification.preconditions" not in cov["fields_unread"]


def test_a_long_append_ordered_note_is_classified_block_by_block(tmp_world):
    """The LATEST block that speaks to the claim decides, and an unrelated retraction elsewhere
    in the note does not mask a block that still asserts it."""
    world, _ = tmp_world
    asserts = "WidgetWatch counts processed keys because it lacks a delimiter."
    corrects = "FALSIFIED: WidgetWatch does use a delimiter; processed keys are excluded."
    unrelated_retraction = "FALSIFIED: the cache TTL is 30 s, it is 60 s."
    got = _goal_verdicts(world, [
        {"id": "g-asserted-then-corrected", "progress_note":
            asserts + "\n[appended:a]\n" + corrects + "\n[appended:b]"},
        {"id": "g-asserted-beside-unrelated-retraction", "progress_note":
            asserts + "\n[appended:a]\n" + unrelated_retraction + "\n[appended:b]"},
        {"id": "g-corrected-then-restated", "progress_note":
            corrects + "\n[appended:a]\n" + asserts + "\n[appended:b]"},
    ])
    assert got["g-asserted-then-corrected"] == "ALREADY_CORRECTED"
    assert got["g-asserted-beside-unrelated-retraction"] == "ASSERTS"
    assert got["g-corrected-then-restated"] == "ASSERTS"


def test_sweep_separates_the_three_verdicts_on_a_real_tree(tmp_world):
    res = mod.sweep(TOKENS, min_tokens=2)
    by_id = {h["record_id"]: h["verdict"] for h in res["all_hits"]
             if h["surface"] == "reasoning_bank"}
    assert by_id.get("rb-001") == "ASSERTS"
    assert by_id.get("rb-002") == "ALREADY_CORRECTED"
    assert by_id.get("rb-003") in (None, "UNRELATED")
    assert res["verdict"] == "CORRECTIONS_REQUIRED"


def test_sweep_reports_clean_when_nothing_asserts(tmp_world):
    """Two-way proof: a token set that matches nothing must NOT say CORRECTIONS_REQUIRED.

    g-115-15932: with the fixture's goals holding content in narrative fields the sweep
    names UNREAD (description/motivation), the honest verdict is INCOMPLETE_FIELDS, not a
    vacuous CLEAN — the fixture was rewritten to a narrative-empty shape for the CLEAN case
    (see test_unread_narrative_field_forces_incomplete_fields)."""
    world, _ = tmp_world
    (world / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-clean", "title": "wrapper", "description": "nothing here",
        "goals": [{"id": "g-clean", "title": "quiet goal"}],
    }), encoding="utf-8")
    res = mod.sweep(["ZZZnotpresent", "QQQabsent"], min_tokens=2)
    assert res["counts"]["ASSERTS"] == 0
    assert res["verdict"] == "CLEAN"


def test_unreadable_surface_is_not_reported_as_clean(tmp_world):
    """rb-245: a zero from a failed path is vacuous, never a pass."""
    world, _ = tmp_world
    (world / "reasoning-bank.jsonl").unlink()
    res = mod.sweep(TOKENS, min_tokens=2)
    assert "reasoning_bank" in res["unreadable_surfaces"]
    assert res["verdict"] == "UNREADABLE_SURFACES"
    assert res["coverage"]["reasoning_bank"]["error"]


def test_empty_root_is_not_conflated_with_unreadable(tmp_world):
    """The two kinds of zero must stay distinguishable.

    A MISSING root is a vacuous zero and poisons the verdict (rb-245). A root
    that EXISTS and holds nothing scanned zero and reported something true —
    treating it as vacuous would mark every sparse deployment broken and train
    readers to ignore the warning that matters.
    """
    res = mod.sweep(TOKENS, min_tokens=2)
    # .claude/rules exists in the fixture but is empty.
    assert "framework_rules" in res["empty_surfaces"]
    assert "framework_rules" not in res["unreadable_surfaces"]
    assert res["verdict"] != "UNREADABLE_SURFACES"


def test_truncation_at_the_cap_is_reported_not_silent(tmp_world):
    """A capped scan must announce itself (guard-1760).

    Measured 2026-08-01: a product-repo scan hit the 4000-file cap silently,
    reporting `4000 files` — indistinguishable from complete coverage on a
    tool whose entire job is completeness.
    """
    world, _ = tmp_world
    tree = world / "knowledge" / "tree" / "sys"
    for i in range(6):
        (tree / f"n{i}.md").write_text("WidgetWatch delimiter processed\n", encoding="utf-8")
    capped = mod.sweep(TOKENS, min_tokens=2, per_surface_limit=3)
    assert capped["coverage"]["knowledge_tree"]["truncated"] is True
    assert "knowledge_tree" in capped["truncated_surfaces"]
    # A truncated surface must change the verdict, not just a table row ().
    assert capped["verdict"] == "TRUNCATED_SURFACES"

    full = mod.sweep(TOKENS, min_tokens=2, per_surface_limit=999)
    assert full["coverage"]["knowledge_tree"]["truncated"] is False
    assert full["truncated_surfaces"] == []
    assert full["verdict"] != "TRUNCATED_SURFACES"


def test_one_file_over_the_limit_exits_nonzero(tmp_world, monkeypatch, capsys):
    """A surface one file larger than --limit makes main() exit 4 ()."""
    world, _ = tmp_world
    tree = world / "knowledge" / "tree" / "sys"
    for i in range(3):
        (tree / f"m{i}.md").write_text("quiet\n", encoding="utf-8")
    n = sum(1 for _ in tree.rglob("*.md"))
    monkeypatch.setattr(sys, "argv", ["x", "--tokens", "ZZZnotpresent,QQQabsent",
                                      "--limit", str(n - 1)])
    assert mod.main() == 4
    monkeypatch.setattr(sys, "argv", ["x", "--tokens", "ZZZnotpresent,QQQabsent",
                                      "--limit", str(n + 1000)])
    assert mod.main() == 0


def test_vendor_dirs_are_excluded(tmp_world):
    """node_modules must not consume the cap — it carries no authored claims."""
    world, _ = tmp_world
    nm = world / "knowledge" / "tree" / "sys" / "node_modules"
    nm.mkdir(parents=True)
    (nm / "junk.md").write_text("WidgetWatch delimiter processed\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    assert not any("node_modules" in h["path"] for h in res["all_hits"])


def test_mind_api_surface_finds_a_stale_daemon_comment(tmp_world):
    """: a stale claim in mind_api/src is listed under its own surface,
    and a missing mind_api root reads UNREADABLE, never a clean zero."""
    _, proj = tmp_world
    (proj / "mind_api" / "src" / "endpoints" / "w.py").write_text(
        "# WidgetWatch counts processed keys because it lacks a delimiter\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    assert res["coverage"]["mind_api"]["scanned"] == 1
    paths = [h["path"].replace("\\", "/") for h in res["asserts"] if h["surface"] == "mind_api"]
    assert any(p.endswith("endpoints/w.py") for p in paths)

    import shutil
    shutil.rmtree(proj / "mind_api")
    gone = mod.sweep(TOKENS, min_tokens=2)
    assert "mind_api" in gone["unreadable_surfaces"]
    assert gone["verdict"] == "UNREADABLE_SURFACES"


def test_coverage_is_reported_for_every_surface(tmp_world):
    """The positive control itself must exist for each surface."""
    res = mod.sweep(TOKENS, min_tokens=2)
    for name, cov in res["coverage"].items():
        assert "scanned" in cov and "unit" in cov, name


def test_world_scripts_surface_finds_a_stale_domain_script(tmp_world):
    """: a stale claim in world/scripts (py or sh, nested) is listed under its own
    surface on a DEFAULT run, and a missing world/scripts root reads UNREADABLE."""
    world, _ = tmp_world
    (world / "scripts" / "sub").mkdir()
    (world / "scripts" / "w.py").write_text(
        "# WidgetWatch counts processed keys because it lacks a delimiter\n", encoding="utf-8")
    (world / "scripts" / "sub" / "w.sh").write_text(
        "# WidgetWatch counts processed keys because it lacks a delimiter\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    assert res["coverage"]["world_scripts"]["scanned"] == 2
    paths = sorted(h["path"].replace("\\", "/") for h in res["asserts"] if h["surface"] == "world_scripts")
    assert paths == ["scripts/sub/w.sh", "scripts/w.py"]

    import shutil
    shutil.rmtree(world / "scripts")
    gone = mod.sweep(TOKENS, min_tokens=2)
    assert "world_scripts" in gone["unreadable_surfaces"]
    assert gone["verdict"] == "UNREADABLE_SURFACES"


def test_tree_index_surface_finds_a_stale_index_summary(tmp_world):
    """2026-11-30 (guard-3886): the index summaries in _tree.yaml are swept on a DEFAULT run, one unit
    per node keyed by node key (the **/*.md glob never reads the index); a summary the
    index wraps across lines still matches a multi-word token; a missing index reads
    UNREADABLE, never a clean zero."""
    world, _ = tmp_world
    index = world / "knowledge" / "tree" / "_tree.yaml"
    index.write_text(
        "nodes:\n"
        "  sys:\n"
        "    summary: WidgetWatch counts processed keys because it\n"
        "      lacks a delimiter\n"
        "  fixed:\n"
        "    summary: 'FALSIFIED: WidgetWatch does use a delimiter; processed keys are excluded.'\n"
        "  quiet:\n"
        "    summary: nothing to see here\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    assert res["coverage"]["tree_index"]["scanned"] == 3
    by_key = {h["record_id"]: h["verdict"] for h in res["all_hits"] if h["surface"] == "tree_index"}
    assert by_key == {"sys": "ASSERTS", "fixed": "ALREADY_CORRECTED"}
    assert [h["path"] for h in res["asserts"] if h["surface"] == "tree_index"] == ["_tree.yaml#sys"]
    assert "tree-update.sh --set" in mod.correction_shape("tree_index")
    # A line scan of the index would miss this token: the index wraps it across two lines.
    wrapped = mod.sweep(["because it lacks", "WidgetWatch"], min_tokens=2)
    assert [h["record_id"] for h in wrapped["asserts"] if h["surface"] == "tree_index"] == ["sys"]

    index.unlink()
    gone = mod.sweep(TOKENS, min_tokens=2)
    assert "tree_index" in gone["unreadable_surfaces"]
    assert gone["verdict"] == "UNREADABLE_SURFACES"


def test_an_index_with_no_nodes_mapping_reads_unreadable_not_clean(tmp_world):
    """2026-12-06 (rb-245): a parseable index whose nodes were empty, null, absent or a list
    scanned 0 with no error, so a sweep could end CLEAN with the surface unmeasured.
    Every real tree index carries a nodes mapping, so that read failed."""
    world, _ = tmp_world
    index = world / "knowledge" / "tree" / "_tree.yaml"
    for body in ("nodes: []\n", "nodes: {}\n", "nodes:\n", "tree:\n  sys: {}\n", "nodes: [sys]\n"):
        index.write_text(body, encoding="utf-8")
        res = mod.sweep(TOKENS, min_tokens=2)
        assert "tree_index" in res["unreadable_surfaces"], (body, res["coverage"]["tree_index"])


def _tree_verdict(world, body):
    (world / "knowledge" / "tree" / "sys" / "node.md").write_text(body, encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    hits = [h for h in res["all_hits"] if h["surface"] == "knowledge_tree"]
    assert len(hits) == 1, hits
    return hits[0]


def test_a_marker_in_a_later_merged_hit_window_reads_already_corrected(tmp_world):
    """ (the _merge_adjacent mechanism): token lines 1 and 7 merge into one region; the
    marker on line 9 sits in the SECOND line's window and outside the first's. The marker is
    searched over the span the tokens were counted over, and the hit reports that span."""
    world, _ = tmp_world
    body = ("WidgetWatch has no delimiter\n" + "filler\n" * 5
            + "WidgetWatch processed keys\nfiller\nCORRECTED: it does use one\n")
    hit = _tree_verdict(world, body)
    assert hit["verdict"] == "ALREADY_CORRECTED"
    assert hit["span_lines"] == "1-9"


def test_a_marker_beyond_the_counted_span_still_reads_asserts(tmp_world):
    """Two-way proof for the test above: the same region with the marker one window further
    away (line 12, outside the counted span 1-9) must still read ASSERTS, so the widening is
    to the counted span and not to the paragraph or the file."""
    world, _ = tmp_world
    body = ("WidgetWatch has no delimiter\n" + "filler\n" * 5
            + "WidgetWatch processed keys\n" + "filler\n" * 4 + "CORRECTED: it does use one\n")
    hit = _tree_verdict(world, body)
    assert hit["verdict"] == "ASSERTS"
    assert hit["span_lines"] == "1-9"


@pytest.mark.parametrize("ext", [".tsx", ".jsx", ".mjs", ".cjs", ".sh"])
def test_product_repo_reads_the_extensions_a_web_or_shell_claim_lives_in(tmp_world, tmp_path, ext):
    """: a claim falsified only in a .tsx/.jsx/.mjs/.cjs/.sh file was invisible to
    --product-repo while the coverage table counted the surface as scanned. The .ts control
    proves the token is findable at all; the extension case must report the same token."""
    pr = tmp_path / "product"
    (pr / "app").mkdir(parents=True)
    (pr / "app" / "control.ts").write_text("// WidgetWatch has no delimiter so processed keys count\n",
                                           encoding="utf-8")
    only = pr / "app" / f"only{ext}"
    only.write_text("// WidgetWatch has no delimiter so processed keys count\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2, product_repo=str(pr))
    paths = [h["path"] for h in res["all_hits"] if h["surface"] == "product_repo"]
    assert any(p.endswith("control.ts") for p in paths), paths
    assert any(p.endswith(f"only{ext}") for p in paths), paths


def test_product_repo_coverage_lists_the_globs_it_scanned(tmp_world, tmp_path):
    """The glob list is a hidden premise unless the coverage table prints it."""
    pr = tmp_path / "product"
    pr.mkdir()
    (pr / "a.md").write_text("quiet\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2, product_repo=str(pr))
    pats = res["coverage"]["product_repo"]["patterns"]
    assert "**/*.tsx" in pats and "**/*.sh" in pats
    assert pats == mod.PRODUCT_REPO_GLOBS


# --- Step 6 re-run comparison (--save / --baseline / --same-words) -----------

def _hit(surface, path, verdict, line=1):
    return {"surface": surface, "path": path, "verdict": verdict, "line": line}


def test_rerun_comparison_classifies_moved_residual_and_new():
    base = {"all_hits": [_hit("tree", "a.md", "ASSERTS"), _hit("tree", "b.md", "ASSERTS"),
                         _hit("rb", "rb-1", "ASSERTS"), _hit("skills", "s.md", "ASSERTS"),
                         _hit("tree", "u.md", "UNRELATED")]}
    now = {"all_hits": [_hit("tree", "a.md", "ALREADY_CORRECTED", 9),  # corrected, line moved
                        _hit("rb", "rb-1", "ASSERTS"),                 # still asserts
                        _hit("skills", "s.md", "ASSERTS", 4),          # classified same-words
                        _hit("tree", "c.md", "ASSERTS")]}              # new
    rr = mod.compare_rerun(base, now, {"skills:s.md"})
    assert {r["path"]: r["now"] for r in rr["moved"]} == {"a.md": "ALREADY_CORRECTED", "b.md": "no hit"}
    assert {r["path"]: r["same_words"] for r in rr["residual"]} == {"rb-1": False, "s.md": True}
    assert rr["new_asserts"] == [{"surface": "tree", "path": "c.md"}]
    assert rr["registered"] is False
    clean = mod.compare_rerun(base, {"all_hits": [_hit("skills", "s.md", "ASSERTS")]}, {"s.md"})
    assert clean["registered"] is True and len(clean["moved"]) == 3


def test_save_then_baseline_round_trip_sets_exit_5(tmp_world, monkeypatch, capsys, tmp_path):
    world, _ = tmp_world
    target = world / "knowledge" / "tree" / "sys" / "claim.md"
    target.write_text("WidgetWatch counts the processed delimiter keys.\n", encoding="utf-8")
    base = tmp_path / "base.json"
    argv = ["x", "--tokens", ",".join(TOKENS)]
    monkeypatch.setattr(sys, "argv", argv + ["--save", str(base)])
    mod.main()
    saved = json.loads(base.read_text(encoding="utf-8"))
    paths = [f"{h['surface']}:{h['path']}" for h in saved["asserts"]]
    mine = next(p for p in paths if p.endswith("claim.md"))
    others = tmp_path / "others.txt"  # the fixture's other ASSERTS, classified same-words
    others.write_text("\n".join(p for p in paths if p != mine) + "\n", encoding="utf-8")
    with_sw = argv + ["--baseline", str(base), "--same-words", str(others)]
    # Not corrected yet: the re-run is NOT registered and exits 5.
    monkeypatch.setattr(sys, "argv", with_sw)
    assert mod.main() == 5
    out = capsys.readouterr().out
    assert "NOT REGISTERED" in out and "STILL ASSERTS" in out and "claim.md" in out
    # Corrected in place: registered, exit 0.
    target.write_text("WidgetWatch counts the processed delimiter keys. FALSIFIED 2026-12-19: "
                      "it never did.\n", encoding="utf-8")
    assert mod.main() == 0
    assert "RE-RUN vs baseline: REGISTERED" in capsys.readouterr().out
    # Without the same-words file the fixture's other ASSERTS keep it unregistered.
    monkeypatch.setattr(sys, "argv", argv + ["--baseline", str(base)])
    assert mod.main() == 5


def test_skill_step_6_uses_the_baseline():
    skill = (Path(__file__).resolve().parents[3] / ".claude" / "skills" / "sweep-stale-claim-artifacts"
             / "SKILL.md").read_text(encoding="utf-8")
    assert "--save <scratch>/sweep-baseline.json" in skill
    assert "--baseline <scratch>/sweep-baseline.json --same-words" in skill


def test_the_program_and_each_agents_self_are_swept(tmp_world):
    """ (2026-12-19): the Program and every agent's self.md sit beside the scanned
    roots, inside none of them. A wording the owner had superseded stood in world/program.md;
    the sweep's 18 surfaces could not see it and a hand count found it. Both are read on a
    DEFAULT run: the Program as one surface (a world with no Program yet is an informative
    zero), each Self as a surface of its own, found through agents_root() like the queues."""
    world, proj = tmp_world
    quiet = mod.sweep(TOKENS, min_tokens=2)
    assert quiet["coverage"]["world_program"]["scanned"] == 0
    assert "world_program" in quiet["empty_surfaces"]
    assert not [n for n in quiet["coverage"] if n.startswith("self_agent")]

    (world / "program.md").write_text(
        "# The Program\n\nWidgetWatch counts processed keys because it lacks a delimiter.\n",
        encoding="utf-8")
    agent = proj / "proj_agents_empty" / "alpha"
    agent.mkdir()
    (agent / "self.md").write_text(
        "# Self\n\nI rely on WidgetWatch: no delimiter, so processed keys count.\n",
        encoding="utf-8")
    # A note beside the Self is not the Self: the surface reads self.md and nothing else.
    (agent / "notes.md").write_text("WidgetWatch delimiter processed\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    assert res["coverage"]["world_program"]["scanned"] == 1
    assert res["coverage"]["self_agent_alpha"]["scanned"] == 1
    found = {h["surface"]: h["path"].replace("\\", "/") for h in res["asserts"]
             if h["surface"] in ("world_program", "self_agent_alpha")}
    assert found == {"world_program": "program.md",
                     "self_agent_alpha": "proj_agents_empty/alpha/self.md"}
    for surface in found:
        assert "evolution-complete.sh" in mod.correction_shape(surface)


def test_the_excerpt_shows_the_matched_words_of_a_long_unit(tmp_world):
    """ (2026-12-19): the excerpt was the head of the unit, and the head of a long
    unit can hold none of the words that made it a hit. A 574-character index summary matched
    on a word at character 472; its 240-character excerpt showed none of the matched words and
    a reader triaging 318 candidates passed over a living copy. The excerpt is now the stretch
    that shows the most matched tokens, opening with "..." when it is not the head; a unit
    whose head shows them is unchanged."""
    world, _ = tmp_world
    lead_in = "The plan node lists every rule in order and says where each came from. " * 6
    assert len(lead_in) > 400
    long_unit = lead_in + "WidgetWatch has no delimiter, so processed keys count."
    (world / "knowledge" / "tree" / "_tree.yaml").write_text(
        "nodes:\n  long:\n    summary: " + json.dumps(long_unit) + "\n"
        "  short:\n    summary: WidgetWatch has no delimiter\n", encoding="utf-8")
    (world / "knowledge" / "tree" / "sys" / "node.md").write_text(
        "# Node\n" + long_unit + "\n", encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    by_unit = {(h["surface"], h.get("record_id")): h["excerpt"] for h in res["asserts"]
               if h["surface"] in ("tree_index", "knowledge_tree")}
    for unit in (("tree_index", "long"), ("knowledge_tree", None)):
        shown = by_unit[unit]
        assert shown.startswith("...") and len(shown) <= 240, (unit, shown)
        assert all(t.lower() in shown.lower() for t in TOKENS), (unit, shown)
    assert by_unit[("tree_index", "short")] == "WidgetWatch has no delimiter"


def test_a_store_record_shows_the_words_that_matched_it_not_only_its_title(tmp_world):
    """ (2026-12-19): a reasoning-bank entry, a guardrail and a goal showed their title
    or rule as the excerpt whatever matched, and a store hit has no line, so a reader could not see
    why it matched. Measured on the live stores, 35 of the 78 ASSERTS on these three surfaces
    showed no matched word. The excerpt is the stretch of the deciding text that shows the most
    matched tokens (opening with "..." when it is not the head); a record whose title already
    shows them keeps its title."""
    world, _ = tmp_world
    lead_in = "This record covers queue draining, retries and nightly rotation in general terms. " * 5
    assert len(lead_in) > 300
    claim = "WidgetWatch has no delimiter, so processed keys count."
    rb = [{"id": "rb-late", "title": "an unrelated heading", "content": lead_in + claim},
          {"id": "rb-title", "title": claim, "content": "a quiet body"}]
    (world / "reasoning-bank.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rb), encoding="utf-8")
    (world / "guardrails.jsonl").write_text(json.dumps(
        {"id": "guard-late", "rule": "an unrelated rule", "action_hint": lead_in + claim}),
        encoding="utf-8")
    (world / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-001", "title": "wrapper", "description": "nothing here",
        "goals": [{"id": "g-late", "title": "an unrelated goal", "description": lead_in + claim}],
    }), encoding="utf-8")
    res = mod.sweep(TOKENS, min_tokens=2)
    shown = {(h["surface"], h["record_id"]): h["excerpt"] for h in res["asserts"]
             if h["surface"] in ("reasoning_bank", "guardrails", "goals")}
    for key in (("reasoning_bank", "rb-late"), ("guardrails", "guard-late"), ("goals", "g-late")):
        text = shown[key]
        assert text.startswith("...") and len(text) <= 240, (key, text)
        assert all(t.lower() in text.lower() for t in TOKENS), (key, text)
    assert shown[("reasoning_bank", "rb-title")] == claim


# ------------------------------------------- the big stores () ----
# The board, every agent's notes, the meta store and the published pages were outside the sweep: a
# falsified claim stood in a coordination post and a plan node, and the sweep listed only the node
# (rb-102296). Every test below seeds the claim ONLY in the place under test, with tokens that no
# other fixture file carries, so a pass cannot come from another surface (the positive control the
# owning goal asks for).

UNIQ = ["Quixfoo", "blorpmetric"]
CLAIM_U = "Quixfoo counts blorpmetric keys twice."


def _post(i, text, **kw):
    row = {"id": f"msg-20261219-1200{i:02d}-alpha-{i}", "author": "alpha",
           "timestamp": f"2026-12-19T12:00:{i:02d}", "channel": "decisions", "type": "decision",
           "text": text, "reply_to": None, "tags": []}
    row.update(kw)
    return row


def _write_rows(path, rows):
    path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n",
                    encoding="utf-8")


def _surface_hits(res, surface):
    return [h for h in res["all_hits"] if h["surface"] == surface]


def _asserting_surfaces(res):
    return {h["surface"] for h in res["asserts"]}


def test_a_claim_seeded_only_in_a_board_post_is_found(tmp_world):
    """The board is read post by post. Anti-vacuity: the same text in a field the sweep does not read
    as narrative, in a reads file (receipts, never posts) and in a non-JSONL file is not reported."""
    world, _ = tmp_world
    board = world / "board"
    first = _post(1, CLAIM_U)
    _write_rows(board / "decisions.jsonl", [
        first,
        _post(2, "an unrelated status line"),
        _post(3, "quiet", author="Quixfoo blorpmetric"),
        # a directive row says it in subject and body, not in text (12 rows of the live archive)
        {"id": "dir-1", "type": "directive", "posted_at": "2026-12-19T12:00:09", "posted_by": "omni",
         "subject": "quiet subject", "body": CLAIM_U, "tags": []},
        {"id": "x-1", "type": "status"},
    ])
    _write_rows(board / "coordination-2026-12-18.jsonl", [_post(4, "quiet", channel="coordination")])
    _write_rows(board / "decisions-reads.jsonl", [{"id": "msg-r", "text": CLAIM_U}])
    _write_rows(board / "coordination-reads-archive.jsonl", [{"id": "msg-r2", "text": CLAIM_U}])
    (board / ".push-hook-probe").write_text(CLAIM_U, encoding="utf-8")

    res = mod.sweep(UNIQ, min_tokens=2)
    cov = res["coverage"]["board"]
    assert cov["unit"] == "posts" and cov["scanned"] == 6 and cov["files"] == 2
    assert cov["no_text_rows"] == 1 and cov["unparsed"] == 0
    assert cov["excluded_files"] == 3
    assert cov["excluded_names"] == [".push-hook-probe", "coordination-reads-archive.jsonl",
                                     "decisions-reads.jsonl"]
    assert (cov["earliest"], cov["latest"]) == ("2026-12-19T12:00:01", "2026-12-19T12:00:09")
    assert {h["record_id"] for h in res["asserts"] if h["surface"] == "board"} == {first["id"], "dir-1"}
    assert _asserting_surfaces(res) == {"board"}
    assert "reply" in mod.correction_shape("board") and "--reply-to" in mod.correction_shape("board")


def test_a_board_post_is_corrected_by_a_later_reply_that_names_it(tmp_world):
    """A post is immutable, so its correction is a reply. Two-way proof: the reply must name THIS post
    and carry a retraction word; a plain reply, or a retraction aimed at another post, corrects nothing."""
    world, _ = tmp_world
    post = _post(1, CLAIM_U)

    def verdict_of(*rows):
        _write_rows(world / "board" / "decisions.jsonl", [post, *rows])
        hit = [h for h in _surface_hits(mod.sweep(UNIQ, min_tokens=2), "board")
               if h["record_id"] == post["id"]]
        assert len(hit) == 1
        return hit[0]

    assert verdict_of()["verdict"] == "ASSERTS"
    fixed = verdict_of(_post(2, "CORRECTION: Quixfoo does not double count blorpmetric.", reply_to=post["id"]))
    assert fixed["verdict"] == "ALREADY_CORRECTED"
    assert "msg-20261219-120002-alpha-2" in fixed["why"]
    assert verdict_of(_post(2, "noted, thanks", reply_to=post["id"]))["verdict"] == "ASSERTS"
    assert verdict_of(_post(2, "CORRECTION: something else", reply_to="msg-elsewhere"))["verdict"] == "ASSERTS"
    assert verdict_of(_post(2, "CORRECTION: something else", reply_to=None))["verdict"] == "ASSERTS"


def test_a_long_post_is_judged_by_the_lines_around_the_claim_not_by_one_word_in_it(tmp_world):
    """A review post that says 'stale' about something else must not hide a claim it asserts; a
    correction beside the claim still counts. The marker is searched over the span the tokens were
    counted over, as on a text surface."""
    world, _ = tmp_world
    filler = "\n".join(f"line {i} of an ordinary finding" for i in range(12))
    far = f"The stale lock was cleared.\n{filler}\n{CLAIM_U}\n{filler}"
    near = f"{filler}\nCORRECTED: {CLAIM_U}\n{filler}"
    _write_rows(world / "board" / "findings.jsonl", [_post(1, far), _post(2, near)])
    got = {h["record_id"]: h["verdict"] for h in _surface_hits(mod.sweep(UNIQ, min_tokens=2), "board")}
    assert got == {_post(1, "")["id"]: "ASSERTS", _post(2, "")["id"]: "ALREADY_CORRECTED"}


def test_an_unparseable_board_line_is_read_as_text_and_counted(tmp_world):
    """guard-2179: a corrupt line must not vanish. It is read raw, counted, and flagged."""
    world, _ = tmp_world
    _write_rows(world / "board" / "general.jsonl", [_post(1, "quiet"), '{"id": "msg-bad", "text": "' + CLAIM_U])
    res = mod.sweep(UNIQ, min_tokens=2)
    assert res["coverage"]["board"]["unparsed"] == 1 and res["coverage"]["board"]["scanned"] == 2
    bad = [h for h in res["asserts"] if h["surface"] == "board"]
    assert [h["record_id"] for h in bad] == ["L2"] and bad[0]["unparsed"] is True


def test_the_board_counts_a_same_words_post_without_listing_it(tmp_world):
    """A 250,000-row store cannot list every post that only shares words with the claim: the count
    is kept (coverage and totals), the row is not."""
    world, _ = tmp_world
    _write_rows(world / "board" / "general.jsonl", [_post(1, "Quixfoo only"), _post(2, CLAIM_U)])
    res = mod.sweep(UNIQ, min_tokens=2)
    assert res["coverage"]["board"]["unrelated_unlisted"] == 1
    assert [h["verdict"] for h in _surface_hits(res, "board")] == ["ASSERTS"]
    assert res["counts"]["UNRELATED"] == 1 and res["counts"]["total_hits"] == 2


def test_a_missing_board_reads_unreadable_not_clean(tmp_world):
    import shutil
    world, _ = tmp_world
    shutil.rmtree(world / "board")
    res = mod.sweep(UNIQ, min_tokens=2)
    assert "board" in res["unreadable_surfaces"] and res["verdict"] == "UNREADABLE_SURFACES"


def _agent(proj, name, records=True):
    agent = proj / "proj_agents_empty" / name
    (agent / "experience").mkdir(parents=True)
    (agent / "journal" / "2026" / "12").mkdir(parents=True)
    if records:
        (agent / "experience.jsonl").write_text(json.dumps({"id": "exp-q", "summary": "quiet"}) + "\n",
                                                encoding="utf-8")
    return agent


def test_a_claim_seeded_only_in_an_agent_experience_note_is_found(tmp_world):
    _, proj = tmp_world
    agent = _agent(proj, "alpha")
    (agent / "experience" / "exp-1.md").write_text("# Note\n" + CLAIM_U + "\n", encoding="utf-8")
    (agent / "experience" / "sub").mkdir()
    (agent / "experience" / "sub" / "exp-2.md").write_text("quiet\n", encoding="utf-8")
    (agent / "journal" / "2026" / "12" / "2026-12-19.md").write_text("quiet\n", encoding="utf-8")
    # scratch output beside the notes, and a file beside the dirs, are not notes
    (agent / "experience" / "run.txt").write_text(CLAIM_U + "\n", encoding="utf-8")
    (agent / "COMPLETION-REPORT.md").write_text(CLAIM_U + "\n", encoding="utf-8")
    res = mod.sweep(UNIQ, min_tokens=2)
    cov = res["coverage"]["agent_notes_alpha"]
    assert cov["scanned"] == 3 and cov["unit"] == "files"
    assert [h["path"].replace("\\", "/") for h in res["asserts"]] == [
        "proj_agents_empty/alpha/experience/exp-1.md"]
    assert _asserting_surfaces(res) == {"agent_notes_alpha"}
    assert "qualify" in mod.correction_shape("agent_notes_alpha")


def test_an_agent_with_no_notes_reads_empty_not_unreadable(tmp_world):
    _, proj = tmp_world
    _agent(proj, "charlie")
    res = mod.sweep(UNIQ, min_tokens=2)
    assert "agent_notes_charlie" in res["empty_surfaces"]
    assert "agent_notes_charlie" not in res["unreadable_surfaces"]


def test_agent_records_are_swept_row_by_row_nested_fields_included(tmp_world):
    _, proj = tmp_world
    agent = _agent(proj, "alpha", records=False)
    _write_rows(agent / "experience.jsonl", [
        {"id": "exp-a", "summary": CLAIM_U},
        {"id": "exp-b", "summary": "quiet", "verbatim_anchors": [{"key": "k", "content": CLAIM_U}]},
        {"id": "exp-c", "summary": "CORRECTED: " + CLAIM_U},
        {"id": "exp-d", "summary": "quiet", "session_id": "quiet"},
    ])
    _write_rows(agent / "journal.jsonl", [
        {"journal_file": "journal/2026/12/2026-12-19.md", "date": "2026-12-19", "summary": CLAIM_U},
        {"journal_file": "journal/2026/12/2026-12-18.md", "key_events": ["quiet"]}])
    _write_rows(agent / "insights.jsonl", [{"id": "ins-1", "content": CLAIM_U, "processed": False}])
    res = mod.sweep(UNIQ, min_tokens=2)
    cov = res["coverage"]["agent_records_alpha"]
    assert cov["scanned"] == 7 and cov["files"] == 3 and cov["unit"] == "records"
    got = {h["record_id"]: h["verdict"] for h in _surface_hits(res, "agent_records_alpha")}
    assert got == {"exp-a": "ASSERTS", "exp-b": "ASSERTS", "exp-c": "ALREADY_CORRECTED",
                   "journal/2026/12/2026-12-19.md": "ASSERTS", "ins-1": "ASSERTS"}
    assert _asserting_surfaces(res) == {"agent_records_alpha"}
    assert "NEVER pop/remove" in mod.correction_shape("agent_records_alpha")


def test_meta_files_and_logs_are_swept_and_the_firing_telemetry_is_named_as_excluded(tmp_world):
    world, _ = tmp_world
    meta = world.parent / "meta"
    (meta / "sub").mkdir()
    (meta / ".history").mkdir()
    (meta / "skill-gaps.yaml").write_text("gaps:\n  - note: " + CLAIM_U + "\n", encoding="utf-8")
    (meta / "sub" / "notes.md").write_text("quiet\n", encoding="utf-8")
    (meta / ".history" / "old.yaml").write_text(CLAIM_U + "\n", encoding="utf-8")
    (meta / "audit.yaml.race-test-backup.123").write_text(CLAIM_U + "\n", encoding="utf-8")
    _write_rows(meta / "meta-log.jsonl", [{"signal": "s", "detail": CLAIM_U}, {"signal": "quiet"}])
    _write_rows(meta / "gate-firings-2026-12-19.jsonl", [{"override_reason": CLAIM_U}])
    res = mod.sweep(UNIQ, min_tokens=2)
    assert res["coverage"]["meta_files"]["scanned"] == 2
    assert [h["path"] for h in res["asserts"] if h["surface"] == "meta_files"] == ["skill-gaps.yaml"]
    logs = res["coverage"]["meta_logs"]
    assert logs["scanned"] == 2 and logs["unit"] == "records"
    assert logs["excluded_files"] == 1 and logs["excluded_names"] == ["gate-firings-2026-12-19.jsonl"]
    assert [(h["path"], h["line"]) for h in res["asserts"] if h["surface"] == "meta_logs"] == [
        ("meta-log.jsonl#L1", 1)]
    assert _asserting_surfaces(res) == {"meta_files", "meta_logs"}


def test_a_missing_meta_store_reads_unreadable_not_clean(tmp_world):
    import shutil
    world, _ = tmp_world
    shutil.rmtree(world.parent / "meta")
    res = mod.sweep(UNIQ, min_tokens=2)
    assert {"meta_files", "meta_logs"} <= set(res["unreadable_surfaces"])
    assert res["verdict"] == "UNREADABLE_SURFACES"


def test_published_pages_are_opt_in_and_the_run_says_when_they_were_not_scanned(tmp_world, tmp_path):
    """rb-100889: the sweep cannot list an account's published pages, so they are scanned from a
    directory the caller saved them into, and a run without it says so instead of reading as clean."""
    res = mod.sweep(UNIQ, min_tokens=2)
    assert "published_pages" not in res["coverage"]
    assert [n["surface"] for n in res["not_scanned_surfaces"]] == [
        "published_pages", "product_repo", "commit_messages", "pr_bodies"]
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "email-your-agent.html").write_text("<p>" + CLAIM_U + "</p>\n", encoding="utf-8")
    (pages / "plan.md").write_text("quiet\n", encoding="utf-8")
    res = mod.sweep(UNIQ, min_tokens=2, pages_dir=str(pages))
    assert res["coverage"]["published_pages"]["scanned"] == 2
    assert [h["path"] for h in res["asserts"]] == ["email-your-agent.html"]
    assert [n["surface"] for n in res["not_scanned_surfaces"]] == ["product_repo", "commit_messages", "pr_bodies"]
    assert "republish" in mod.correction_shape("published_pages")
    gone = mod.sweep(UNIQ, min_tokens=2, pages_dir=str(tmp_path / "nope"))
    assert "published_pages" in gone["unreadable_surfaces"]


def test_the_cli_names_what_it_did_not_scan_and_takes_a_pages_dir(tmp_world, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "--tokens", "Quixfoo,blorpmetric"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "NOT SCANNED this run" in out and "--pages-dir" in out and "--product-repo" in out
    assert "board" in out and "meta_logs" in out
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "a.html").write_text(CLAIM_U + "\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["x", "--tokens", "Quixfoo,blorpmetric", "--pages-dir", str(pages),
                                      "--output", "json"])
    assert mod.main() == 0
    res = json.loads(capsys.readouterr().out)
    assert res["coverage"]["published_pages"]["scanned"] == 1
    assert [n["surface"] for n in res["not_scanned_surfaces"]] == ["product_repo", "commit_messages", "pr_bodies"]


def test_core_config_subdirectories_other_than_conventions_are_swept(tmp_world):
    """core/config/rationale and the mode and handler dirs are authored prose that no surface read;
    conventions/ already has its own surface and is not read twice. The top-level .jsonl and .json
    files of core/config are read by the framework_config surface (a glob list is a hidden premise)."""
    _, proj = tmp_world
    cfg = proj / "core" / "config"
    for sub in ("rationale", "modes"):
        (cfg / sub).mkdir()
    (cfg / "rationale" / "why.md").write_text(CLAIM_U + "\n", encoding="utf-8")
    (cfg / "modes" / "m.yaml").write_text("rule: " + CLAIM_U + "\n", encoding="utf-8")
    (cfg / "conventions" / "c.md").write_text(CLAIM_U + "\n", encoding="utf-8")
    (cfg / "checks.jsonl").write_text(json.dumps({"k": "check", "raw": CLAIM_U}) + "\n", encoding="utf-8")
    (cfg / "registry.json").write_text(json.dumps({"purpose": CLAIM_U}), encoding="utf-8")
    res = mod.sweep(UNIQ, min_tokens=2)
    assert res["coverage"]["framework_config_dirs"]["scanned"] == 2
    by_surface = {}
    for h in res["asserts"]:
        by_surface.setdefault(h["surface"], []).append(h["path"].replace("\\", "/"))
    assert {k: sorted(v) for k, v in by_surface.items()} == {
        "framework_config_dirs": ["core/config/modes/m.yaml", "core/config/rationale/why.md"],
        "core_conventions": ["core/config/conventions/c.md"],
        "framework_config": ["core/config/checks.jsonl", "core/config/registry.json"],
    }


def _tree_hits(world, body, tokens, min_tokens=1):
    (world / "knowledge" / "tree" / "sys" / "node.md").write_text(body, encoding="utf-8")
    res = mod.sweep(tokens, min_tokens=min_tokens)
    return [h for h in res["all_hits"] if h["surface"] == "knowledge_tree"]


@pytest.mark.parametrize("body", [
    "# Node\nfiller\n# a count of pending/in-progress across the\n# same 29 active things\nfiller\n",
    "# Node\nfiller\n> a count of pending/in-progress across the\n> same 29 active things\nfiller\n",
    "# Node\nfiller\na count of pending/in-progress across the\nsame 29 active things\nfiller\n",
    "# Node\nfiller\n// a count of pending/in-progress across the\n   // same 29 active things\nfiller\n",
])
def test_a_multiword_token_wrapped_across_lines_still_anchors(tmp_world, body):
    """A comment, a quote or plain prose that wraps a phrase leaves the line-by-line scan blind to it
    (measured on a strategic-scan skill whose comment block wraps a count and its noun across two
    lines). The hit sits on the line where the phrase STARTS."""
    world, _ = tmp_world
    hits = _tree_hits(world, body, ["across the same 29 active"])
    assert len(hits) == 1 and hits[0]["line"] == 3, hits
    assert hits[0]["matched_tokens"] == ["across the same 29 active"]


def test_a_wrapped_token_is_not_invented_from_words_that_are_not_adjacent(tmp_world):
    world, _ = tmp_world
    body = "# Node\nacross the\nsomething else entirely\nsame 29 active things\n"
    assert _tree_hits(world, body, ["across the same 29 active"]) == []
    assert _tree_hits(world, "# Node\nacross the same 29 active things\n", ["across the same 29 active"])


def test_a_root_under_a_directory_named_like_a_vendor_dir_is_still_scanned(tmp_path):
    """Measured 2026-12-19: a surface whose root sat under .../build/... scanned 0 files with no error
    (the vendor check read the whole absolute path), so it read as an empty surface. Vendor and history
    dirs are judged below the root only."""
    root = tmp_path / "build" / "out" / "meta"
    (root / "node_modules").mkdir(parents=True)
    (root / ".history").mkdir()
    (root / "sub").mkdir()
    for rel in ("a.md", "sub/b.md", "node_modules/c.md", ".history/d.md"):
        (root / rel).write_text("x\n", encoding="utf-8")
    files, _ = mod._iter_text_files(root, ["**/*.md"])
    assert sorted(p.relative_to(root).as_posix() for p in files) == ["a.md", "sub/b.md"]


# ------------------------------------------------------- the registry ----
# : a claim outside every row used to read CLEAN. Three proofs: every row has a claim seeded
# ONLY in its own place and found ONLY there; every child of a censused root is read, excluded by name or
# flagged; and the real code tree has no unnamed child.

# Hand-written from where the sweep promises to look, NOT derived from mod.REGISTRY (guard-1638: an
# expectation built from the thing under test proves nothing). surface name -> (root, path, how to write).
CANARIES = {
    "knowledge_tree": ("world", "knowledge/tree/sys/canary.md", "text"),
    "tree_index": ("world", "knowledge/tree/_tree.yaml", "index"),
    "world_knowledge": ("world", "knowledge/patterns/canary.yaml", "text"),
    "world_conventions": ("world", "conventions/sub/canary.yaml", "text"),
    "core_conventions": ("project", "core/config/conventions/canary.md", "text"),
    "framework_config": ("project", "core/config/canary.yaml", "text"),
    "framework_config_dirs": ("project", "core/config/rationale/canary.md", "text"),
    "framework_rules": ("project", ".claude/rules/canary.md", "text"),
    "skills": ("project", ".claude/skills/canary/SKILL.md", "text"),
    "framework_scripts": ("project", "core/scripts/canary.py", "text"),
    "framework_script_dirs": ("project", "core/scripts/tests/test_canary.py", "text"),
    "core_tests": ("project", "core/tests/gates/test_canary.py", "text"),
    "mind_api": ("project", "mind_api/src/endpoints/canary.py", "text"),
    "world_scripts": ("world", "scripts/canary.sh", "text"),
    "world_program": ("world", "program.md", "text"),
    "world_files": ("world", "forged-skills.yaml", "text"),
    "world_docs": ("world", "docs/canary.md", "text"),
    "world_config": ("world", "config/canary.yaml", "text"),
    "world_readings": ("world", "readings/canary.md", "text"),
    "world_team_state": ("world", "team-state/agents/alpha.yaml", "text"),
    "world_tests": ("world", "tests/fixtures/canary.json", "text"),
    "board": ("world", "board/canary.jsonl", "post"),
    "reasoning_bank": ("world", "reasoning-bank.jsonl", "rb"),
    "guardrails": ("world", "guardrails.jsonl", "guard"),
    "goals": ("world", "aspirations.jsonl", "aspiration"),
    "hypotheses": ("world", "pipeline.jsonl", "row"),
    "pattern_signatures": ("world", "pattern-signatures.jsonl", "row"),
    "world_records": ("world", "journal.jsonl", "row"),
    "evolution_streams": ("world", "self-evolution.jsonl", "row"),
    "goals_agent_{agent}": ("agent", "aspirations.jsonl", "aspiration"),
    "self_agent_{agent}": ("agent", "self.md", "text"),
    "agent_notes_{agent}": ("agent", "experience/canary.md", "text"),
    "agent_records_{agent}": ("agent", "insights.jsonl", "row"),
    "agent_files_{agent}": ("agent", "session/handoff.yaml", "text"),
    "meta_files": ("meta", "skill-gaps.yaml", "text"),
    "meta_logs": ("meta", "reflection-log.jsonl", "row"),
    "published_pages": ("pages", "canary.html", "text"),
    "product_repo": ("product", "src/canary.lua", "text"),
}


def _payload(kind, claim):
    if kind == "text":
        return claim + "\n"
    if kind == "index":
        return "nodes:\n  canary:\n    summary: " + claim + "\n"
    if kind == "post":
        return json.dumps(_post(1, claim)) + "\n"
    record = {"rb": {"id": "rb-canary", "title": "quiet", "content": claim},
              "guard": {"id": "guard-canary", "rule": claim},
              "aspiration": {"id": "asp-canary", "title": "quiet",
                             "goals": [{"id": "g-canary", "title": "quiet", "description": claim}]},
              "row": {"id": "row-canary", "summary": claim}}[kind]
    return json.dumps(record) + "\n"


def _seed_and_sweep(tmp_world, tmp_path, name):
    world, proj = tmp_world
    root, rel, kind = CANARIES[name]
    bases = {"world": world, "project": proj, "meta": world.parent / "meta",
             "pages": tmp_path / "pages", "product": tmp_path / "product"}
    base = _agent(proj, "alpha") if root == "agent" else bases[root]
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_payload(kind, CLAIM_U), encoding="utf-8")
    return mod.sweep(UNIQ, min_tokens=2,
                     pages_dir=str(bases["pages"]) if root == "pages" else None,
                     product_repo=str(bases["product"]) if root == "product" else None)


def test_every_registry_row_has_a_canary_and_every_canary_a_row():
    assert sorted(r.name for r in mod.REGISTRY) == sorted(CANARIES)


@pytest.mark.parametrize("name", sorted(CANARIES))
def test_a_claim_seeded_only_in_one_surface_is_found_there_and_nowhere_else(tmp_world, tmp_path, name):
    """The positive control of each row, and the self-test of the registry: delete the row and its claim is
    no longer found. The world docs file, forged-skills.yaml and a core/scripts test file are three of
    the rows (the places a claim stood that the earlier surface list could not read)."""
    res = _seed_and_sweep(tmp_world, tmp_path, name)
    surface = name.replace("{agent}", "alpha")
    hits = [h for h in res["all_hits"] if h["verdict"] in ("ASSERTS", "EVIDENCE")]
    assert {h["surface"] for h in hits} == {surface}
    assert {h["verdict"] for h in hits} == {"EVIDENCE" if name == "evolution_streams" else "ASSERTS"}
    assert res["unregistered_children"] == [], res["unregistered_children"]


def test_a_child_no_row_reads_and_no_rule_names_is_flagged_and_the_run_is_never_clean(tmp_world):
    world, proj = tmp_world
    meta = world.parent / "meta"
    agent = _agent(proj, "alpha")
    for path in (world / "newstore.dat", world / "newdir" / "a.bin", world / "newdir" / "b.bin",
                 meta / "newthing.bin", agent / "scratch.dat", proj / "core" / "scripts" / "blobs" / "b.bin"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(CLAIM_U + "\n", encoding="utf-8")
    res = mod.sweep(UNIQ, min_tokens=2)
    assert sorted(res["unregistered_children"]) == [
        "core/scripts/blobs/", "meta/newthing.bin", "proj_agents_empty/alpha/scratch.dat",
        "world/newdir/", "world/newstore.dat"]
    assert res["asserts"] == [] and res["verdict"] == "UNREGISTERED_STORES"
    newdir = [e for e in res["not_scanned_surfaces"] if e["surface"] == "world/newdir/"][0]
    assert (newdir["status"], newdir["files"], newdir["of"]) == ("UNREGISTERED", 2, 2)


def test_an_unread_child_is_listed_with_its_file_count_and_the_reason(tmp_world, monkeypatch, capsys):
    """Excluded and partly read children are named with what they hold, in the JSON and in the text. The
    verdict stays CLEAN: an exclusion is a decision, only an unnamed child is a gap."""
    world, _ = tmp_world
    for rel in ("audit-reports/run1/a.md", "audit-reports/run2/b.md", "knowledge/archive/old.md",
                "gate-metrics.jsonl", "changelog.jsonl"):
        path = world / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(CLAIM_U + "\n", encoding="utf-8")
    res = mod.sweep(UNIQ, min_tokens=2)
    by = {e["surface"]: e for e in res["not_scanned_surfaces"] if "status" in e}
    audit = by["world/audit-reports/"]
    assert (audit["status"], audit["files"], audit["of"]) == ("excluded", 2, 2)
    assert "evidence folders" in audit["reason"]
    knowledge = by["world/knowledge/"]
    assert (knowledge["status"], knowledge["files"], knowledge["of"]) == ("partly_read", 1, 3)
    assert by["world/gate-metrics.jsonl"]["status"] == "excluded"
    assert by["world/changelog.jsonl"]["status"] == "excluded"
    assert res["unregistered_children"] == [] and res["verdict"] == "CLEAN"

    monkeypatch.setattr(sys, "argv", ["x", "--tokens", "Quixfoo,blorpmetric"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "world/audit-reports/ (2)" in out and "world/gate-metrics.jsonl (1)" in out
    assert "partly read: world/knowledge/ 1 of 3 files unread" in out
    assert "UNREGISTERED:" not in out


def test_the_text_report_names_an_unregistered_child(tmp_world, monkeypatch, capsys):
    world, _ = tmp_world
    (world / "newstore.dat").write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["x", "--tokens", "Quixfoo,blorpmetric"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "VERDICT: UNREGISTERED_STORES" in out
    assert "UNREGISTERED: world/newstore.dat 1 file(s)" in out


def test_a_hit_in_an_append_only_history_stream_is_evidence_not_a_work_item(tmp_world, monkeypatch, capsys):
    """An evolution stream records what was believed. A hit there must not become a correction to make,
    or Step 4 would ask for an edit to a row nothing may edit and Step 6 would never register."""
    world, _ = tmp_world
    _write_rows(world / "self-evolution.jsonl", [{"id": "se-1", "rationale": CLAIM_U}])
    res = mod.sweep(UNIQ, min_tokens=2)
    hits = _surface_hits(res, "evolution_streams")
    assert [h["verdict"] for h in hits] == ["EVIDENCE"]
    assert res["asserts"] == [] and res["counts"]["EVIDENCE"] == 1 and res["verdict"] == "CLEAN"
    assert res["coverage"]["evolution_streams"]["evidence"] is True
    assert "append-only" in hits[0]["correction_shape"]
    assert mod.compare_rerun(res, res) == {"moved": [], "residual": [], "new_asserts": [], "registered": True}
    monkeypatch.setattr(sys, "argv", ["x", "--tokens", "Quixfoo,blorpmetric"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "history: hits are EVIDENCE" in out and "--- EVIDENCE (1;" in out


def test_commit_messages_and_pr_bodies_are_named_with_the_commands_that_read_them(tmp_world):
    res = mod.sweep(["Quixfoo", "two words"], min_tokens=1)
    how = {n["surface"]: n["how"] for n in res["not_scanned_surfaces"] if "how" in n}
    assert how["commit_messages"].startswith(
        "git log --all -i -F --grep=Quixfoo --grep='two words' --format='%h %as %s'")
    assert "gh pr list --state all --search" in how["pr_bodies"] and "in:body" in how["pr_bodies"]


def test_every_child_of_the_real_code_dirs_is_read_or_excluded_by_name():
    """The ratchet. A new directory or file type under core/scripts or core/tests needs a registry row or
    a named exclusion. The tests, gates, checks and audit helpers are read, never excluded."""
    root = Path(mod.__file__).resolve().parents[2]
    roots = [(label, label, root / label) for label in ("core/scripts", "core/tests")]
    entries = mod.census(roots, mod._planned_files({"project": root}))
    assert [e["surface"] for e in entries if e["status"] == "UNREGISTERED"] == []
    excluded = {e["surface"] for e in entries if e["status"] == "excluded"}
    assert not excluded & {"core/scripts/tests/", "core/scripts/gates/", "core/scripts/checks/",
                           "core/scripts/audit_helpers/", "core/tests/gates/"}


@pytest.mark.parametrize("ext", [".cjs", ".js", ".mjs", ".ps1", ".lua", ".json", ".yml"])
def test_domain_scripts_and_their_data_are_read(tmp_world, ext):
    """The domain keeps PowerShell, Lua and Node beside the Python: a claim in one of their comments, or
    in a data file a script reads, stood outside the earlier world_scripts globs."""
    world, _ = tmp_world
    (world / "scripts" / ("canary" + ext)).write_text(CLAIM_U + "\n", encoding="utf-8")
    res = mod.sweep(UNIQ, min_tokens=2)
    assert _asserting_surfaces(res) == {"world_scripts"}

