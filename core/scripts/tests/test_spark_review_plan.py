"""spark-review-plan: /aspirations-spark's periodic review comparisons, by script.

Pins the retire rule (yield below the threshold AND asked at least
min_asks_before_retire times; both conditions), lowest yield first, questions
below the threshold but not asked enough reported apart, the open slots under
max_active_questions, candidates listed, the thresholds read from the shipped
config, an unreadable store as an error, and that the spark skill calls the
script. No daemon: rows come from files.
"""

import importlib.util
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("srp", SCRIPTS / "spark-review-plan.py")
srp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(srp)

RULES = {"retire_threshold": 0.03, "min_asks_before_retire": 20, "max_active_questions": 5}


def _q(i, y, asked, status="active"):
    return {"id": i, "category": "c", "yield_rate": y, "times_asked": asked, "status": status}


def test_retire_needs_both_conditions_and_orders_by_yield():
    active = [_q("sq-001", 0.02, 25), _q("sq-002", 0.0, 40), _q("sq-003", 0.02, 19),
              _q("sq-004", 0.03, 100), _q("sq-005", 0.5, 30), _q("sq-006", 0.0, 50, "retired")]
    out = srp.plan(active, [], RULES)
    assert [r["id"] for r in out["retire"]] == ["sq-002", "sq-001"]
    assert [r["id"] for r in out["near_retire"]] == ["sq-003"]
    assert out["active_now"] == 5 and out["active_after"] == 3 and out["open_slots"] == 2


def test_candidates_and_slot_floor():
    active = [_q(f"sq-{i:03}", 0.5, 30) for i in range(7)]
    cands = [{"id": "sq-c08", "category": "failure", "text": "t", "status": "candidate"},
             {"id": "sq-c01", "category": "x", "text": "u", "status": "active"}]
    out = srp.plan(active, cands, RULES)
    assert out["open_slots"] == 0
    assert out["candidates"] == [{"id": "sq-c08", "category": "failure", "text": "t"}]


def test_rules_from_shipped_config_and_fallback(tmp_path):
    rules = srp.load_rules(srp.RULES_FILE)
    assert set(rules) == {"retire_threshold", "min_asks_before_retire", "max_active_questions"}
    assert all(isinstance(v, (int, float)) for v in rules.values())
    bad = tmp_path / "x.yaml"
    bad.write_text("evolution_rules: {retire_threshold: high}\n")
    assert srp.load_rules(bad)["retire_threshold"] == srp.DEFAULTS["retire_threshold"]
    assert srp.load_rules(tmp_path / "missing.yaml") == srp.DEFAULTS


def test_cli_and_unreadable(tmp_path, capsys):
    a, c = tmp_path / "a.json", tmp_path / "c.json"
    a.write_text(json.dumps([_q("sq-001", 0.0, 30)]))
    c.write_text("[]")
    assert srp.main(["--active-file", str(a), "--candidates-file", str(c)]) == 0
    assert json.loads(capsys.readouterr().out)["retire"][0]["id"] == "sq-001"
    for text in ("not json", json.dumps({"error": "x"})):
        a.write_text(text)
        assert srp.main(["--active-file", str(a), "--candidates-file", str(c)]) == 2
        assert "error" in json.loads(capsys.readouterr().out)


def test_spark_skill_calls_the_script():
    skill = (REPO / ".claude/skills/aspirations-spark/SKILL.md").read_text(encoding="utf-8")
    assert "run `spark-review-plan.sh`" in skill
    assert "Retire questions with yield_rate < retire_threshold" not in skill
