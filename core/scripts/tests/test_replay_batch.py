"""replay-batch: /replay Step 1's draw in code (item 37 of the research hub's
LLM-call inventory). Pins the rule order, the endpoint's exclusive 7-day window,
the proportional draw across replay_count, and that bad input fails loudly."""
import importlib.util
import json
import re
from datetime import date, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]

spec = importlib.util.spec_from_file_location("_replay_batch_uut", SCRIPTS / "replay-batch.py")
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)

TODAY = date(2026, 12, 18)


def rec(i, s, outcome="CONFIRMED", rc=0, typ="high-conviction", **meta):
    m = {"replay_count": rc, **meta}
    return {"id": f"2026-11-01_r{i:03d}", "outcome": outcome, "surprise": s,
            "type": typ, "category": "c", "replay_metadata": m}


def ids_by_rule(out):
    d = {}
    for p in out["picks"]:
        d.setdefault(p["rule"], []).append(p["id"])
    return d


def test_selftest_passes(capsys):
    assert rb.main(["--selftest"]) == 0
    assert "OK" in capsys.readouterr().out


def test_window_constant_matches_the_endpoint():
    src = (ROOT / "mind_api/src/world/pipeline.py").read_text(encoding="utf-8")
    m = re.search(r"^REPLAY_WINDOW_DAYS = (\d+)", src, re.M)
    assert m and int(m.group(1)) == rb.REPLAY_WINDOW_DAYS


def test_window_is_exclusive_like_the_endpoint():
    edge = rec(1, 6, last_replayed=(TODAY - timedelta(days=7)).isoformat())
    inside = rec(2, 6, last_replayed=(TODAY - timedelta(days=6)).isoformat() + "T09:00:00")
    future = rec(3, 6, next_review_date=(TODAY + timedelta(days=1)).isoformat())
    out = rb.build_batch([edge, inside, future], today=TODAY, seed=0)
    assert [p["id"] for p in out["picks"]] == [edge["id"]]
    assert out["left_out"] == {"next_review_future": 1, "replayed_within_window": 1}


def test_rules_fill_in_order_and_routine_is_reserved():
    rows = ([rec(i, 8) for i in range(3)] + [rec(10 + i, 6) for i in range(4)]
            + [rec(20 + i, 5) for i in range(4)]
            + [rec(30 + i, 2, typ="calibration") for i in range(4)]
            + [rec(40 + i, 1) for i in range(4)])
    out = rb.build_batch(rows, n=10, routine=2, today=TODAY, seed=3)
    by = ids_by_rule(out)
    assert len(by["rule5_routine"]) == 2
    assert len(by["rule2_high_impact"]) == 3
    assert len(by["rule1_violation_s6"]) == 4
    assert len(by["rule1_violation_s5"]) == 1
    assert "rule4_still_learning" not in by
    assert out["short_by"] == 0 and len(out["picks"]) == 10
    assert [p["rule"] for p in out["picks"]][:2] == ["rule5_routine"] * 2


def test_rule4_takes_learning_types_only_once_violations_run_out():
    rows = [rec(1, 7)] + [rec(10 + i, 2, typ=t) for i, t in
                          enumerate(["calibration", "exploration", "contrarian", "high-conviction"])]
    out = rb.build_batch(rows, n=10, routine=0, today=TODAY, seed=0)
    by = ids_by_rule(out)
    assert by["rule2_high_impact"] == [rows[0]["id"]]
    assert sorted(by["rule4_still_learning"]) == [rows[1]["id"], rows[2]["id"]]
    assert out["short_by"] == 7


def test_a_large_band_is_stratified_proportionally_across_replay_count():
    # 12 at rc 0, 6 at rc 1, 2 at rc 2: need 10 -> 6, 3, 1 (largest remainder).
    rows = ([rec(i, 6, rc=0) for i in range(12)] + [rec(20 + i, 6, rc=1) for i in range(6)]
            + [rec(40 + i, 6, rc=2) for i in range(2)])
    out = rb.build_batch(rows, n=10, routine=0, today=TODAY, seed=5)
    assert out["strata"]["rule1_violation_s6"] == {
        "0": {"pool": 12, "drawn": 6}, "1": {"pool": 6, "drawn": 3}, "2": {"pool": 2, "drawn": 1}}
    got = [p["replay_count"] for p in out["picks"]]
    assert sorted(got) == [0] * 6 + [1] * 3 + [2]


def test_the_draw_ignores_input_order_and_follows_the_seed():
    rows = [rec(i, 6, rc=i % 3) for i in range(30)]
    a = rb.build_batch(rows, today=TODAY, seed=11)
    b = rb.build_batch(list(reversed(rows)), today=TODAY, seed=11)
    c = rb.build_batch(rows, today=TODAY, seed=12)
    assert a["picks"] == b["picks"]
    assert a["picks"] != c["picks"]
    assert rb.default_seed(TODAY, "alpha") != rb.default_seed(TODAY, "bravo")
    assert rb.default_seed(TODAY, "alpha") == rb.default_seed(TODAY, "alpha")


def test_alias_field_unscoreable_outcomes_and_caps_are_left_out_and_counted():
    rows = [
        {"id": "x1", "outcome": "CORRECTED", "surprise_level": 9},
        rec(2, 9, outcome="EXPIRED"),
        rec(3, 9, rc="5"),
        rec(4, 9, encoded_via_chronic=True),
        rec(5, "7"),
    ]
    out = rb.build_batch(rows, today=TODAY, seed=0)
    assert [p["id"] for p in out["picks"]] == [rows[4]["id"]]
    assert out["left_out"] == {"encoded_via_chronic": 1, "no_surprise": 1,
                               "outcome_not_scoreable": 1, "replay_count_cap": 1}


def test_category_filter():
    rows = [rec(1, 7), dict(rec(2, 7), category="other")]
    out = rb.build_batch(rows, today=TODAY, seed=0, category="c")
    assert [p["id"] for p in out["picks"]] == [rows[0]["id"]]
    assert out["left_out"] == {"other_category": 1}


def test_empty_or_bad_input_fails_loudly(tmp_path, capsys):
    p = tmp_path / "pool.json"
    p.write_text("", encoding="utf-8")
    assert rb.main(["--pool", str(p)]) == 1
    p.write_text("not json", encoding="utf-8")
    assert rb.main(["--pool", str(p)]) == 1
    p.write_text('{"x": 1}', encoding="utf-8")
    assert rb.main(["--pool", str(p)]) == 1
    p.write_text(json.dumps([rec(1, 7)]), encoding="utf-8")
    capsys.readouterr()
    assert rb.main(["--pool", str(p), "--today", "2026-12-18", "--seed", "1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["picks"][0]["rule"] == "rule2_high_impact"
