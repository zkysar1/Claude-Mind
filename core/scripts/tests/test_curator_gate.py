"""Tests for curator-gate.py (state-update Step c.5). No live store: the appender is injected."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("cg", HERE.parent / "curator-gate.py")
cg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cg)

CFG = cg.load_config(Path("/nonexistent"))  # the defaults the prose gave
S = {"coverage": 0.5, "specificity": 0.4, "actionability": 0.2}


def test_defaults_match_the_prose():
    assert CFG["pass_threshold"] == 0.45
    assert CFG["standard_weights"] == {"coverage": 0.40, "specificity": 0.35, "actionability": 0.25}
    assert CFG["investigation_weights"] == {"coverage": 0.50, "specificity": 0.30, "actionability": 0.20}


def test_live_yaml_reads_the_same_values():
    live = cg.load_config()
    assert live["pass_threshold"] == 0.45
    assert live["standard_weights"] == CFG["standard_weights"]
    assert live["investigation_weights"] == CFG["investigation_weights"]


@pytest.mark.parametrize("title,category,expected", [
    ("Investigate: retry storm", None, "investigation"),
    ("Trace the stale claim", None, "investigation"),
    ("Review the gate log", None, "investigation"),
    ("Fix the gate", "research", "investigation"),
    ("Fix the gate", "deploy", "standard"),
    ("Reviewer notes", None, "investigation"),  # prefix match, as all three copies wrote it
])
def test_one_investigation_predicate(title, category, expected):
    assert cg.score(S, title, category, CFG)["weight_set"] == expected


def test_score_and_threshold():
    std = cg.score(S, "Fix the gate", None, CFG)
    assert std["score"] == pytest.approx(0.5 * 0.40 + 0.4 * 0.35 + 0.2 * 0.25)  # 0.39
    assert std["verdict"] == "reject"
    inv = cg.score({"coverage": 0.6, "specificity": 0.4, "actionability": 0.2}, "Audit X", None, CFG)
    assert inv["score"] == pytest.approx(0.46) and inv["verdict"] == "pass"


def test_pass_writes_nothing():
    calls = []
    res = cg.gate({"coverage": 0.9, "specificity": 0.9, "actionability": 0.9}, "Fix", "node-a", "x",
                  cfg=CFG, append=calls.append)
    assert res["verdict"] == "pass" and res["demoted"] is None and calls == []
    assert res["line"] == "▸ CURATOR GATE: PASSED (score 0.90)"


def test_reject_demotes_with_the_full_payload():
    calls = []

    def append(payload):
        calls.append(payload)
        return {"ok": True, "queue_path": "q.yaml", "items_total": 3}

    res = cg.gate(S, "Fix the gate", "node-a", "an insight", category="deploy", goal="g-1-2", cfg=CFG, append=append)
    assert calls == [{"observation": "an insight", "target_node": "node-a", "curator_score": 0.39,
                      "reason": "below_threshold", "source_goal": "g-1-2", "category": "deploy"}]
    assert res["demoted"]["ok"] and res["line"].startswith("▸ CURATOR GATE: REJECTED (score 0.39 < 0.45)")


def test_failed_demotion_is_named():
    res = cg.gate(S, "Fix", "node-a", "x", cfg=CFG, append=lambda p: {"ok": False, "error": "lock"})
    assert "demotion FAILED: lock" in res["line"]


def test_dry_run_and_bad_input():
    assert cg.gate(S, "Fix", "node-a", "", cfg=CFG, dry_run=True)["demoted"] is None
    with pytest.raises(ValueError):
        cg.gate(S, "Fix", "node-a", "", cfg=CFG, append=lambda p: {"ok": True})
    with pytest.raises(ValueError):
        cg.score({"coverage": 1.4, "specificity": 0, "actionability": 0}, "Fix", None, CFG)


def test_main_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(cg, "_append", lambda p: {"ok": False, "error": "down"})
    args = ["--coverage", "0.1", "--specificity", "0.1", "--actionability", "0.1",
            "--goal-title", "Fix", "--node", "n", "--insight", "x"]
    assert cg.main(args) == 3
    capsys.readouterr()
    assert cg.main(args + ["--dry-run"]) == 1
    capsys.readouterr()
    assert cg.main(["--coverage", "0.9", "--specificity", "0.9", "--actionability", "0.9",
                    "--goal-title", "Fix", "--node", "n", "--insight", "x"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"
