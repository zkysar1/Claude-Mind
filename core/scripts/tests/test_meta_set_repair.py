"""A declared repair registers no backpressure monitor (, outcomes 7 and 8).

DEFECT (measured on a downstream deployment 2026-09-30, its mc-203): meta-set registered a
backpressure monitor for a REPAIR too. A repair rewrites a value that is already corrupt, so the
monitor's rollback target (its old_value) IS the corruption, and the next run of consecutive
goals below baseline re-applied it. The sweep cannot tell a repair from an experiment, so the
caller has to say which it is: meta-set --repair --reason "...".

WHAT THE DECLARATION BUYS AND WHAT IT DOES NOT. It skips ONLY the monitor. A repair still lands
in the meta-log (marked repair: true), and it still opens a generation like any other strategy
change, because the parameters did change and the metrics before and after should not blend.
It is declared, never inferred, so it must carry a reason: an unexplained repair would be a
silent way past backpressure.

Every end-to-end case drives the real registrar, the real sweep and the real applier against a
temp meta dir (_inprocess_meta.py) and reads the strategy file afterwards, not a skip record.
"""

from __future__ import annotations

import json

import pytest

from _inprocess_meta import InProcessMeta

SEL = "goal-selection-strategy.yaml"
FIELD = "weights.novelty_bonus"
WHY = "restore the value a rollback floored to 0.0"


def _world(h):
    """A strategy whose novelty_bonus a bad rollback floored to 0.0, plus one open generation."""
    h.seed(SEL, {"version": 5, "weights": {"novelty_bonus": 0.0, "recency": 0.5}})
    h.seed_velocity(0.5)
    h.seed("strategy-generations.yaml", {
        "version": 1, "current_generation": 1,
        "generations": [{"generation": 1, "started": "2026-11-01T00:00:00", "ended": None,
                         "goals_completed": 0, "parameter_snapshot": {},
                         "metrics": {"avg_learning_value": 0.0, "total_learning_value": 0.0}}]})


def _monitors(h):
    """Active monitors; an absent backpressure.yaml is no monitors."""
    if not (h.meta / "backpressure.yaml").exists():
        return []
    return h.backpressure().get("active_monitors") or []


def _generations(h):
    return len(h.load("strategy-generations.yaml")["generations"])


# -- OUTCOME 7: a declared repair writes its record and registers no monitor --------------

def test_a_repair_writes_its_record_and_registers_no_monitor(tmp_path):
    h = InProcessMeta(tmp_path)
    _world(h)

    status, body = h.set_field(SEL, FIELD, "0.6", reason=WHY, repair=True)

    assert status == 200 and json.loads(body)["status"] == "set"
    assert h.load(SEL)["weights"]["novelty_bonus"] == 0.6
    assert _monitors(h) == [], "a repair must not register a rollback target of its own"
    record = h.meta_log()[-1]
    assert (record["field"], record["old_value"], record["new_value"], record["reason"]) == (
        FIELD, 0.0, 0.6, WHY)
    assert record["repair"] is True


def test_a_repair_still_opens_a_generation_like_any_strategy_change(tmp_path):
    """The declaration skips the monitor and nothing else."""
    h = InProcessMeta(tmp_path)
    _world(h)
    before = _generations(h)
    h.set_field(SEL, FIELD, "0.6", reason=WHY, repair=True)
    assert _generations(h) == before + 1


@pytest.mark.parametrize("reason", ["", "   "])
def test_a_repair_must_say_what_it_repairs(tmp_path, reason):
    h = InProcessMeta(tmp_path)
    _world(h)
    before = h.load(SEL)
    log_before = len(h.meta_log())

    status, body = h.set_field(SEL, FIELD, "0.6", reason=reason, repair=True)

    assert status == 400 and json.loads(body)["error"] == "missing_param"
    assert h.load(SEL) == before, "a refused repair must write nothing"
    assert len(h.meta_log()) == log_before
    assert _monitors(h) == []


def test_the_defect_a_repair_survives_the_sweep_that_reverts_an_ordinary_change(tmp_path, monkeypatch):
    """The two arms run on identical worlds; only the declaration differs."""
    ordinary = InProcessMeta(tmp_path / "ordinary")
    _world(ordinary)
    ordinary.set_field(SEL, FIELD, "0.6", reason="tune the bonus")
    last, _ = ordinary.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == [FIELD]
    assert ordinary.load(SEL)["weights"]["novelty_bonus"] == 0.0, \
        "control: the ordinary change was rolled back to the corrupt prior"

    repaired = InProcessMeta(tmp_path / "repaired")
    _world(repaired)
    repaired.set_field(SEL, FIELD, "0.6", reason=WHY, repair=True)
    last, _ = repaired.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == [] and last["rollbacks_failed"] == []
    assert repaired.load(SEL)["weights"]["novelty_bonus"] == 0.6, \
        "the repaired value must survive a regression sweep"


def test_a_repair_declared_on_a_non_strategy_file_is_still_written_and_logged(tmp_path):
    h = InProcessMeta(tmp_path)
    h.seed("notes.yaml", {"owner": {"label": "corrupt"}})
    status, _body = h.set_field("notes.yaml", "owner.label", "fixed", reason=WHY, repair=True)
    assert status == 200
    assert h.load("notes.yaml")["owner"]["label"] == "fixed"
    assert h.meta_log()[-1]["repair"] is True
    assert _monitors(h) == []


# -- OUTCOME 8: regression controls, nothing else changed ---------------------------------

def test_an_ordinary_change_still_registers_its_monitor(tmp_path):
    h = InProcessMeta(tmp_path)
    _world(h)
    before = _generations(h)

    status, _body = h.set_field(SEL, FIELD, "0.6", reason="tune the bonus")

    assert status == 200
    monitors = _monitors(h)
    assert [(m["field"], m["old_value"], m["new_value"]) for m in monitors] == [
        (FIELD, 0.0, 0.6)]
    assert monitors[0]["status"] == "monitoring" and monitors[0]["baseline_imp_k"] == 0.5
    assert "repair" not in h.meta_log()[-1]
    assert _generations(h) == before + 1


@pytest.mark.parametrize("flag", [False, None, 0])
def test_a_repair_that_is_not_declared_is_an_ordinary_change(tmp_path, flag):
    h = InProcessMeta(tmp_path)
    _world(h)
    status, _body = h.set_field(SEL, FIELD, "0.6", reason="tune the bonus", repair=flag)
    assert status == 200
    assert [m["field"] for m in _monitors(h)] == [FIELD]
    assert "repair" not in h.meta_log()[-1]


def test_a_rollback_still_registers_no_monitor_and_opens_no_generation(tmp_path):
    h = InProcessMeta(tmp_path)
    _world(h)
    before = _generations(h)

    status, _body = h.set_field(SEL, FIELD, "0.3", reason="BACKPRESSURE ROLLBACK: regression")

    assert status == 200
    assert h.load(SEL)["weights"]["novelty_bonus"] == 0.3
    assert _monitors(h) == []
    assert _generations(h) == before
    assert "repair" not in h.meta_log()[-1]


def test_an_ordinary_change_and_a_repair_side_by_side_keep_only_the_ordinary_monitor(tmp_path):
    """One sweep sees both: the repair must not displace or duplicate the ordinary monitor."""
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(SEL, "weights.recency", "0.7", reason="tune the recency")
    h.set_field(SEL, FIELD, "0.6", reason=WHY, repair=True)
    assert [m["field"] for m in _monitors(h)] == ["weights.recency"]
