"""enabling-experiences.py: reflect-on-self Step 3's temporal-credit filter."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("enabling_experiences",
                                               HERE.parent / "enabling-experiences.py")
ee = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ee)
SKILL = HERE.parents[2] / ".claude" / "skills" / "reflect-on-self" / "SKILL.md"


def _rec(i, credit=None, cat="infra", created=None, **extra):
    r = {"id": "exp-%d" % i, "goal_id": "g-1-%02d" % i, "type": "goal_execution",
         "category": cat, "created": created or "2026-12-%02dT00:00:00" % (i + 1),
         "summary": "did %d" % i, "reasoning_chain": ["long"] * 5}
    if credit is not None:
        r["temporal_credit"] = credit
    r.update(extra)
    return r


def _runner(data, rc=0, err=""):
    calls = []

    def run(cmd):
        calls.append(cmd)
        out = data if isinstance(data, str) else json.dumps(data)
        return rc, out, err
    run.calls = calls
    return run


def test_filters_above_threshold_sorted_by_credit():
    data = [_rec(1, 0.5), _rec(2, 0.1), _rec(3), _rec(4, 0.9, cat="ops"), _rec(5, 0.05)]
    r = ee.collect(run=_runner(data))
    assert r["status"] == "ok" and r["scanned"] == 5
    # 0.1 is not above 0.1
    assert [x["id"] for x in r["records"]] == ["exp-4", "exp-1"]
    assert r["enabling"] == 2 and r["enough"] is True
    assert r["first_observed"] == "2026-12-02T00:00:00"
    assert r["last_reinforced"] == "2026-12-05T00:00:00"
    assert r["temporal_credit_total"] == 1.4
    assert r["by_category"][0] == {"category": "ops", "count": 1, "credit": 0.9}
    # slimmed: no reasoning_chain
    assert "reasoning_chain" not in r["records"][0]


def test_one_record_is_not_enough():
    r = ee.collect(run=_runner([_rec(1, 0.4), _rec(2, 0.0)]))
    assert r["enabling"] == 1 and r["enough"] is False
    assert "fewer than the minimum" in ee.render(r)


def test_reads_goal_execution_records():
    run = _runner([])
    ee.collect(run=run)
    joined = " ".join(str(c) for c in run.calls[0])
    assert "experience-read.sh" in joined and "--type goal_execution" in joined


def test_bad_credit_counted_not_passed():
    data = [_rec(1, True), _rec(2, "high"), _rec(3, {"x": 1}), _rec(4, "0.7"), _rec(5, 0.3)]
    r = ee.collect(run=_runner(data))
    assert r["bad_credit"] == 3
    assert [x["id"] for x in r["records"]] == ["exp-4", "exp-5"]


def test_cap_and_omitted():
    data = [_rec(i, 0.2 + i / 100) for i in range(1, 8)]
    r = ee.collect(cap=3, run=_runner(data))
    assert len(r["records"]) == 3 and r["omitted"] == 4 and r["enabling"] == 7
    r = ee.collect(cap=0, run=_runner(data))
    assert len(r["records"]) == 7 and r["omitted"] == 0


def test_unreadable_shapes_exit_2(capsys):
    assert ee.main(["--json"], run=_runner("", rc=1, err="daemon down")) == 2
    assert "daemon down" in json.loads(capsys.readouterr().out)["error"]
    assert ee.collect(run=_runner("not json"))["status"] == "unreadable"
    assert ee.collect(run=_runner({"error": "x"}))["status"] == "unreadable"


def test_empty_store_is_ok_and_not_enough():
    r = ee.collect(run=_runner([]))
    assert r["status"] == "ok" and r["enabling"] == 0 and r["enough"] is False
    assert r["first_observed"] is None and r["temporal_credit_total"] == 0


def test_skill_step_calls_the_script():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("mine for **enabling strategies**")
    step = text[start:text.index("## Step 3.5")]
    assert "enabling-experiences.sh" in step
    assert "experience-read.sh --type goal_execution" not in step
