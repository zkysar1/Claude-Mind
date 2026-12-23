"""Tests for pipeline-dashboard.py (the boot report's pipeline numbers)."""

import importlib.util
import json
import subprocess
from datetime import datetime
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "pipeline-dashboard.py"
WRAPPER = ROOT / "core" / "scripts" / "pipeline-dashboard.sh"
BOOT = ROOT / ".claude" / "skills" / "boot" / "SKILL.md"

spec = importlib.util.spec_from_file_location("pipeline_dashboard", SCRIPT)
pd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pd)

NOW = datetime(2026, 12, 18, 12, 0, 0)


def rec(i, outcome=None, category="a", resolved_at=None, outcome_date=None,
        confidence=0.7, formed="2026-12-01", resolves_by=None):
    r = {"id": i, "formed_date": formed, "category": category, "confidence": confidence}
    if outcome:
        r["outcome"] = outcome
    if resolved_at:
        r["resolved_at"] = resolved_at
    if outcome_date:
        r["outcome_date"] = outcome_date
    if resolves_by:
        r["resolves_by"] = resolves_by
    return r


def fake_run(stages):
    def run(cmd):
        stage = cmd[cmd.index("--stage") + 1]
        val = stages.get(stage, [])
        if isinstance(val, tuple):
            return val
        return 0, json.dumps(val), ""
    return run


def test_stage_counts_and_oldest():
    out = pd.build({"discovered": [rec("d1", formed="2026-12-10"), rec("d2", formed="2026-11-02")],
                    "active": [rec("a1")]}, NOW)
    assert out["stages"]["discovered"] == {"count": 2, "oldest": "2026-11-02"}
    assert out["stages"]["active"]["count"] == 1
    assert out["stages"]["archived"] == {"count": 0, "oldest": None}


def test_archive_copy_wins_and_counts_once():
    live = rec("h1", "CORRECTED", resolved_at="2026-12-17T10:00:00")
    arch = rec("h1", "CONFIRMED", resolved_at="2026-12-17T10:00:00")
    out = pd.build({"resolved": [live], "archived": [arch]}, NOW)
    assert out["accuracy"]["overall"] == {"confirmed": 1, "total": 1, "pct": 100.0}


def test_only_confirmed_and_corrected_score():
    recs = [rec("a", "CONFIRMED"), rec("b", "CORRECTED"), rec("c", "EXPIRED"),
            rec("d", "UNRESOLVABLE")]
    out = pd.build({"resolved": recs}, NOW)
    assert out["accuracy"]["overall"]["total"] == 2
    assert out["accuracy"]["not_scoreable"] == 2


def test_last5_trend_and_dropping():
    recs = []
    for k in range(10):
        outcome = "CONFIRMED" if k < 6 else "CORRECTED"
        recs.append(rec("h%02d" % k, outcome, resolved_at="2026-12-%02dT09:00:00" % (k + 1)))
    out = pd.build({"resolved": recs}, NOW)
    acc = out["accuracy"]
    assert acc["last_5"] == {"confirmed": 1, "total": 5, "pct": 20.0}
    assert acc["last_10"]["pct"] == 60.0
    assert acc["trend"] == "declining"
    assert acc["dropping"] is True


def test_trend_none_without_outcomes():
    out = pd.build({}, NOW)
    assert out["accuracy"]["trend"] is None
    assert out["accuracy"]["dropping"] is False
    assert out["calibration"] == {"verdict": None, "n": 0}


def test_week_window_uses_resolved_at_then_outcome_date():
    recs = [
        rec("in1", "CONFIRMED", resolved_at="2026-12-15T08:00:00"),
        rec("out1", "CONFIRMED", resolved_at="2026-12-01T08:00:00"),
        rec("in2", "CORRECTED", outcome_date="2026-12-16"),
        rec("edge", "CONFIRMED", outcome_date="2026-12-11"),
        rec("nodate", "CONFIRMED"),
    ]
    wk = pd.build({"resolved": recs}, NOW)["accuracy"]["this_week"]
    assert (wk["confirmed"], wk["total"]) == (1, 2)
    assert wk["unplaceable"] == 1
    assert wk["undated"] == 1


def test_resolved_at_beats_outcome_date():
    r = rec("x", "CONFIRMED", resolved_at="2026-12-01T08:00:00", outcome_date="2026-12-17")
    wk = pd.build({"resolved": [r]}, NOW)["accuracy"]["this_week"]
    assert wk["total"] == 0


def test_month_window():
    recs = [rec("a", "CONFIRMED", resolved_at="2026-11-25T00:00:00"),
            rec("b", "CONFIRMED", resolved_at="2026-10-01T00:00:00")]
    mo = pd.build({"resolved": recs}, NOW)["accuracy"]["this_month"]
    assert mo["total"] == 1


