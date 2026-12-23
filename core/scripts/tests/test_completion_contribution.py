"""Tests for completion-contribution.py (agent-completion-report Contribution section)."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("cc", HERE.parent / "completion-contribution.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

BASE = {"goals_completed_count": 10, "routine_ratio": 0.4, "confirmed": 2, "corrected": 1,
        "debt_closure_events": 0, "debt_closure_node_keys": [], "outcome_delta_available": False,
        "any_substantive_move": False, "divergence": False, "substantive_data": {}}


def text(**kw):
    v = dict(BASE)
    v.update(kw)
    return cc.render(v)[0]


def test_goals_line_with_routine_clause_and_without():
    assert "Goals delivered: 10 this window, of which ~4 were upkeep" in text()
    assert "Goals delivered: 10 this window." in text(routine_ratio="N/A")


def test_upkeep_rows_order_limit_and_two_sentences():
    data = {"g-%d" % i: {"hits": i % 2, "runs": 10 + i, "last": "2026-12-0%dT01:00:00" % (i % 9 + 1)}
            for i in range(7)}
    data["g-zero"] = {"hits": 0, "runs": 0, "last": None}
    t = text(substantive_data=data)
    rows = [l for l in t.splitlines() if l.startswith("      - ")]
    assert [r.split(":")[0].strip("- ") for r in rows] == ["g-6", "g-5", "g-4", "g-3", "g-2"]
    assert "g-zero" not in t and "0 runs" not in t
    assert "lifetime 1 catch(es) / 15 runs, last catch 2026-12-06 -- a non-zero lifetime" in t
    assert "lifetime 0 catch(es) / 16 runs, last catch 2026-12-07 -- a clean lifetime across 16 runs" in t


def test_learning_debt_and_outcome_lines():
    t = text(debt_closure_events=3, debt_closure_node_keys=["a", "b"],
             outcome_delta_available=True, any_substantive_move=True, outcome_summary="signups +12")
    assert "Learning banked: 2 hypotheses confirmed + 1 corrected." in t
    assert "Debt retired: 3 knowledge-debt item(s) closed across\n   2 node(s)" in t
    assert "Outcomes moved: signups +12" in t


def test_flat_only_on_divergence_and_never_on_unmeasurable():
    assert "Outcomes flat this window" in text(outcome_delta_available=True, divergence=True)
    t = text(outcome_delta_available=True, divergence="UNMEASURABLE")
    assert "Outcomes flat" not in t and "Outcomes moved" not in t


def test_section_omitted_when_nothing_qualifies():
    assert text(goals_completed_count=0, confirmed=0, corrected=0) == ""


def test_header_and_closing_line():
    t = text()
    assert t.startswith(cc.HEADER + "\n") and t.endswith("These wins are real. Carry them into the next session.")


def test_cli_prints_nothing_when_omitted_and_json_shape(capsys):
    assert cc.main([], stdin=json.dumps(dict(BASE, goals_completed_count=0, confirmed=0, corrected=0))) == 0
    assert capsys.readouterr().out == ""
    assert cc.main(["--json"], stdin=json.dumps(BASE)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["omitted"] is False and out["upkeep_rows"] == []
    assert cc.main([], stdin="nope") == 2
