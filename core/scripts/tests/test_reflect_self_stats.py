"""Unit tests for reflect-self-stats.py — the arithmetic half of
/reflect-on-self.

`_run` is replaced with a FakeStore so no live store is read. The
load-bearing properties: the population is the union of resolved and
archived with the archive copy winning and only CONFIRMED/CORRECTED kept;
the pattern axes key exactly as pipeline.compute_meta does and a bucket that
disagrees with the meta exits 1;
bins, midpoints and the open <50% band follow the skill; bias is mean stated
minus accuracy; a population that disagrees with the pipeline meta exits 1;
and heuristic usage finds stale and mature heuristics by the skill's limits.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


def _load():
    spec = importlib.util.spec_from_file_location("reflect_self_stats", str(SCRIPT_DIR / "reflect-self-stats.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod():
    return _load()


def rec(rid, conf, outcome="CONFIRMED", **kw):
    r = {"id": rid, "confidence": conf, "outcome": outcome, "type": "calibration", "category": "infra"}
    r.update(kw)
    return r


class FakeStore:
    def __init__(self, resolved=(), archived=(), meta=None, heuristics=None, fail=()):
        self.resolved, self.archived = list(resolved), list(archived)
        self.meta = meta
        self.heuristics = heuristics or {}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv))
        if name in self.fail:
            return 1, "", "boom"
        if name == "pipeline-read.sh":
            if argv[:2] == ("--stage", "resolved"):
                return 0, json.dumps(self.resolved), ""
            if argv[:2] == ("--stage", "archived"):
                return 0, json.dumps(self.archived), ""
            if argv == ("--meta",):
                return 0, json.dumps(self.meta if self.meta is not None else self._meta()), ""
        if name == "meta-read.sh":
            return 0, json.dumps(self.heuristics.get(argv[0], [])), ""
        return 2, "", "unexpected call"

    def _meta(self):
        by = {}
        for r in self.resolved + self.archived:
            by[r["id"]] = r
        sc = [r for r in by.values() if r.get("outcome") in ("CONFIRMED", "CORRECTED")]
        c = sum(r["outcome"] == "CONFIRMED" for r in sc)
        return {"accuracy": {"total_resolved": len(sc), "accuracy_pct": round(c / len(sc) * 100, 1) if sc else 0.0}}


def test_population_unions_with_archive_winning_and_scoreable_only(mod):
    resolved = [rec("h1", 0.7, "CORRECTED"), rec("h2", 0.6), rec("h3", 0.6, "EXPIRED")]
    archived = [rec("h1", 0.7, "CONFIRMED"), rec("h4", 0.5, "UNRESOLVABLE"), rec("h5", 0.9, "CORRECTED")]
    pop = mod.population(resolved, archived)
    assert sorted(r["id"] for r in pop) == ["h1", "h2", "h5"]
    assert next(r for r in pop if r["id"] == "h1")["outcome"] == "CONFIRMED"


def test_bins_midpoints_and_open_band(mod):
    recs = [rec("a", 0.42), rec("b", 0.46, "CORRECTED"), rec("c", 0.30, "CORRECTED"),
            rec("d", 0.75), rec("e", 0.72, "CORRECTED"), rec("f", 0.95), rec("g", 1.0)]
    res = mod.calibrate(recs)
    bins = {b["bin"]: b for b in res["bins"]}
    low = bins["<50%"]
    assert low["total"] == 3 and low["confirmed"] == 1
    assert low["expected_pct"] == round((0.42 + 0.46 + 0.30) / 3 * 100, 1)
    assert bins["70-79%"]["expected_pct"] == 75.0 and bins["70-79%"]["actual_pct"] == 50.0
    assert bins["70-79%"]["calibration_error_pp"] == 25.0
    assert bins["90-100%"]["total"] == 2            # 1.0 lands in the top bin
    assert res["slice_40_49"]["total"] == 2
    assert res["slice_40_49"]["expected_pct"] == 44.0
    assert bins["50-59%"]["total"] == 0 and bins["50-59%"]["calibration_error_pp"] is None


def test_bin_edges_are_lower_inclusive(mod):
    res = mod.calibrate([rec("a", 0.5), rec("b", 0.6), rec("c", 0.8), rec("d", 0.9)])
    bins = {b["bin"]: b["total"] for b in res["bins"]}
    assert bins == {"<50%": 0, "50-59%": 1, "60-69%": 1, "70-79%": 0, "80-89%": 1, "90-100%": 1}


def test_type_axis_and_category_table(mod):
    recs = [rec("a", 0.65, type="exploration"), rec("b", 0.62, "CORRECTED", type="exploration"),
            rec("c", 0.68, category="widget")]
    res = mod.calibrate(recs)
    b = next(x for x in res["bins"] if x["bin"] == "60-69%")
    assert b["by_type"]["exploration"] == {"confirmed": 1, "total": 2, "pct": 50.0}
    assert b["by_type"]["calibration"]["total"] == 1
    assert res["by_category"]["widget"]["pct"] == 100.0
    assert res["by_category"]["infra"]["total"] == 2


def test_bias_is_mean_stated_minus_accuracy(mod):
    res = mod.calibrate([rec("a", 0.8), rec("b", 0.8, "CORRECTED")])
    assert res["bias"] == 0.3 and res["bias_direction"] == "overconfident"
    res = mod.calibrate([rec("a", 0.4), rec("b", 0.4)])
    assert res["bias"] == -0.6 and res["bias_direction"] == "underconfident"


def test_records_without_confidence_count_in_accuracy_not_in_bins(mod):
    recs = [rec("a", 0.7), rec("b", None, "CORRECTED"), rec("c", "high")]
    res = mod.calibrate(recs)
    assert res["scoreable"] == 3 and res["with_confidence"] == 1 and res["without_confidence"] == 2
    assert res["overall_accuracy_pct"] == 66.7
    assert sum(b["total"] for b in res["bins"]) == 1
    assert res["bias"] == round(0.7 - 1.0, 3)


def test_brier_terms(mod):
    recs = [rec("a", 0.8), rec("b", 0.8, "CORRECTED"), rec("c", 0.6), rec("d", 0.6)]
    br = mod.calibrate(recs)["brier"]
    expect = ((0.2 ** 2) + (0.8 ** 2) + (0.4 ** 2) + (0.4 ** 2)) / 4
    assert br["brier"] == round(expect, 4)
    assert br["uncertainty"] == round(0.75 * 0.25, 4)
    # bins: 80-89 forecast 0.8 observed 0.5; 60-69 forecast 0.6 observed 1.0
    assert br["reliability"] == round((2 * 0.3 ** 2 + 2 * 0.4 ** 2) / 4, 4)
    assert br["resolution"] == round((2 * 0.25 ** 2 + 2 * 0.25 ** 2) / 4, 4)
    assert br["skill_score"] == round(1 - expect / (0.75 * 0.25), 3)


def test_empty_population(mod):
    res = mod.calibrate([])
    assert res["scoreable"] == 0 and res["bias"] is None and res["brier"] is None
    assert res["overall_accuracy_pct"] is None


def test_calibration_reconciles_and_reads_both_stages(mod, monkeypatch):
    fake = FakeStore(resolved=[rec("h1", 0.7)], archived=[rec("h2", 0.6, "CORRECTED"), rec("h3", 0.55)])
    monkeypatch.setattr(mod, "_run", fake)
    res = mod.calibration()
    assert res["failures"] == [] and res["reconciled"] is True
    assert res["fetched"] == {"resolved": 1, "archived": 2}
    assert ("pipeline-read.sh", ("--stage", "resolved")) in fake.calls
    assert ("pipeline-read.sh", ("--stage", "archived")) in fake.calls
    assert not any(name != "pipeline-read.sh" for name, _ in fake.calls)   # reads only


def test_calibration_disagreement_fails(mod, monkeypatch):
    fake = FakeStore(resolved=[rec("h1", 0.7)], archived=[rec("h2", 0.6, "CORRECTED")],
                     meta={"accuracy": {"accuracy_pct": 80.0, "total_resolved": 5}})
    monkeypatch.setattr(mod, "_run", fake)
    res = mod.calibration()
    assert res["reconciled"] is False
    assert "50.0% of 2 vs 80.0% of 5" in res["failures"][0]
    monkeypatch.setattr(mod, "_run", fake)
    assert mod.main(["calibration"]) == 1


def test_calibration_meta_without_accuracy_fails(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(resolved=[rec("h1", 0.7)], meta={}))
    res = mod.calibration()
    assert res["reconciled"] is False and "accuracy_pct" in res["failures"][0]


def test_calibration_read_failure(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"pipeline-read.sh"}))
    res = mod.calibration()
    assert len(res["failures"]) == 2 and "bins" not in res


def test_rows_accepts_wrapped_lists(mod):
    assert mod._rows({"records": [{"id": 1}, "x"]}) == [{"id": 1}]
    assert mod._rows([{"id": 1}, 3]) == [{"id": 1}]
    assert mod._rows({"other": 1}) is None
    assert mod._rows(None) is None


# ---------------------------------------------------------------------------
# patterns
# ---------------------------------------------------------------------------

def _compute_meta():
    spec = importlib.util.spec_from_file_location("pipeline_for_rss", str(SCRIPT_DIR / "pipeline.py"))
    pl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pl)
    return pl.compute_meta


def _meta_from_compute_meta(resolved, archived):
    return _compute_meta()(list(resolved), list(archived))


def prec(rid, outcome="CONFIRMED", **kw):
    r = {"id": rid, "outcome": outcome, "confidence": 0.7, "type": "calibration", "category": "infra",
         "horizon": "short", "depth": "deep"}
    r.update(kw)
    return r


def test_patterns_twin_counts_once_and_archive_copy_wins(mod):
    res = mod.mine(mod.union([prec("2026-01-01_a", "CORRECTED")], [prec("2026-01-01_a", "CONFIRMED")]))
    assert res["scoreable"] == 1 and res["overall_accuracy_pct"] == 100.0
    assert res["axes"]["category"]["buckets"]["infra"] == {"confirmed": 1, "total": 1, "pct": 100.0}


def test_patterns_expired_out_of_every_rate_but_counted_in_outcomes(mod):
    recs = [prec("a"), prec("b", "CORRECTED"), prec("c", "EXPIRED", category="widget"),
            prec("d", "UNRESOLVABLE"), {"id": "e", "category": "infra"}]
    res = mod.mine(recs)
    assert res["scoreable"] == 2 and res["overall_accuracy_pct"] == 50.0
    assert res["outcomes"] == {"CONFIRMED": 1, "CORRECTED": 1, "EXPIRED": 1, "UNRESOLVABLE": 1, "(none)": 1}
    for axis in res["axes"].values():
        assert sum(b["total"] for b in axis["buckets"].values()) <= 2
    assert "widget" not in res["axes"]["category"]["buckets"]


def test_patterns_candidates_need_min_n_and_ten_points(mod):
    recs = ([prec(f"2026-01-0{i}_widget", category="widget") for i in range(1, 4)]          # 3/3 = 100
            + [prec(f"2026-02-0{i}_web", "CORRECTED", category="web") for i in range(1, 3)]   # 0/2, n<3
            + [prec(f"2026-03-0{i}_inf", "CONFIRMED" if i < 4 else "CORRECTED") for i in range(1, 6)])  # 3/5
    res = mod.mine(recs)
    overall = res["overall_accuracy_pct"]
    assert overall == 60.0
    cands = {(c["axis"], c["bucket"]): c for c in res["candidates"]}
    assert ("category", "web") not in cands                        # 2 < --min-n 3
    assert ("category", "infra") not in cands                      # 60% = overall
    widget = cands[("category", "widget")]
    assert widget["frequency"] == 3 and widget["delta_pp"] == 40.0
    assert widget["synthesized_from"] == ["2026-01-03_widget", "2026-01-02_widget", "2026-01-01_widget"]
    assert mod.mine(recs, min_n=2)["candidates"][-1]["bucket"] == "web"
    # the 10-point edge is inclusive: 2/3 = 66.7 against 56.7 is a candidate, 15/27 = 55.6 is not
    edge = [prec(f"e{i}", category="widget", outcome="CONFIRMED" if i < 2 else "CORRECTED") for i in range(3)]
    rest = [prec(f"r{i}", outcome="CONFIRMED" if i < 15 else "CORRECTED") for i in range(27)]
    res = mod.mine(edge + rest)
    assert res["overall_accuracy_pct"] == 56.7
    assert [c["bucket"] for c in res["candidates"] if c["axis"] == "category"] == ["widget"]


def test_patterns_max_ids_caps_the_list_not_the_frequency(mod):
    recs = [prec(f"2026-01-{i:02d}_x", category="widget") for i in range(1, 6)] + [prec("z", "CORRECTED")] * 1
    c = next(c for c in mod.mine(recs, max_ids=2)["candidates"] if c["bucket"] == "widget")
    assert c["frequency"] == 5 and c["synthesized_from"] == ["2026-01-05_x", "2026-01-04_x"]
    assert c["ids_shown"] == "2/5"
    c = next(c for c in mod.mine(recs, max_ids=0)["candidates"] if c["bucket"] == "widget")
    assert len(c["synthesized_from"]) == 5


def test_patterns_source_axis_and_dead_field_shows_present(mod):
    recs = [prec("a"), prec("b", "CORRECTED")]
    res = mod.mine(recs)
    assert res["axes"]["source_type"] == {"present": "0/2", "buckets": {}}
    recs = [prec("a", source_validation={"sources": [{"source_type": "memory"}, {"source_type": "web_search"},
                                                     {"source_type": "memory"}]}),
            prec("b", "CORRECTED", source_validation={"sources": [{"source_id": "x"}]}),
            prec("c", source_validation=None)]
    st = mod.mine(recs)["axes"]["source_type"]
    assert st["present"] == "2/3"
    assert st["buckets"]["memory"]["total"] == 1                      # cited twice, counted once
    assert st["buckets"]["untyped"] == {"confirmed": 0, "total": 1, "pct": 0.0}


def test_patterns_horizon_missing_bins_as_session_but_not_present(mod):
    r = prec("a")
    del r["horizon"]
    h = mod.mine([r, prec("b")])["axes"]["horizon"]
    assert h["present"] == "1/2" and h["buckets"]["session"]["total"] == 1


def test_patterns_axes_match_compute_meta_and_reads_both_stages(mod, monkeypatch):
    resolved = [prec("r1"), prec("r2", "CORRECTED", horizon="long", depth=None, confidence=0.9),
                prec("tw", "CORRECTED", type="exploration")]
    archived = [prec("tw", "CONFIRMED", type="exploration"), prec("a1", "EXPIRED"),
                prec("a2", confidence=0.5, type=""), prec("a3", "CORRECTED", confidence=True)]
    fake = FakeStore(resolved=resolved, archived=archived, meta=_meta_from_compute_meta(resolved, archived))
    monkeypatch.setattr(mod, "_run", fake)
    res = mod.patterns()
    assert res["failures"] == [] and res["reconciled"] is True
    assert set(res["meta_axis_check"].values()) == {"match"}
    assert res["fetched"] == {"resolved": 3, "archived": 4}
    assert res["twins"] == {"count": 1, "outcome_differs": ["tw"]}
    assert ("pipeline-read.sh", ("--stage", "resolved")) in fake.calls
    assert ("pipeline-read.sh", ("--stage", "archived")) in fake.calls
    assert not any(name != "pipeline-read.sh" for name, _ in fake.calls)   # reads only
    monkeypatch.setattr(mod, "_run", fake)
    assert mod.main(["patterns"]) == 0


def test_patterns_axis_disagreement_exits_1(mod, monkeypatch):
    resolved = [prec("r1"), prec("r2", "CORRECTED")]
    meta = _meta_from_compute_meta(resolved, [])
    meta["accuracy"]["by_depth"]["deep"]["total"] = 9
    del meta["accuracy"]["by_type"]
    monkeypatch.setattr(mod, "_run", FakeStore(resolved=resolved, meta=meta))
    res = mod.patterns()
    assert res["reconciled"] is True
    assert res["meta_axis_check"]["depth"] == "differs on deep"
    assert res["meta_axis_check"]["type"] == "meta has no accuracy.by_type"
    assert len(res["failures"]) == 2
    monkeypatch.setattr(mod, "_run", FakeStore(resolved=resolved, meta=meta))
    assert mod.main(["patterns"]) == 1


def test_patterns_in_a_world_with_nothing_resolved_is_no_disagreement(mod, monkeypatch):
    # The meta file a new world starts with, from the script that writes it: no by_* axis block.
    seeded = (SCRIPT_DIR / "init-world.sh").read_text(encoding="utf-8").split('pipeline-meta.json" << \'EOF\'\n')[1]
    first = json.loads(seeded.split("\nEOF\n")[0])
    assert "by_depth" not in first["accuracy"]
    monkeypatch.setattr(mod, "_run", FakeStore(meta=first))
    res = mod.patterns()
    assert res["scoreable"] == 0 and res["reconciled"] is True and res["failures"] == []
    assert mod.main(["patterns"]) == 0
    # The same file over a record that is resolved is a real disagreement, and still fails.
    monkeypatch.setattr(mod, "_run", FakeStore(resolved=[prec("r1", "CORRECTED")], meta=first))
    res = mod.patterns()
    assert res["meta_axis_check"]["depth"] == "meta has no accuracy.by_depth"
    assert mod.main(["patterns"]) == 1


def test_patterns_accuracy_disagreement_and_read_failure(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(resolved=[prec("r1"), prec("r2", "CORRECTED")],
                                               meta={"accuracy": {"accuracy_pct": 80.0, "total_resolved": 5}}))
    res = mod.patterns()
    assert res["reconciled"] is False
    assert "50.0% of 2 vs 80.0% of 5" in res["failures"][0]
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"pipeline-read.sh"}))
    res = mod.patterns()
    assert len(res["failures"]) == 2 and "axes" not in res


def test_patterns_bad_flags_are_usage_errors(mod):
    for argv in (["patterns", "--min-n", "0"], ["patterns", "--max-ids", "-1"], ["patterns", "--min-n", "x"]):
        with pytest.raises(SystemExit) as e:
            mod.main(argv)
        assert e.value.code == 2


TODAY = dt.date(2026, 12, 18)


def test_heuristic_usage(mod, monkeypatch):
    heur = {
        "goal-selection-strategy.yaml": [
            {"id": "h-a", "times_applied": 7, "added": "2026-01-01"},
            {"id": "h-b", "times_applied": 0, "added": "2026-10-01"},
            {"id": "h-c", "times_applied": 0, "added": "2026-12-01"},
        ],
        "aspiration-generation-strategy.yaml": [
            {"id": "g-a", "times_applied": 2, "added": "2026-11-01"},
            {"id": "g-b", "times_applied": 0},
            {"id": "g-c", "times_applied": 5, "added": "2026-02-01T10:00:00"},
            {"id": "g-d", "times_applied": 1, "added": "2026-02-01"},
        ],
    }
    fake = FakeStore(heuristics=heur)
    monkeypatch.setattr(mod, "_run", fake)
    res = mod.heuristic_usage(TODAY)
    assert res["total"] == 7 and res["applied"] == 4
    assert [t["id"] for t in res["top"]] == ["h-a", "g-c", "g-a"]
    assert [c["id"] for c in res["retirement_candidates"]] == ["h-b"]
    assert res["undated_unused"] == ["g-b"]
    assert sorted(m["id"] for m in res["mature"]) == ["g-c", "h-a"]
    assert res["lines"][0] == "▸ Meta-heuristic usage: 4/7 applied at least once"
    assert "Retirement candidates (1): h-b" in res["lines"][2]
    assert ("meta-read.sh", ("goal-selection-strategy.yaml", "--field", "selection_heuristics", "--json")) in fake.calls
    assert ("meta-read.sh", ("aspiration-generation-strategy.yaml", "--field", "generation_heuristics", "--json")) in fake.calls


def test_staleness_boundary_is_strictly_over_30_days(mod):
    h = [{"id": "x", "times_applied": 0, "added": str(TODAY - dt.timedelta(days=30))},
         {"id": "y", "times_applied": 0, "added": str(TODAY - dt.timedelta(days=31))}]
    assert [c["id"] for c in mod.usage(h, TODAY)["retirement_candidates"]] == ["y"]


def test_heuristic_usage_read_failure_is_reported(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"meta-read.sh"}))
    res = mod.heuristic_usage(TODAY)
    assert len(res["failures"]) == 2 and res["total"] == 0
    assert mod.main(["heuristic-usage", "--today", "2026-12-18"]) == 1


def test_bad_today_is_usage_error(mod):
    with pytest.raises(SystemExit) as e:
        mod.main(["heuristic-usage", "--today", "soon"])
    assert e.value.code == 2


def test_wrapper_is_executable_and_execs_script():
    sh = SCRIPT_DIR / "reflect-self-stats.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/reflect-self-stats.py" "$@"' in sh.read_text()