def test_by_category_best_worst_strengths_weaknesses():
    recs = ([rec("a%d" % i, "CONFIRMED", "alpha") for i in range(4)]
            + [rec("b%d" % i, "CORRECTED", "beta") for i in range(3)]
            + [rec("g1", "CONFIRMED", "gamma"), rec("g2", "CORRECTED", "gamma")]
            + [rec("n1", "CONFIRMED", None)])
    acc = pd.build({"resolved": recs}, NOW)["accuracy"]
    cats = [c["category"] for c in acc["by_category"]]
    assert cats[0] == "alpha" and cats[-1] == "beta"
    assert acc["best"] == "alpha" and acc["worst"] == "beta"
    assert "alpha" in acc["strengths"] and "(none)" in acc["strengths"]
    assert acc["weaknesses"] == ["beta"]
    assert "gamma" not in acc["strengths"] + acc["weaknesses"]


def test_calibration_verdicts():
    over = [rec("a", "CONFIRMED", confidence=0.9), rec("b", "CORRECTED", confidence=0.9)]
    assert pd.build({"resolved": over}, NOW)["calibration"]["verdict"] == "overconfident"
    under = [rec("a", "CONFIRMED", confidence=0.5), rec("b", "CONFIRMED", confidence=0.5)]
    assert pd.build({"resolved": under}, NOW)["calibration"]["verdict"] == "underconfident"
    well = [rec("a", "CONFIRMED", confidence=0.55), rec("b", "CORRECTED", confidence=0.55)]
    cal = pd.build({"resolved": well}, NOW)["calibration"]
    assert cal["verdict"] == "well-calibrated" and cal["n"] == 2


def test_calibration_skips_missing_confidence():
    recs = [rec("a", "CONFIRMED", confidence=None), rec("b", "CONFIRMED", confidence=True),
            rec("c", "CORRECTED", confidence=0.6)]
    cal = pd.build({"resolved": recs}, NOW)["calibration"]
    assert cal["n"] == 1 and cal["hit_rate"] == 0.0


def test_active_sorted_and_resolving_48h():
    act = [rec("late", resolves_by="2027-01-30"),
           rec("today", resolves_by="2026-12-18"),
           rec("soon", resolves_by="2026-12-19T20:00:00"),
           rec("past", resolves_by="2026-12-10"),
           rec("none")]
    out = pd.build({"active": act}, NOW)
    assert [a["id"] for a in out["active"]] == ["past", "today", "soon", "late", "none"]
    assert sorted(out["resolving_48h"]) == ["soon", "today"]


def test_stale_discovered():
    disc = [rec("old", formed="2026-12-01"), rec("new", formed="2026-12-15"),
            rec("bad", formed="not a date")]
    assert pd.build({"discovered": disc}, NOW)["stale_discovered"] == ["old"]


def test_dashboard_reads_every_stage():
    seen = []

    def run(cmd):
        seen.append(cmd[cmd.index("--stage") + 1])
        return 0, "[]", ""
    out = pd.dashboard(run=run, now=NOW)
    assert seen == list(pd.STAGES)
    assert out["errors"] == []


def test_stage_errors_are_listed_and_count_empty():
    run = fake_run({"active": (3, "", "boom"), "resolved": (0, "{not json", ""),
                    "archived": (0, '{"a": 1}', ""),
                    "discovered": [rec("d1"), "junk"]})
    out = pd.dashboard(run=run, now=NOW)
    assert len(out["errors"]) == 3
    assert any("active rc=3" in e for e in out["errors"])
    assert out["stages"]["discovered"]["count"] == 1


def test_run_exception_is_an_error_not_a_crash():
    def run(cmd):
        raise OSError("no bash")
    out = pd.dashboard(run=run, now=NOW)
    assert len(out["errors"]) == len(pd.STAGES)


def test_main_prints_one_json_line(monkeypatch, capsys):
    monkeypatch.setattr(pd, "dashboard", lambda: {"stages": {}, "errors": []})
    assert pd.main([]) == 0
    assert json.loads(capsys.readouterr().out) == {"stages": {}, "errors": []}


def test_main_fails_open(monkeypatch, capsys):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(pd, "dashboard", boom)
    assert pd.main([]) == 0
    assert "pipeline-dashboard failed" in json.loads(capsys.readouterr().out)["errors"][0]


def test_wrapper_shape():
    text = WRAPPER.read_text()
    assert "_paths.sh" in text and 'cd "$PROJECT_ROOT"' in text
    assert 'exec python3 "$CORE_ROOT/scripts/pipeline-dashboard.py"' in text
    assert WRAPPER.stat().st_mode & 0o111


def test_wrapper_runs_end_to_end():
    p = subprocess.run([BASH, WRAPPER.as_posix()], capture_output=True, text=True, cwd=str(ROOT),
                       timeout=120)
    assert p.returncode == 0
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert "errors" in out


def test_boot_step2_reads_the_dashboard():
    text = BOOT.read_text()
    assert "pipeline-dashboard.sh" in text
    for gone in ("pipeline-read.sh --counts", "pipeline-read.sh --accuracy",
                 "pipeline-read.sh --stage active", "pipeline-read.sh --stage discovered"):
        assert gone not in text
