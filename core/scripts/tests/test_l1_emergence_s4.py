"""Tests for S4 (new-L1 emergence) and the pick-log reader in
l1-emergence-detector.py.

aspirations-evolve Step 0.5b takes its ADD candidates from this detector's
`s4_new_l1_candidates` (it used to read 200 raw pick-log rows into context and
cluster them by hand). These pins cover what that step now relies on:

  1. six recent children under one parent sharing tokens their siblings lack
     -> one candidate, with its parent, L1, size and tokens
  2. five children -> no candidate (the minimum cluster size holds)
  3. tokens the siblings already use -> no candidate (not distinctive)
  4. only add-child / batch-add-child picks count
  5. picks whose node left the tree, and children of root, are skipped
  6. an empty tree -> []
  7. the reader: a missing log is [], bad lines are skipped, the window keeps
     the newest rows
  8. the keys the evolve step names are the keys the report carries

Loaded by file path because the module name carries hyphens.
"""
import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_SCRIPTS = Path(__file__).resolve().parents[1]
_DETECTOR = _SCRIPTS / "l1-emergence-detector.py"
_spec = importlib.util.spec_from_file_location("l1_emergence_detector_s4", _DETECTOR)
led = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(led)

_EVOLVE = _SCRIPTS.parents[1] / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"

NEW = "lidar sensor fusion pipeline"
OLD = "billing invoice ledger"


def _tree(n_new, new_summary=NEW, old_summary=OLD, parent="sys-p"):
    """A root, one L1 `sys`, a parent under it, n_new new children, 2 old ones."""
    new_keys = ["lid%d" % i for i in range(1, n_new + 1)]
    old_keys = ["oldone", "oldtwo"]
    nodes = {
        "root": {"depth": 0, "parent": None, "children": ["sys"]},
        "sys": {"depth": 1, "parent": "root", "children": [parent]},
        parent: {"depth": 2, "parent": "sys", "children": new_keys + old_keys},
    }
    for k in new_keys:
        nodes[k] = {"depth": 3, "parent": parent, "summary": new_summary}
    for k in old_keys:
        nodes[k] = {"depth": 3, "parent": parent, "summary": old_summary}
    return {"nodes": nodes}, new_keys


def _picks(keys, decision_type="add-child"):
    return [{"target_node": k, "l1": "sys", "decision_type": decision_type}
            for k in keys]


# --- 1. a real cluster -------------------------------------------------------

def test_six_children_with_distinctive_tokens_are_one_candidate():
    tree, keys = _tree(6)
    out = led.detect_s4_new_l1_emergence(_picks(keys), tree)
    assert len(out) == 1
    c = out[0]
    assert c["parent_key"] == "sys-p"
    assert c["l1"] == "sys"
    assert c["cluster_size"] == 6
    assert set(c["distinctive_tokens"]) == {"lidar", "sensor", "fusion", "pipeline"}
    assert c["child_keys"] == sorted(keys)
    # 24 of the 30 new-cluster tokens are distinctive (each key adds one).
    assert c["signal_strength"] == 0.8


def test_batch_add_child_counts_like_add_child():
    tree, keys = _tree(6)
    out = led.detect_s4_new_l1_emergence(_picks(keys, "batch-add-child"), tree)
    assert [c["parent_key"] for c in out] == ["sys-p"]


# --- 2. the minimum size -----------------------------------------------------

def test_five_children_are_below_the_minimum():
    tree, keys = _tree(5)
    assert led.detect_s4_new_l1_emergence(_picks(keys), tree) == []


def test_min_cluster_size_is_honoured():
    tree, keys = _tree(5)
    out = led.detect_s4_new_l1_emergence(_picks(keys), tree, min_cluster_size=5)
    assert [c["cluster_size"] for c in out] == [5]


# --- 3. not distinctive ------------------------------------------------------

def test_tokens_the_siblings_already_use_are_no_candidate():
    tree, keys = _tree(6, old_summary=NEW)
    assert led.detect_s4_new_l1_emergence(_picks(keys), tree) == []


# --- 4. decision types -------------------------------------------------------

def test_reparent_picks_do_not_count():
    tree, keys = _tree(6)
    assert led.detect_s4_new_l1_emergence(_picks(keys, "reparent"), tree) == []


# --- 5. skipped picks --------------------------------------------------------

def test_picks_for_nodes_no_longer_in_the_tree_are_skipped():
    tree, keys = _tree(6)
    picks = _picks(keys[:5]) + _picks(["gone1", "gone2"])
    assert led.detect_s4_new_l1_emergence(picks, tree) == []


def test_children_of_root_are_skipped():
    tree, keys = _tree(6)
    for k in keys:
        tree["nodes"][k]["parent"] = "root"
    assert led.detect_s4_new_l1_emergence(_picks(keys), tree) == []


# --- 6. empty tree -----------------------------------------------------------

def test_empty_tree_gives_no_candidates():
    _, keys = _tree(6)
    assert led.detect_s4_new_l1_emergence(_picks(keys), {}) == []
    assert led.detect_s4_new_l1_emergence(_picks(keys), None) == []


# --- 7. the pick-log reader --------------------------------------------------

def test_missing_log_reads_as_no_picks(tmp_path, monkeypatch):
    monkeypatch.setattr(led, "PICK_LOG", tmp_path / "absent.jsonl")
    assert led._load_picks(200) == []


def test_bad_lines_are_skipped_and_the_window_keeps_the_newest(tmp_path, monkeypatch):
    log = tmp_path / "l1-pick-log.jsonl"
    rows = [json.dumps({"target_node": "n%d" % i}) for i in range(5)]
    log.write_text("\n".join(rows[:2] + ["{not json", ""] + rows[2:]) + "\n",
                   encoding="utf-8")
    monkeypatch.setattr(led, "PICK_LOG", log)
    assert [p["target_node"] for p in led._load_picks(200)] == \
        ["n0", "n1", "n2", "n3", "n4"]
    assert [p["target_node"] for p in led._load_picks(2)] == ["n3", "n4"]


# --- 8. the evolve step's contract --------------------------------------------

def test_evolve_step_names_keys_the_report_carries():
    skill = _EVOLVE.read_text(encoding="utf-8")
    src = _DETECTOR.read_text(encoding="utf-8")
    assert "l1-emergence-detector.sh" in skill
    for key in ("s4_new_l1_candidates", "s7_reparent_signals"):
        assert key in skill
        assert '"%s"' % key in src
    assert 'signal "hot"' in skill
    assert '"signal": "hot"' in src
    # The step no longer reads raw pick-log rows itself.
    assert "Read meta/l1-pick-log.jsonl" not in skill
