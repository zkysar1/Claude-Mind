"""Tests for the knowledge-model census ().

Every metric gets a planted positive case, and the unreadable paths are pinned to a
non-zero exit so a store that cannot be read never comes back as a zero.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import knowledge_model_census as kmc  # noqa: E402


def _nodes():
    return {
        "domain-a": {"capability_level": "EXPLOIT", "confidence": None, "parent": None,
                     "children": ["a-unmeasured", "a-seed"], "retrieval_count": 30, "summary": "first domain"},
        "a-unmeasured": {"capability_level": "CALIBRATE", "parent": "domain-a", "children": [],
                         "retrieval_count": 3, "summary": "a leaf nobody measured"},
        "a-seed": {"capability_level": "CALIBRATE", "confidence": 0.55, "parent": "domain-a",
                   "children": [], "summary": "a leaf at the creation pair"},
        "domain-b": {"capability_level": "EXPLORE", "confidence": 0.30, "parent": None,
                     "children": ["b-hub", "measured"], "summary": "second domain"},
        "b-hub": {"capability_level": "EXPLOIT", "confidence": None, "parent": "domain-b",
                  "children": ["b-kid1", "b-kid2"], "summary": "a hub whose children are unmeasured"},
        "b-kid1": {"capability_level": "EXPLOIT", "confidence": None, "parent": "b-hub", "children": [],
                   "sample_size": 4, "accuracy": 0.5, "summary": "kid one"},
        "b-kid2": {"capability_level": None, "confidence": None, "parent": "b-hub", "children": [],
                   "sample_size": 12, "summary": "kid two"},
        "measured": {"capability_level": "MASTER", "confidence": 0.9, "parent": "domain-b", "children": [],
                     "sample_size": 25, "provenance": "DIRECT", "summary": "a measured leaf"},
    }


def test_level_stats_counts_levels_without_confidence():
    out = kmc.level_stats(_nodes())
    assert out["nodes"] == 8
    assert out["with_level"] == 7
    assert out["with_confidence"] == 3
    assert out["level_without_confidence"] == 4
    assert out["level_without_confidence_by_level"] == {"EXPLOIT": 3, "CALIBRATE": 1}
    assert out["level_without_confidence_by_domain"] == {"domain-a": 2, "domain-b": 2}
    assert out["level_without_confidence_leaves"] == 2
    assert out["level_without_confidence_interior"] == 2
    assert out["interior_whose_children_all_lack_confidence"] == 1
    assert out["level_without_confidence_retrieved_20_plus"] == 1


def test_level_stats_counts_creation_pairs_and_sample_sizes():
    out = kmc.level_stats(_nodes())
    assert out["creation_pairs"] == {"EXPLORE@0.30": 1, "CALIBRATE@0.55": 1}
    assert out["nodes_with_sample_size"] == 3
    hist = out["sample_size_histogram"]
    assert hist["3-4"] == 1 and hist["10-19"] == 1 and hist["20+"] == 1
    assert sum(hist.values()) == 3


def test_a_measured_node_at_a_seed_value_but_another_level_is_not_a_creation_pair():
    nodes = {"n": {"capability_level": "EXPLOIT", "confidence": 0.55, "children": []}}
    assert kmc.level_stats(nodes)["creation_pairs"] == {"EXPLORE@0.30": 0, "CALIBRATE@0.55": 0}


def test_level_stats_names_the_domain_below_a_single_shared_root():
    nodes = {
        "root": {"capability_level": None, "parent": None, "children": ["dom-x", "dom-y"]},
        "dom-x": {"capability_level": "EXPLOIT", "confidence": None, "parent": "root", "children": ["x-leaf"]},
        "x-leaf": {"capability_level": "CALIBRATE", "confidence": None, "parent": "dom-x", "children": []},
        "dom-y": {"capability_level": "EXPLORE", "confidence": 0.30, "parent": "root", "children": ["y-leaf"]},
        "y-leaf": {"capability_level": "EXPLOIT", "confidence": None, "parent": "dom-y", "children": []},
    }
    out = kmc.level_stats(nodes)
    assert out["level_without_confidence_by_domain"] == {"dom-x": 2, "dom-y": 1}


def test_emitter_stats_splits_emitted_from_computed_and_absent_from_null():
    src = 'out = {"confidence": node.get("confidence", 0)}\ny = (node.get("confidence") or 0) * w\n'
    out = kmc.emitter_stats({"a.py": src}, 5, 2)
    assert out["emitted_as_zero_sites"] == ["a.py:1"]
    assert out["computed_as_zero_sites"] == ["a.py:2"]
    assert out["reads_of_the_confidence_key"] == 2
    assert (out["nodes_without_confidence"], out["nodes_with_null_confidence"]) == (7, 2)
    assert out["nodes_retrieval_prints_as_zero"] == 5  # a default of 0 leaves an explicit null as null
    assert "comments and strings" in out["scope"]


def test_emitter_stats_counts_null_nodes_too_when_the_emitted_read_ends_in_or_zero():
    out = kmc.emitter_stats({"a.py": 'out = {"confidence": node.get("confidence") or 0}\n'}, 5, 2)
    assert out["emitted_as_zero_sites"] == ["a.py:1"]
    assert out["nodes_retrieval_prints_as_zero"] == 7


def test_emitter_stats_reads_zero_once_the_emitted_site_is_gone():
    out = kmc.emitter_stats({"a.py": 'out = {"confidence": node.get("confidence")}\n'}, 5, 2)
    assert out["emitted_as_zero_sites"] == []
    assert out["nodes_retrieval_prints_as_zero"] == 0
    assert out["reads_of_the_confidence_key"] == 1  # the control: the file was read


def test_emitter_sites_lists_each_site_by_file_and_line():
    sources = {"b.py": 'q = {"confidence": n.get("confidence", 0.0)}\n',
               "a.py": 'x = {"confidence": node.get("confidence", 0)}\ny = (node.get("confidence") or 0) * w\nz = 1\n'}
    assert kmc.emitter_sites(sources) == (["a.py:1", "b.py:1"], ["a.py:2"], 3)


def test_emitter_sites_tell_an_emitted_read_from_a_computed_one_in_parsed_code():
    src = "\n".join([
        'out = {"confidence": node.get("confidence", 0)}',              # 1 emitted: a dict value under the key
        'row["confidence"] = round(node.get("confidence") or 0.0, 2)',   # 2 emitted: stored under the key, wrapped
        'emit(confidence=node.get("confidence", 0.0))',                  # 3 emitted: a keyword of that name
        'score += (node.get("confidence") or 0) * weight',               # 4 computed with
        'local = node.get("confidence", 0)',                             # 5 computed with: a local name
        'kept = node.get("confidence")',                                 # 6 a read that keeps the unknown
        'half = node.get("confidence") or 0.5',                          # 7 the fallback is not zero
        '# old = {"confidence": node.get("confidence", 0)}',             # 8 a comment is not code
        'text = \'{"confidence": node.get("confidence", 0)}\'',          # 9 a string is not code
        'wide = node.get(',                                              # 10 computed with, split over lines
        '    "confidence",',
        '    0,',
        ')',
        'first = row["confidence"]',                                     # 14 a subscript read
        'other = {"weight": node.get("confidence", 0)}',                 # 15 computed with: another key
    ]) + "\n"
    assert kmc.emitter_sites({"a.py": src}) == (
        ["a.py:1", "a.py:2", "a.py:3"], ["a.py:4", "a.py:5", "a.py:10", "a.py:15"], 10)


def test_emitter_sites_refuse_a_source_that_does_not_parse():
    with pytest.raises(kmc.Unreadable, match="a.py"):
        kmc.emitter_sites({"a.py": "def broken(:\n"})


def test_read_emitter_sources_reads_both_files_and_refuses_a_missing_one(tmp_path):
    with pytest.raises(kmc.Unreadable):
        kmc.read_emitter_sources(tmp_path)
    for rel in kmc.EMITTER_FILES:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# %s\n" % rel, encoding="utf-8")
    assert kmc.read_emitter_sources(tmp_path) == {rel: "# %s\n" % rel for rel in kmc.EMITTER_FILES}


def _label_rows():
    return [
        {"category": "domain-a", "status": "active"},
        {"category": "domain-a", "status": "active"},
        {"category": "Domain A", "status": "active"},
        {"category": "loose-label", "status": "active"},
        {"category": None, "status": "active"},
        {"category": "retired-label", "status": "retired"},
        {"category": "a-seed"},
    ]


def test_label_stats_separates_node_keys_from_free_text():
    out = kmc.label_stats(_label_rows(), _nodes().keys())
    assert out["records"] == 7
    assert out["records_counted"] == 6
    assert out["records_without_label"] == 1
    assert out["distinct_labels"] == 4
    assert out["labels_used_once"] == 3
    assert (out["top_label"], out["top_label_records"], out["top_label_share"]) == ("domain-a", 2, 0.4)
    assert out["labels_that_are_node_keys"] == 2
    assert out["records_under_node_key_labels"] == 3
    assert out["labels_that_are_not_node_keys"] == 2
    assert out["labels_matching_a_node_key_after_normalising"] == 1
    assert {row["label"] for row in out["largest_labels_that_are_not_node_keys"]} == {"Domain A", "loose-label"}


def test_label_stats_counts_every_status_when_asked():
    out = kmc.label_stats(_label_rows(), _nodes().keys(), active_only=False)
    assert out["records_counted"] == 7
    assert out["distinct_labels"] == 5


def test_registry_stats_counts_labels_their_records_and_the_categories_they_name():
    rows = [{"id": "cat-00000001", "label": "domain-a"}, {"id": "cat-00000002", "label": "unused"}]
    labels = kmc.label_counts(_label_rows(), active_only=True)
    out = kmc.registry_stats(labels, kmc.registry.Index(rows))
    # "domain-a" files two records and "Domain A" one; both name the first category
    assert out == {"labels_with_a_category": 2, "records_with_a_category": 3, "distinct_categories": 1}


def test_reach_stats_counts_children_the_matcher_misses():
    matches = {"domain-a": ["domain-a", "a-seed"], "domain-b": ["domain-b", "b-hub", "measured"], "b-hub": []}
    out = kmc.reach_stats(_nodes(), lambda key: matches.get(key, []))
    assert out["parents"] == 3
    assert out["parents_matching_their_own_key"] == 2
    assert out["children"] == 6
    assert out["children_reachable"] == 3
    assert out["children_unreachable"] == 3
    assert out["unreachable_share"] == 0.5


def test_reach_stats_with_the_engine_matcher_matches_every_parent_to_itself():
    import tree_match  # the engine's own matcher: the control is that it runs on these inputs
    nodes = _nodes()
    concept_index = tree_match.build_concept_index(nodes)

    def match_fn(key):
        matched, _keys, _channels = tree_match._match_nodes(key, nodes, {}, concept_index)
        return [k for k, _node in matched]

    out = kmc.reach_stats(nodes, match_fn)
    assert out["parents"] == 3
    assert out["parents_matching_their_own_key"] == 3
    assert out["children"] == 6


def _planted_cosines():
    """What a planted embedding channel answers for each parent key of _nodes()."""
    return {
        "domain-a": {"domain-a": 0.61, "a-unmeasured": 0.40, "a-seed": 0.10},
        "domain-b": {"domain-b": 0.50, "b-hub": 0.33, "measured": 0.05},
        "b-hub": {"b-hub": 0.20, "b-kid1": 0.32},  # b-kid1 sits exactly at the floor; b-kid2 has no entry
    }


def test_reach_stats_adds_the_nodes_the_embedding_channel_puts_at_or_above_the_floor():
    matches = {"domain-a": ["domain-a", "a-seed"], "domain-b": ["domain-b", "b-hub", "measured"], "b-hub": []}
    cosines = _planted_cosines()
    out = kmc.reach_stats(_nodes(), lambda key: matches.get(key, []), lambda key: cosines[key], 0.32)
    assert out["children_unreachable"] == 3  # the channel does not change the lexical count
    own = sum(1 for key in ("domain-a", "domain-b", "b-hub") if key in cosines[key])
    assert out["embedding"] == {
        "available": True,
        "cosine_floor": 0.32,
        "parents_scored": 3,
        "parents_with_an_index_entry": own,
        "parents_at_or_above_the_floor_for_their_own_key": 2,
        "children_with_an_index_entry": 5,
        "children_reachable_by_embedding_only": 2,
        "children_unreachable": 1,
        "unreachable_share": round(1 / 6, 4),
    }


def test_reach_stats_tells_a_parent_below_the_floor_from_one_the_index_does_not_hold():
    cosines = {"domain-a": {"domain-a": 0.9, "a-seed": 0.1},  # its own key, above the floor
               "domain-b": {"domain-b": 0.1, "b-hub": 0.5},   # its own key, below the floor
               "b-hub": {"b-kid1": 0.4}}                      # no entry for its own key
    embedding = kmc.reach_stats(_nodes(), lambda key: [], lambda key: cosines[key], 0.32)["embedding"]
    assert embedding["parents_scored"] == 3
    assert embedding["parents_with_an_index_entry"] == 2
    assert embedding["parents_at_or_above_the_floor_for_their_own_key"] == 1


def test_reach_stats_counts_a_child_key_that_names_no_node_apart():
    nodes = _nodes()
    nodes["domain-a"]["children"] = ["a-unmeasured", "a-seed", "gone-node"]
    nodes["a-seed"]["children"] = ["also-gone"]  # still a leaf: its only child names no node
    out = kmc.reach_stats(nodes, lambda key: [key])
    assert (out["parents"], out["children"]) == (3, 6)
    assert out["children_named_but_absent"] == 2


def test_reach_stats_prints_no_embedding_counts_when_the_channel_answered_for_some_parents_only():
    cosines = _planted_cosines()
    out = kmc.reach_stats(_nodes(), lambda key: [key],
                          lambda key: cosines[key] if key == "domain-a" else None, 0.32)
    assert out["embedding"] == {"available": False,
                                "reason": "the embedding channel answered for 1 of 3 parents"}
    assert out["children_unreachable"] == 6  # the lexical counts still stand


def test_reach_stats_without_a_channel_prints_no_embedding_block():
    assert "embedding" not in kmc.reach_stats(_nodes(), lambda key: [key])


def test_tree_embedding_floor_follows_the_fallback_chain():
    assert kmc.tree_embedding_floor({"embedding_tree_min_cosine": 0.32, "embedding_min_cosine": 0.4}) == 0.32
    assert kmc.tree_embedding_floor({"embedding_min_cosine": 0.4}) == 0.4
    assert kmc.tree_embedding_floor({}) == 0.35
    assert kmc.tree_embedding_floor({"embedding_tree_min_cosine": "high"}) == 0.35
    assert kmc.tree_embedding_floor({"embedding_tree_min_cosine": None}) == 0.35


def test_retrieval_still_reads_its_tree_floor_the_way_the_census_copies_it():
    """tree_embedding_floor repeats an expression retrieval writes inline. A failure here means retrieval
    changed how it reads the floor: change tree_embedding_floor with it, or reach is counted at a floor
    retrieval no longer uses."""
    source = "".join((SCRIPTS / "retrieve.py").read_text(encoding="utf-8").split())
    assert 'get("embedding_tree_min_cosine",_cfg.get("embedding_min_cosine",0.35))' in source


def test_embedding_silence_says_the_flag_is_off(monkeypatch):
    import retrieve  # the engine itself: setattr on a name it does not have would fail, which pins the names
    monkeypatch.setattr(retrieve, "_load_retrieval_config", lambda: {"embedding_tree_channel_enabled": False})
    assert callable(retrieve._freeze_on_model_drift)
    assert retrieve._tree_embedding_scores(["domain-a"], _nodes()) == {}
    assert kmc.embedding_silence(retrieve) == "embedding_tree_channel_enabled is off"


def test_embedding_silence_never_raises():
    class Broken:
        def _load_retrieval_config(self):
            raise RuntimeError("config unreadable")

    assert kmc.embedding_silence(Broken()) == "no scores, and the reason could not be read (RuntimeError)"


def test_reach_section_asks_the_engine_channel_once_per_parent_at_the_configured_floor(monkeypatch):
    import retrieve
    nodes, cosines, asked = _nodes(), _planted_cosines(), []

    def planted(categories, got_nodes):
        asked.append(list(categories))
        assert got_nodes is nodes
        return cosines.get(categories[0], {})

    monkeypatch.setattr(retrieve, "_tree_embedding_scores", planted)
    monkeypatch.setattr(retrieve, "_load_retrieval_config", lambda: {"embedding_tree_min_cosine": 0.32})
    out = kmc.reach_section(nodes, {})
    assert asked == [["domain-a"], ["domain-a"], ["domain-b"], ["b-hub"]]  # one probe, then each parent once
    found = out["embedding"]
    assert (found["available"], found["cosine_floor"], found["parents_scored"]) == (True, 0.32, 3)
    assert found["parents_at_or_above_the_floor_for_their_own_key"] == 2
    assert found["children_with_an_index_entry"] == 5
    assert found["children_unreachable"] <= out["children_unreachable"]
    assert out["parents_matching_their_own_key"] == 3
    assert "lexical matcher" in out["scope"]


def test_reach_section_asks_once_and_says_why_when_the_channel_is_silent(monkeypatch):
    import retrieve
    asked = []
    monkeypatch.setattr(retrieve, "_tree_embedding_scores", lambda categories, nodes: asked.append(categories) or {})
    monkeypatch.setattr(retrieve, "_load_retrieval_config", lambda: {"embedding_tree_channel_enabled": False})
    out = kmc.reach_section(_nodes(), {})
    assert asked == [["domain-a"]]
    assert out["embedding"] == {"available": False, "reason": "embedding_tree_channel_enabled is off"}
    assert (out["parents"], out["children"]) == (3, 6)


def test_callsite_scan_counts_fuzzy_category_sites(tmp_path):
    skill = tmp_path / ".claude" / "skills" / "x" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text('Bash: tree-find-node.sh --text "{goal.category}" --leaf-only --top 1\n'
                     'Bash: tree-find-node.sh --text "{topic}" --top 1\n'
                     'Calls: tree-find-node.sh, tree-update.sh\n', encoding="utf-8")
    script = tmp_path / "core" / "scripts" / "y.sh"
    script.parent.mkdir(parents=True)
    script.write_text("bash tree-find-node.sh --text '{hypothesis.category}'\n", encoding="utf-8")
    out = kmc.callsite_scan(tmp_path)
    assert out["files_scanned"] == 2
    assert out["lines_naming_the_node_finder"] == 4
    assert out["lines_passing_text_to_the_node_finder"] == 3
    assert out["fuzzy_category_to_node_sites"] == 2
    assert out["sites"] == [".claude/skills/x/SKILL.md:1", "core/scripts/y.sh:1"]
    assert "prose and comments included" in out["scope"]


def test_callsite_scan_reads_every_spelling_of_a_category_placeholder(tmp_path):
    skill = tmp_path / ".claude" / "skills" / "x" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    dollar = "$"
    skill.write_text("\n".join([
        'tree-find-node.sh --text "<goal.category>" --leaf-only --top 1',          # 1 angle brackets
        'tree-find-node.sh --text "{Category}" --top 1',                            # 2 another case
        'tree-find-node.sh --text="{category}"',                                    # 3 the = form
        'tree-find-node.sh --top 1 --text "{goal.title} {goal.category}"',          # 4 not the first placeholder
        'tree-find-node.sh --text "' + dollar + '{CATEGORY}"',                      # 5 a braced shell variable
        'tree-find-node.sh --text "' + dollar + 'category_key"',                    # 6 a bare shell variable
        'bash core/scripts/tree-find-node.sh \\',                                   # 7 a call continued on line 8
        '    --text "{goal.category}" --top 1',
        'tree-find-node.sh --text "{goal.title}" --top 1  # then {goal.category}',  # 9 the argument holds none
        'tree-find-node.sh --text "category drift" --top 3',                        # 10 a word, not a placeholder
        'tree-find-node.sh --text "<topic>"',                                       # 11 another placeholder
    ]) + "\n", encoding="utf-8")
    out = kmc.callsite_scan(tmp_path)
    assert out["sites"] == [".claude/skills/x/SKILL.md:%d" % n for n in (1, 2, 3, 4, 5, 6, 7)]
    assert out["lines_naming_the_node_finder"] == 10
    assert out["lines_passing_text_to_the_node_finder"] == 10


def test_callsite_scan_does_not_read_the_test_directory(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    (scripts / "tests").mkdir(parents=True)
    (scripts / "y.sh").write_text('bash tree-find-node.sh --text "{topic}"\n', encoding="utf-8")
    (scripts / "tests" / "test_y.sh").write_text('bash tree-find-node.sh --text "{goal.category}"\n', encoding="utf-8")
    out = kmc.callsite_scan(tmp_path)
    assert (out["files_scanned"], out["fuzzy_category_to_node_sites"]) == (1, 0)
    assert "core/scripts/tests/" in out["scope"]


def test_callsite_scan_refuses_an_empty_root(tmp_path):
    with pytest.raises(kmc.Unreadable):
        kmc.callsite_scan(tmp_path)


def test_the_scan_roots_cover_every_glob_and_emitter_file():
    for scanned in kmc.SCAN_GLOBS + kmc.EMITTER_FILES:
        assert any(scanned.startswith(root + "/") for root in kmc.SCAN_ROOTS), scanned


def test_dead_slot_stats_counts_tags_and_file_entries():
    beliefs = {"last_updated": None, "beliefs": [{"id": "bel-001"}, {"id": "bel-002"}]}
    out = kmc.dead_slot_stats(_nodes(), beliefs, None)
    assert out["nodes"] == 8
    assert out["nodes_with_provenance_tag"] == 1
    assert out["nodes_with_confidence"] == 3
    assert out["belief_file_entries"] == 2
    assert out["transition_file_entries"] is None  # absent file, not an empty one
    assert kmc.dead_slot_stats(_nodes(), {"beliefs": []}, [1, 2, 3])["transition_file_entries"] == 3


def test_ledger_stats_counts_tree_events():
    rows = [{"store": "tree", "verdict": "survived"}, {"store": "tree", "verdict": "refuted"},
            {"store": "guardrails", "verdict": "survived"}]
    out = kmc.ledger_stats(rows)
    assert out["events"] == 3
    assert out["tree_events"] == 2
    assert out["tree_events_by_verdict"] == {"survived": 1, "refuted": 1}
    assert out["events_by_store"] == {"tree": 2, "guardrails": 1}


def test_read_jsonl_counts_bad_lines_and_refuses_bytes_without_records(tmp_path):
    good = tmp_path / "good.jsonl"
    good.write_text('{"a": 1}\nnot json\n{"a": 2}\n', encoding="utf-8")
    rows, facts = kmc.read_jsonl(good)
    assert len(rows) == 2 and facts["unparseable_lines"] == 1 and facts["bytes"] > 0
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json at all\n", encoding="utf-8")
    with pytest.raises(kmc.Unreadable):
        kmc.read_jsonl(bad)
    with pytest.raises(kmc.Unreadable):
        kmc.read_jsonl(tmp_path / "missing.jsonl")


def _run_cli(world, *args, extra_env=None):
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(world / "meta"), "STORAGE_BACKEND": "local"})
    env.update(extra_env or {})
    proc = subprocess.run([sys.executable, str(SCRIPTS / "knowledge_model_census.py"), *args],
                          env=env, capture_output=True, text=True, timeout=120)
    return proc


def _world_with_tree(tmp_path):
    tree_dir = tmp_path / "knowledge" / "tree"
    tree_dir.mkdir(parents=True)
    (tree_dir / "_tree.yaml").write_text(yaml.safe_dump({"nodes": _nodes(), "entity_index": {}}), encoding="utf-8")
    return tmp_path


def test_cli_exits_2_and_prints_no_section_when_the_tree_is_missing(tmp_path):
    proc = _run_cli(tmp_path, "--sections", "levels")
    assert proc.returncode == 2, proc.stderr
    doc = json.loads(proc.stdout)
    assert "tree_index" in doc["errors"]
    assert doc["sections"] == {}


def test_cli_reads_levels_from_a_planted_tree(tmp_path):
    proc = _run_cli(_world_with_tree(tmp_path), "--sections", "levels")
    assert proc.returncode == 0, proc.stderr
    doc = json.loads(proc.stdout)
    assert doc["sections"]["levels"]["level_without_confidence"] == 4
    assert doc["errors"] == {}


def test_cli_reports_a_missing_store_as_an_error_not_a_zero(tmp_path):
    proc = _run_cli(_world_with_tree(tmp_path), "--sections", "labels,ledger")
    assert proc.returncode == 2
    doc = json.loads(proc.stdout)
    assert set(doc["errors"]) == {"labels", "ledger"}
    assert "labels" not in doc["sections"] and "ledger" not in doc["sections"]


def _world_with_label_stores(tmp_path, registry_text=None):
    world = _world_with_tree(tmp_path)
    stores = {"reasoning-bank.jsonl": _label_rows(),
              "guardrails.jsonl": [{"category": "domain-a", "status": "active"}],
              "pipeline.jsonl": [{"category": "loose-label", "stage": "active"}],
              "aspirations.jsonl": [{"id": "asp-1", "goals": [{"category": "Domain A"}, {"category": "only-a-goal"}]}]}
    for name, rows in stores.items():
        (world / name).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    if registry_text is not None:
        (world / "config").mkdir()
        (world / "config" / "categories.yaml").write_text(registry_text, encoding="utf-8")
    return world


def test_cli_counts_the_labels_of_all_stores_that_the_registry_knows(tmp_path):
    rows = [{"id": "cat-00000001", "label": "domain-a"},
            {"id": "cat-00000002", "label": "only-a-goal", "tree_node": "not-in-the-tree"}]
    proc = _run_cli(_world_with_label_stores(tmp_path, yaml.safe_dump({"categories": rows})), "--sections", "labels")
    assert proc.returncode == 0, proc.stderr
    doc = json.loads(proc.stdout)
    assert doc["sources"]["category_registry"] == {"state": "present", "categories": 2, "problems": 1}
    assert doc["sections"]["labels"]["all_stores"] == {
        "distinct_labels": 5, "labels_with_a_category": 3, "records_with_a_category": 6, "distinct_categories": 2}
    assert doc["sections"]["labels"]["guardrails"]["labels_with_a_category"] == 1


def test_cli_reads_a_world_without_a_registry_as_no_label_known(tmp_path):
    proc = _run_cli(_world_with_label_stores(tmp_path), "--sections", "labels")
    assert proc.returncode == 0, proc.stderr
    doc = json.loads(proc.stdout)
    assert doc["sources"]["category_registry"] == {"state": "absent", "categories": 0, "problems": 0}
    assert doc["sections"]["labels"]["all_stores"] == {
        "distinct_labels": 5, "labels_with_a_category": 0, "records_with_a_category": 0, "distinct_categories": 0}


def test_cli_reports_a_registry_it_cannot_read_as_an_error_not_as_no_label_known(tmp_path):
    proc = _run_cli(_world_with_label_stores(tmp_path, "categories: ["), "--sections", "labels")
    assert proc.returncode == 2
    doc = json.loads(proc.stdout)
    assert "categories.yaml" in doc["errors"]["labels"] and "labels" not in doc["sections"]


def test_cli_rejects_an_unknown_section(tmp_path):
    assert _run_cli(tmp_path, "--sections", "nope").returncode == 3


def test_cli_reach_names_why_the_embedding_channel_is_silent(tmp_path):
    proc = _run_cli(_world_with_tree(tmp_path), "--sections", "reach",
                    extra_env={"MIND_EMBEDDING_INDEX_DIR": str(tmp_path / "no-index-here")})
    assert proc.returncode == 0, proc.stderr
    reach = json.loads(proc.stdout)["sections"]["reach"]
    assert reach["parents"] == 3 and reach["parents_matching_their_own_key"] == 3
    assert reach["embedding"]["available"] is False
    assert "no-index-here" in reach["embedding"]["reason"]  # the engine names the index it missed
    assert "lexical matcher" in reach["scope"]


def test_the_shell_wrapper_runs_the_engine(tmp_path):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("no bash on PATH")
    world = _world_with_tree(tmp_path)
    env = dict(os.environ)
    env.update({"MIND_WORLD": world.as_posix(), "MIND_META": (world / "meta").as_posix(),
                "STORAGE_BACKEND": "local"})
    wrapper = (SCRIPTS / "knowledge-model-census.sh").as_posix()
    proc = subprocess.run([bash, wrapper, "--sections", "levels"],
                          env=env, capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["sections"]["levels"]["nodes"] == 8
