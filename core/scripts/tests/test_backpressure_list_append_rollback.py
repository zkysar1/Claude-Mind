"""Pins for , outcomes 4-6: a backpressure rollback of a list APPEND
leaves the list exactly as it was before the append, a scalar set still rolls back
to its old value, and the daemon strategy-apply skips a non-dict heuristic.

DEFECT (measured on a downstream deployment 2026-09-30; mc-142 / mc-179 are its ids).
meta-set APPENDS when the final index equals the list length, and the monitor for
that change records old_value null. The applier had no prior VALUE to restore, so a
rollback either wrote a placeholder scalar into the slot (the numeric floor writes
0.0, a corrupt prior writes a string) or left the appended element in place. A
placeholder in `generation_heuristics` then raised out of the daemon's strategy-apply
(its loader carried none of the CLI's g-001-65 normaliser), which stopped the
times_applied feedback loop. The faithful revert of an append is to take the element
back out: `meta-set --remove --expect <element>`, a compare-and-remove that only
ever touches the LIST TAIL and only the element that was appended.

Read the file, not the skip record: every end-to-end test below asserts on the
strategy file the applier left behind.
"""

from __future__ import annotations

import json

import pytest
import yaml

from _inprocess_meta import InProcessMeta

SEL = "goal-selection-strategy.yaml"
GEN = "aspiration-generation-strategy.yaml"

H0 = {"id": "gh-001", "description": "lane by who commits", "times_applied": 0}
H1 = {"id": "gh-002", "description": "prefer the oldest blocked goal", "times_applied": 0}
H2 = {"id": "gh-003", "description": "split a goal over three files", "times_applied": 0}


def _world(h):
    h.seed(SEL, {
        "version": 5,
        "weights": {"novelty_bonus": 0.6},
        "recent_penalties": [0.1, 0.2],
        "tags": ["alpha"],
        "selection_heuristics": [
            {"id": "sh-001", "description": "prefer unblockers", "times_applied": 0}],
    })
    h.seed(GEN, {"version": 3, "generation_heuristics": [dict(H0)]})
    h.seed_velocity(0.5)


def _append(h, item, index, file=GEN, key="generation_heuristics"):
    status, body = h.set_field(file, f"{key}[{index}]", json.dumps(item),
                               reason="add a heuristic")
    assert status == 200, body


def _monitors(h):
    return h.backpressure().get("active_monitors") or []


# ── the daemon primitive: meta-set --remove --expect ─────────────────────────

def test_remove_takes_the_appended_tail_out(tmp_path):
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    monitors_before = len(_monitors(h))

    status, body = h.remove(GEN, "generation_heuristics[1]", H1,
                            reason="BACKPRESSURE ROLLBACK: test")

    assert status == 200 and json.loads(body)["status"] == "removed"
    assert h.load(GEN)["generation_heuristics"] == [H0]
    record = [r for r in h.meta_log() if r.get("op") == "remove"][-1]
    assert (record["field"], record["old_value"], record["new_value"]) == (
        "generation_heuristics[1]", H1, None)
    assert len(_monitors(h)) == monitors_before, "a removal must register no monitor"


def test_remove_refuses_an_element_that_is_not_the_tail(tmp_path):
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    _append(h, H2, 2)
    status, body = h.remove(GEN, "generation_heuristics[1]", H1)
    assert status == 409 and json.loads(body)["error"] == "remove_not_tail"
    assert h.load(GEN)["generation_heuristics"] == [H0, H1, H2]


def test_remove_refuses_when_the_element_is_no_longer_the_expected_one(tmp_path):
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    status, body = h.remove(GEN, "generation_heuristics[1]", H2)  # a peer replaced it
    assert status == 409 and json.loads(body)["error"] == "remove_expect_mismatch"
    assert h.load(GEN)["generation_heuristics"] == [H0, H1]


