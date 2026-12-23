"""Tests for outcome-class.py: runners and dates are injected, no live store or WM is read."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "outcome-class.py"
spec = importlib.util.spec_from_file_location("outcome_class", SCRIPT)
oc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc)

TODAY = "2026-12-19"
REC = {"id": "g-1-1", "recurring": True}


def test_one_off_failed_findings_and_unknown_are_deep():
    assert oc.classify({"id": "g-1-2"}, "succeeded", False, today=TODAY)["reason"] == "one-off"
    assert oc.classify(None, "succeeded", False, today=TODAY)["reason"] == "label_unknown"
    assert oc.classify(REC, "failed", False, today=TODAY)["reason"] == "failed"
    assert oc.classify(REC, "succeeded", True, today=TODAY)["reason"] == "findings"
    assert oc.classify({"id": "g", "recurring": False}, "succeeded", False,
                       today=TODAY)["outcome_class"] == "deep"


def test_recurring_clean_is_routine():
    r = oc.classify(REC, "succeeded", False, today=TODAY)
    assert r == {"goal_id": "g-1-1", "label": "recurring", "outcome_class": "routine",
                 "reason": "recurring_no_findings"}


def test_debt_still_open_and_untouched_stays_routine():
    rec = {**REC, "closes_knowledge_debt": ["n1"]}
    r = oc.classify(rec, "succeeded", False, debts={"n1"}, node_date=lambda k: "2026-12-01",
                    today=TODAY)
    assert r["outcome_class"] == "routine" and r["debt"]["cleared"] == []


def test_debt_cleared_or_node_touched_flips_deep():
    rec = {**REC, "closes_knowledge_debt": ["n1", "n2"]}
    r = oc.classify(rec, "succeeded", False, debts={"n2"}, node_date=lambda k: "2026-12-01",
                    today=TODAY)
    assert r["reason"] == "debt_override" and r["debt"]["cleared"] == ["n1"]
    r = oc.classify(rec, "succeeded", False, debts={"n1", "n2"},
                    node_date=lambda k: TODAY if k == "n2" else "2026-12-01", today=TODAY)
    assert r["outcome_class"] == "deep" and r["debt"]["touched_today"] == ["n2"]


def test_unreadable_debt_or_node_never_routine():
    rec = {**REC, "closes_knowledge_debt": ["n1"]}
    r = oc.classify(rec, "succeeded", False, debts=None, node_date=lambda k: "2026-12-01",
                    today=TODAY)
    assert r["outcome_class"] == "deep" and r["debt"]["unreadable"] == ["n1"]
    r = oc.classify(rec, "succeeded", False, debts={"n1"}, node_date=lambda k: None, today=TODAY)
    assert r["outcome_class"] == "deep"


def cp(out, rc=0):
    return subprocess.CompletedProcess([], rc, out, "")


def test_open_debts_skips_resolved_and_reports_unreadable():
    items = [{"node_key": "a"}, {"node_key": "b", "resolved": True}]
    assert oc.open_debts(run=lambda *a: cp(json.dumps(items))) == {"a"}
    assert oc.open_debts(run=lambda *a: cp("null")) == set()
    assert oc.open_debts(run=lambda *a: cp("", 1)) is None


def test_node_last_updated_reads_front_matter(tmp_path):
    (tmp_path / "k").mkdir()
    (tmp_path / "k" / "n.md").write_text("---\nkey: n\nlast_updated: '2026-12-19'\n---\nbody\n")
    run = lambda *a: cp(json.dumps({"file": "world/k/n.md"}))  # noqa: E731
    assert oc.node_last_updated("n", run=run, world_dir=tmp_path) == "2026-12-19"
    assert oc.node_last_updated("n", run=lambda *a: cp("", 1), world_dir=tmp_path) is None


def test_main_goal_json(tmp_path, capsys):
    g = tmp_path / "g.json"
    g.write_text(json.dumps({"id": "g-1-3"}))
    assert oc.main(["--goal", "g-1-3", "--source", "world", "--outcome", "succeeded",
                    "--goal-json", str(g)]) == 0
    assert json.loads(capsys.readouterr().out)["outcome_class"] == "deep"
    assert oc.main(["--goal", "g-1-3"]) == 2