def test_a_dict_record_is_matched_by_id_so_counter_drift_does_not_block_the_undo(tmp_path):
    """times_applied moves between the append and its rollback; equality would refuse."""
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    gen = h.load(GEN)
    gen["generation_heuristics"][1]["times_applied"] = 3
    h.seed(GEN, gen)
    status, _ = h.remove(GEN, "generation_heuristics[1]", H1)
    assert status == 200
    assert h.load(GEN)["generation_heuristics"] == [H0]


def test_remove_requires_the_element_it_expects(tmp_path):
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    status, body = h.set_field(GEN, "generation_heuristics[1]", "x", remove=True)
    assert status == 400 and json.loads(body)["error"] == "missing_param"
    assert h.load(GEN)["generation_heuristics"] == [H0, H1]


@pytest.mark.parametrize("dotpath", ["weights.novelty_bonus", "weights", "version"])
def test_remove_only_undoes_a_list_append(tmp_path, dotpath):
    h = InProcessMeta(tmp_path)
    _world(h)
    before = h.load(SEL)
    status, body = h.remove(SEL, dotpath, 0.6)
    assert status == 400 and json.loads(body)["error"] == "remove_unsupported"
    assert h.load(SEL) == before


@pytest.mark.parametrize("dotpath", ["recent_penalties[2]", "recent_penalties[9]"])
def test_remove_beyond_the_tail_is_refused(tmp_path, dotpath):
    h = InProcessMeta(tmp_path)
    _world(h)
    status, body = h.remove(SEL, dotpath, 0.3)
    assert status == 409 and json.loads(body)["error"] == "remove_not_tail"
    assert h.load(SEL)["recent_penalties"] == [0.1, 0.2]


def test_an_ordinary_set_is_unchanged(tmp_path):
    """Regression control: set still returns 'set' and still registers its monitor."""
    h = InProcessMeta(tmp_path)
    _world(h)
    status, body = h.set_field(SEL, "weights.novelty_bonus", "0.9", reason="tune")
    assert status == 200 and json.loads(body)["status"] == "set"
    assert [m["field"] for m in _monitors(h)] == ["weights.novelty_bonus"]
    assert "op" not in h.meta_log()[-1]


# ── OUTCOME 4: forcing the rollback of a list append, through the real applier ─

def test_rollback_of_a_dict_append_leaves_the_list_exactly_as_it_was(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    before = h.load(GEN)["generation_heuristics"]
    _append(h, H1, 1)
    assert [m["field"] for m in _monitors(h)] == ["generation_heuristics[1]"]
    assert _monitors(h)[0]["old_value"] is None

    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)

    assert last["rollbacks_applied"] == ["generation_heuristics[1]"]
    after = h.load(GEN)["generation_heuristics"]
    assert after == before == [H0]
    assert all(isinstance(e, dict) for e in after), "no placeholder element may remain"
    (call,) = h.meta_set_calls()
    assert "--remove" in call and "0.0" not in call and "None" not in call
    bp = h.backpressure()
    assert _monitors(h) == [] and len(bp["rollback_history"]) == 1


def test_rollback_of_a_numeric_append_writes_no_placeholder(tmp_path, monkeypatch):
    """The numeric floor used to write 0.0 into the appended slot."""
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(SEL, "recent_penalties[2]", "0.3", reason="add a penalty")
    assert h.load(SEL)["recent_penalties"] == [0.1, 0.2, 0.3]

    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)

    assert last["rollbacks_applied"] == ["recent_penalties[2]"]
    assert h.load(SEL)["recent_penalties"] == [0.1, 0.2]


def test_rollback_of_a_string_append_removes_it_instead_of_leaving_it(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(SEL, "tags[1]", "beta", reason="add a tag")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["tags[1]"]
    assert h.load(SEL)["tags"] == ["alpha"]


def test_rollback_of_an_append_survives_counter_drift(tmp_path, monkeypatch):
    """strategy-apply bumps times_applied on a matched heuristic during the window."""
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    gen = h.load(GEN)
    gen["generation_heuristics"][1]["times_applied"] = 2
    h.seed(GEN, gen)
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["generation_heuristics[1]"]
    assert h.load(GEN)["generation_heuristics"] == [H0]


def test_two_appends_that_regress_together_are_both_undone(tmp_path, monkeypatch):
    """Later first: removing the tail makes the element before it the tail."""
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    _append(h, H2, 2)
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["generation_heuristics[2]", "generation_heuristics[1]"]
    assert h.load(GEN)["generation_heuristics"] == [H0]


def test_an_append_with_a_newer_append_behind_it_is_left_in_place_and_said_so(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    h.sweep(monkeypatch, n=3, learning_value=0.0)
    _append(h, H2, 2)                       # a newer change, still inside its own window
    last, _ = h.sweep(monkeypatch, n=2, learning_value=0.0)
    assert last["rollbacks_applied"] == []
    assert [s["field"] for s in last["rollbacks_skipped"]] == ["generation_heuristics[1]"]
    assert "no longer the list tail" in last["rollbacks_skipped"][0]["reason"]
    assert h.load(GEN)["generation_heuristics"] == [H0, H1, H2]


def test_an_append_a_peer_replaced_is_left_in_place_and_said_so(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    _append(h, H1, 1)
    gen = h.load(GEN)
    gen["generation_heuristics"][1] = dict(H2)    # a peer's edit lands before the sweep
    h.seed(GEN, gen)
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == []
    assert [s["field"] for s in last["rollbacks_skipped"]] == ["generation_heuristics[1]"]
    assert h.load(GEN)["generation_heuristics"] == [H0, H2]


def test_a_monitor_registered_through_the_explicit_route_is_undone_the_same_way(tmp_path, monkeypatch):
    """meta-backpressure monitor, with the appended element sent as typed JSON."""
    h = InProcessMeta(tmp_path)
    _world(h)
    gen = h.load(GEN)
    gen["generation_heuristics"].append(dict(H1))
    h.seed(GEN, gen)
    status, body = h.monitor("mc-ext-1", GEN, "generation_heuristics[1]", "null", H1, 0.5)
    assert status == 200, body
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["generation_heuristics[1]"]
    assert h.load(GEN)["generation_heuristics"] == [H0]


# ── OUTCOME 5: regression controls, the edits that are NOT appends ───────────

def test_a_scalar_set_still_rolls_back_to_its_old_value(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(SEL, "weights.novelty_bonus", "0.9", reason="tune")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["weights.novelty_bonus"]
    assert h.load(SEL)["weights"]["novelty_bonus"] == 0.6
    (call,) = h.meta_set_calls()
    assert call[3] == "0.6" and "--remove" not in call


def test_a_scalar_edit_inside_a_list_element_still_restores_the_old_text(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    before = h.load(SEL)["selection_heuristics"]
    h.set_field(SEL, "selection_heuristics[0].description", "new wording", reason="tune")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["selection_heuristics[0].description"]
    assert h.load(SEL)["selection_heuristics"] == before


def test_a_numeric_key_added_from_absent_still_takes_the_zero_floor(tmp_path, monkeypatch):
    """The null-prior numeric rule is for a KEY, and only a list element is an append."""
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(SEL, "weights.new_criterion", "0.5", reason="add a criterion")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["weights.new_criterion"]
    assert h.load(SEL)["weights"]["new_criterion"] == 0.0
    (call,) = h.meta_set_calls()
    assert call[3] == "0.0" and "--remove" not in call


def test_a_dict_key_added_from_absent_is_still_skipped_not_removed(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(SEL, "new_block", json.dumps({"a": 1}), reason="add a block")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == []
    assert [s["field"] for s in last["rollbacks_skipped"]] == ["new_block"]
    assert h.load(SEL)["new_block"] == {"a": 1}
    assert h.meta_set_calls() == []


def test_the_applier_does_not_choke_on_a_malformed_action(tmp_path, monkeypatch):
    """The undo ordering sorts the whole action list, so a bad entry must not raise."""
    h = InProcessMeta(tmp_path)
    assert h.applier._append_undo_rank("not-a-dict") == (1, 0)
    assert h.applier._append_undo_rank({"field": 5, "rollback_to": None,
                                        "failed_value": 1}) == (1, 0)
    assert h.applier._append_undo_rank({"field": "xs[4]", "rollback_to": None,
                                        "failed_value": "v"}) == (0, -4)
    assert h.applier._append_undo_rank({"field": "xs[4]", "rollback_to": None,
                                        "failed_value": None}) == (1, 0)
    assert h.applier._append_undo_rank({"field": "xs[4].k", "rollback_to": None,
                                        "failed_value": "v"}) == (1, 0)
    assert h.applier._append_undo_rank({"field": "xs[4]", "rollback_to": 7,
                                        "failed_value": "v"}) == (1, 0)


# ── OUTCOME 6: the daemon strategy-apply with a non-dict heuristic ───────────

def _junk_world(h, junk):
    h.seed(GEN, {"version": 3, "generation_heuristics": [
        dict(H0), junk, {"id": "gh-009", "description": "lane two rule", "times_applied": 2}]})


@pytest.mark.parametrize("junk", ["None", 0.0, None, ["gh-x"], 7],
                         ids=["str", "float", "null", "list", "int"])
def test_match_skips_a_non_dict_element_instead_of_raising(tmp_path, junk):
    h = InProcessMeta(tmp_path)
    _junk_world(h, junk)

    status, body = h.strategy_match(goal_keywords="lane", phase="generation", increment=True)

    assert status == 200, body
    out = json.loads(body)
    assert [m["id"] for m in out["matched"]] == ["gh-001", "gh-009"]
    heuristics = h.load(GEN)["generation_heuristics"]
    assert [e["times_applied"] for e in heuristics] == [1, 3]
    assert all(isinstance(e, dict) for e in heuristics)


def test_match_without_a_write_leaves_a_non_dict_element_alone(tmp_path):
    """A read-only call persists nothing, so it cannot repair what it did not need to."""
    h = InProcessMeta(tmp_path)
    _junk_world(h, "None")
    before = (h.meta / GEN).read_bytes()
    status, body = h.strategy_match(goal_keywords="lane", phase="generation")
    assert status == 200 and json.loads(body)["count"] == 2
    assert (h.meta / GEN).read_bytes() == before


def test_migrate_skips_a_non_dict_element_instead_of_raising(tmp_path):
    h = InProcessMeta(tmp_path)
    h.seed(GEN, {"version": 3, "generation_heuristics": [
        {"id": "gh-001", "description": "no counter yet"}, 0.0, "None"]})
    status, body = h.strategy_migrate()
    assert status == 200 and json.loads(body)["migrated"] == 1
    assert h.load(GEN)["generation_heuristics"] == [
        {"id": "gh-001", "description": "no counter yet", "times_applied": 0}]


def test_a_string_where_a_list_belongs_is_survived(tmp_path):
    """The  shape: an empty list serialised as the string '[]'."""
    h = InProcessMeta(tmp_path)
    h.seed(GEN, {"version": 3, "generation_heuristics": "[]"})
    status, body = h.strategy_match(goal_keywords="lane", phase="generation", increment=True)
    assert status == 200 and json.loads(body)["count"] == 0


def test_the_daemon_normalizer_matches_the_cli_one(tmp_path):
    """Same inputs, same outputs as core/scripts/strategy-apply.py::_normalize_heuristics."""
    h = InProcessMeta(tmp_path)
    raw = ["bare", 42, None, {"id": "h1"}, [1], {"id": "h2", "description": "d"}]
    assert h.sa._normalize_heuristics(raw) == [{"id": "h1"}, {"id": "h2", "description": "d"}]
    assert h.sa._normalize_heuristics("[]") == []
    assert h.sa._normalize_heuristics(None) == []
    assert h.sa._normalize_heuristics({}) == []
    good = [{"id": "h1"}]
    assert h.sa._normalize_heuristics(good) == good
