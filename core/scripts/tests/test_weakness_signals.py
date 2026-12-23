"""Tests for weakness-signals.py ( — windowed weakness deltas).

Pins the discrimination contract: ambient mass-matched guardrails (the
precheck guardrail-check inflates ~58 rules by the same amount every
iteration) must NOT flag, while a genuinely-hot guard whose delta stands
clear of the ambient median MUST. Also pins baseline seed/advance semantics,
and (item 317 of the LLM-reduction inventory) the backpressure and experience
sources, the schema gates and the run counters the script now owns.

Every run is in-process with an injected `run`: the three wrappers the script
calls (audit-schema-gate.sh, meta-backpressure.sh, experience-read.sh) are
faked, so no test reaches a daemon or a live store.
"""

import contextlib
import importlib.util
import io
import json
from datetime import datetime, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path(__file__).resolve().parents[1] / "weakness-signals.py"
_spec = importlib.util.spec_from_file_location("weakness_signals_t", SCRIPT)
ws = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ws)


def _fake_run(rollbacks=(), experiences=(), gate_rc=None, bp=None, exp=None):
    """Runner for the three wrappers. `bp`/`exp` override a reply as (rc, out, err);
    `gate_rc` maps a store name to the gate's exit code (default 0)."""
    calls = []

    def run(cmd):
        calls.append(cmd)
        joined = " ".join(str(c) for c in cmd)
        if "audit-schema-gate.sh" in joined:
            for store, rc in (gate_rc or {}).items():
                if store in joined:
                    return rc, json.dumps({"fields_missing": ["outcome_stats.total"]}), ""
            return 0, "{}", ""
        if "meta-backpressure.sh" in joined:
            return bp or (0, json.dumps({"rollback_history": list(rollbacks)}), "")
        if "experience-read.sh" in joined:
            return exp or (0, json.dumps(list(experiences)), "")
        raise AssertionError("unexpected command: " + joined)
    run.calls = calls
    return run


def _write_stores(world: Path, guards, sigs):
    world.mkdir(parents=True, exist_ok=True)
    with open(world / "guardrails.jsonl", "w", encoding="utf-8") as f:
        for g in guards:
            f.write(json.dumps(g) + "\n")
    with open(world / "pattern-signatures.jsonl", "w", encoding="utf-8") as f:
        for s in sigs:
            f.write(json.dumps(s) + "\n")


def _run(world: Path, report: Path, *extra, run=None):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ws.main(["--world-dir", str(world), "--report-path", str(report), *extra],
                     run=run or _fake_run())
    assert rc == 0
    return json.loads(buf.getvalue())


def _guard(gid, times_active, status="active"):
    return {"id": gid, "status": status, "rule": f"rule {gid}",
            "utilization": {"times_active": times_active}}


def _sig(sid, total, confirmed, status="active"):
    return {"id": sid, "status": status, "name": f"sig {sid}",
            "outcome_stats": {"total": total, "confirmed": confirmed,
                              "accuracy": (confirmed / total) if total else 0}}


def test_first_run_seeds_baseline_no_signals(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    _write_stores(world, [_guard("guard-001", 100)], [_sig("sig-001", 5, 5)])

    out = _run(world, report)

    assert out["seeded"] is True
    assert out["guardrail_signals"] == []
    assert out["signature_signals"] == []
    assert out["baseline_updated"] is True
    saved = yaml.safe_load(report.read_text(encoding="utf-8"))
    assert saved["signal_baseline"]["guardrail_times_active"]["guard-001"] == 100
    assert saved["signal_baseline"]["signature_outcomes"]["sig-001"]["total"] == 5


def test_ambient_mass_match_not_flagged_hot_guard_flagged(tmp_path):
    """58 guards gain the ambient +50; one guard gains +200 — only it flags."""
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    ambient = [_guard(f"guard-{i:03d}", 1000) for i in range(58)]
    hot = _guard("guard-hot", 1000)
    _write_stores(world, ambient + [hot], [])
    _run(world, report)  # seed

    ambient2 = [_guard(f"guard-{i:03d}", 1050) for i in range(58)]
    hot2 = _guard("guard-hot", 1200)
    _write_stores(world, ambient2 + [hot2], [])
    out = _run(world, report)

    flagged = {s["id"] for s in out["guardrail_signals"]}
    assert flagged == {"guard-hot"}
    sig = out["guardrail_signals"][0]
    assert sig["delta"] == 200
    assert out["guardrail_median_delta"] == 50


def test_uniform_ambient_yields_no_signals(tmp_path):
    """All guards move by the same ambient amount — nothing discriminates."""
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    _write_stores(world, [_guard(f"guard-{i}", 100) for i in range(10)], [])
    _run(world, report)
    _write_stores(world, [_guard(f"guard-{i}", 150) for i in range(10)], [])
    out = _run(world, report)
    assert out["guardrail_signals"] == []


def test_g115_2141_large_nonmover_majority_does_not_collapse_median(tmp_path):
    """ regression: a large NON-MOVING guardrail majority must NOT
    collapse the discrimination median to 0.

    The script computes the ambient median over NONZERO movers only (the
    `if delta > 0` filter in compute_guardrail_signals), so a uniform
    mass-matched cohort of 61 guards at +31 amid 200 non-movers has median 31
    -> threshold max(3, 2*31)=62 -> the whole uniform block is suppressed,
    while a genuinely-hot guard (+200) still clears the bar and flags.

    Contrast the reported bug's surface — /reflect Step 5.55's LLM-side
    guardrail windowing pseudocode (the pre-extraction twin of this script,
    still live on the un-reconciled upstream tree) computes the median over
    ALL guards; the non-keyword-matching majority sits at delta 0, so the
    median collapses to 0, the threshold falls to min_delta=3, and the entire
    uniform +31 block false-passes. This test pins the CORRECT (mover-cohort)
    behavior so a reconciliation-time "fix" cannot regress the script into the
    median-over-all-guards trap the goal title superficially suggests.
    """
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    movers = [_guard(f"guard-mv{i:03d}", 1000) for i in range(61)]
    hot = _guard("guard-hot", 1000)
    nonmovers = [_guard(f"guard-still{i:03d}", 500) for i in range(200)]
    _write_stores(world, movers + [hot] + nonmovers, [])
    _run(world, report)  # seed

    # Window: 61 mass-matched guards +31 (ambient noise), one genuinely-hot
    # guard +200, 200 non-keyword-matching guards +0 (the large still majority).
    movers2 = [_guard(f"guard-mv{i:03d}", 1031) for i in range(61)]
    hot2 = _guard("guard-hot", 1200)
    nonmovers2 = [_guard(f"guard-still{i:03d}", 500) for i in range(200)]
    _write_stores(world, movers2 + [hot2] + nonmovers2, [])
    out = _run(world, report)

    flagged = {s["id"] for s in out["guardrail_signals"]}
    assert flagged == {"guard-hot"}          # only the genuine outlier
    assert out["guardrail_median_delta"] == 31  # NOT 0 — non-movers excluded


def test_new_guard_since_baseline_uses_lifetime_as_window(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    _write_stores(world, [_guard("guard-old", 100)], [])
    _run(world, report)
    # old guard idle (+0); brand-new guard fires 40x since baseline
    _write_stores(world, [_guard("guard-old", 100), _guard("guard-new", 40)], [])
    out = _run(world, report)
    flagged = {s["id"] for s in out["guardrail_signals"]}
    assert flagged == {"guard-new"}


def test_signature_window_accuracy(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    # lifetime looks fine (9/10); window will be 1/4 = 0.25 -> signal
    _write_stores(world, [], [_sig("sig-w", 10, 9), _sig("sig-ok", 10, 9)])
    _run(world, report)
    _write_stores(world, [], [_sig("sig-w", 14, 10), _sig("sig-ok", 14, 13)])
    out = _run(world, report)
    ids = {s["id"] for s in out["signature_signals"]}
    assert ids == {"sig-w"}
    s = out["signature_signals"][0]
    assert s["window_total"] == 4
    assert s["window_accuracy"] == 0.25


def test_signature_below_min_outcomes_not_flagged(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    _write_stores(world, [], [_sig("sig-thin", 10, 9)])
    _run(world, report)
    _write_stores(world, [], [_sig("sig-thin", 12, 9)])  # only 2 window outcomes
    out = _run(world, report)
    assert out["signature_signals"] == []


def test_no_baseline_update_flag_preserves_window(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    _write_stores(world, [_guard("guard-a", 10)], [])
    _run(world, report)
    _write_stores(world, [_guard("guard-a", 20)], [])
    out1 = _run(world, report, "--no-baseline-update")
    assert out1["baseline_updated"] is False
    # window unchanged on the next read — baseline did not advance
    out2 = _run(world, report, "--no-baseline-update")
    assert out2["guardrail_signals"] == out1["guardrail_signals"]


def test_missing_stores_fail_open(tmp_path):
    world = tmp_path / "empty-world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    world.mkdir(parents=True)
    out = _run(world, report)
    assert out["seeded"] is True
    assert out["guardrail_signals"] == []
    assert any("guardrails.jsonl" in n for n in out["notes"])


def test_corrupt_report_not_clobbered(tmp_path):
    """Present-but-unparseable report: signals fail-open AND the file is NOT
    rewritten (fresh-eyes F-1 — a corrupt-but-recoverable report must never be
    replaced with a bare signal_baseline)."""
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    report.parent.mkdir(parents=True)
    corrupt = "weaknesses: [{unclosed\n\t: bad yaml {{{"
    report.write_text(corrupt, encoding="utf-8")
    _write_stores(world, [_guard("guard-a", 5)], [])

    out = _run(world, report)

    assert out["seeded"] is False
    assert out["baseline_updated"] is False
    assert out["guardrail_signals"] == []
    assert any("unparseable" in n for n in out["notes"])
    assert out["counters_updated"] is False  # no counter write either
    assert report.read_text(encoding="utf-8") == corrupt  # byte-identical


def test_preserves_existing_report_fields(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    report.parent.mkdir(parents=True)
    report.write_text(yaml.safe_dump({
        "last_analyzed": "2026-05-20T10:32:00",
        "analysis_count": 1,
        "weaknesses": [{"id": "wk-1", "severity": "HIGH"}],
    }), encoding="utf-8")
    _write_stores(world, [_guard("guard-a", 5)], [])
    _run(world, report)
    saved = yaml.safe_load(report.read_text(encoding="utf-8"))
    assert saved["analysis_count"] == 2  # the run counter is the script's now (one writer)
    assert saved["last_analyzed"] != "2026-05-20T10:32:00"
    assert saved["weaknesses"][0]["id"] == "wk-1"
    assert "signal_baseline" in saved


# ---------------------------------------------------------- item 317: sources --

def _ago(**kw):
    return (datetime.now() - timedelta(**kw)).isoformat(timespec="seconds")


def _rb(mc, ts=None, key="rolled_back_at"):
    row = {"meta_change_id": mc, "strategy_file": "goal-selection-strategy.yaml",
           "field": "weights.x"}
    if ts is not None:
        row[key] = ts
    return row


def _seeded(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    _write_stores(world, [_guard("guard-a", 5)], [_sig("sig-a", 5, 5)])
    return world, report


def test_backpressure_rows_filtered_by_rolled_back_at_and_grouped_into_events(tmp_path):
    """Three rows 5 s apart are ONE event; a row 15 days old is out; a row with only
    `timestamp` (guard-3459) is counted as missing and never signals."""
    world, report = _seeded(tmp_path)
    base = datetime.now() - timedelta(days=2)
    rows = [_rb("mc-1", base.isoformat(timespec="seconds")),
            _rb("mc-2", (base + timedelta(seconds=5)).isoformat(timespec="seconds")),
            _rb("mc-3", (base + timedelta(seconds=10)).isoformat(timespec="seconds")),
            _rb("mc-4", _ago(days=1)),
            _rb("mc-old", _ago(days=15)),
            _rb("mc-ts", _ago(days=1), key="timestamp"),
            _rb("mc-bad", "yesterday")]
    out = _run(world, report, run=_fake_run(rollbacks=rows))

    bp = out["backpressure"]
    assert bp["status"] == "ok"
    assert bp["rows_total"] == 7 and bp["rows_in_window"] == 4
    assert bp["rows_missing_rolled_back_at"] == 1
    assert bp["rows_unparseable_rolled_back_at"] == 1
    assert bp["events"] == 2
    ev = out["backpressure_signals"]
    assert [e["meta_change_ids"] for e in ev] == [["mc-1", "mc-2", "mc-3"], ["mc-4"]]
    assert ev[0]["n_rows"] == 3
    assert ev[0]["targets"] == ["goal-selection-strategy.yaml::weights.x"]
    # one signal per EVENT in the consumed union, not one per row
    assert [s["source"] for s in out["signals"]].count("backpressure_rollback") == 2
    assert out["n_signals"] == len(out["signals"])


def test_backpressure_gap_rule_is_a_chain_and_strict():
    now = datetime(2026, 12, 20, 12, 0, 0)
    t0 = datetime(2026, 12, 19, 8, 0, 0)
    rows = [_rb("a", t0.isoformat()),
            _rb("b", (t0 + timedelta(seconds=59)).isoformat()),
            _rb("c", (t0 + timedelta(seconds=118)).isoformat()),   # 59 s after b: chained
            _rb("d", (t0 + timedelta(seconds=178)).isoformat())]   # exactly 60 s: new event
    stats, sigs = ws.compute_backpressure(rows, now, 14, 60)
    assert [s["meta_change_ids"] for s in sigs] == [["a", "b", "c"], ["d"]]
    assert stats["events"] == 2


def test_experience_field_absent_is_reported_absent_not_zero(tmp_path):
    world, report = _seeded(tmp_path)
    recs = [{"id": f"exp-{i}", "category": "c"} for i in range(20)]
    out = _run(world, report, run=_fake_run(experiences=recs))
    e = out["experience"]
    assert e["status"] == "ok" and e["records"] == 20
    assert e["relative_advantage_present"] == 0
    assert e["field_absent"] is True
    assert e["negative"] is None          # never measured, so not "0 negative"
    assert e["signals"] == []
    assert not any("experience" in n for n in out["notes"])  # structural, not degraded


def test_experience_present_field_counts_and_clusters():
    recs = ([{"id": f"a{i}", "category": "cat-a", "relative_advantage": -0.5} for i in range(2)]
            + [{"id": "b0", "category": "cat-b", "relative_advantage": -0.2}]
            + [{"id": "ok", "category": "cat-a", "relative_advantage": 0.3},
               {"id": "txt", "category": "cat-a", "relative_advantage": "high"},
               {"id": "none", "category": "cat-a"}])
    e = ws.compute_experience(recs)
    assert e["relative_advantage_present"] == 5
    assert e["relative_advantage_non_numeric"] == 1
    assert e["field_absent"] is False and e["negative"] == 3
    assert e["signals"] == [{"source": "experience_cluster", "category": "cat-a",
                             "count": 2, "experience_ids": ["a0", "a1"]}]


def test_run_counters_bumped_once_per_run_through_the_one_write(tmp_path, monkeypatch):
    world, report = _seeded(tmp_path)
    writes = []
    real = ws._write_report

    def counting(path, rep):
        writes.append(dict(rep))
        return real(path, rep)
    monkeypatch.setattr(ws, "_write_report", counting)

    out1 = _run(world, report)
    assert out1["counters_updated"] is True and out1["analysis_count"] == 1
    out2 = _run(world, report)
    assert out2["analysis_count"] == 2
    assert len(writes) == 2   # one write per run carries baseline AND counters
    assert writes[1]["analysis_count"] == 2 and "signal_baseline" in writes[1]
    saved = yaml.safe_load(report.read_text(encoding="utf-8"))
    assert saved["analysis_count"] == 2
    assert saved["last_analyzed"] == out2["last_analyzed"]
    assert saved["weaknesses"] == []

    out3 = _run(world, report, "--no-baseline-update")
    assert out3["counters_updated"] is False
    assert len(writes) == 2
    assert yaml.safe_load(report.read_text(encoding="utf-8"))["analysis_count"] == 2


def test_failed_reads_are_reported_never_a_silent_zero(tmp_path):
    world, report = _seeded(tmp_path)
    run = _fake_run(bp=(3, "", "daemon unavailable"), exp=(0, "not json", ""))
    out = _run(world, report, run=run)
    assert out["backpressure"]["status"] == "unreadable"
    assert "daemon unavailable" in out["backpressure"]["error"]
    assert "rows_in_window" not in out["backpressure"]
    assert out["experience"]["status"] == "unreadable"
    assert "relative_advantage_present" not in out["experience"]
    assert any("backpressure source unreadable" in n for n in out["notes"])
    assert any("experience source unreadable" in n for n in out["notes"])

    # a reply of the wrong shape is a failed read too
    out = _run(world, report, run=_fake_run(bp=(0, json.dumps({"active_monitors": []}), "")))
    assert out["backpressure"]["status"] == "unreadable"
    assert any("rollback_history" in n for n in out["notes"])


def test_failed_schema_gate_lands_in_notes_and_keeps_the_baseline(tmp_path):
    world, report = _seeded(tmp_path)
    _run(world, report)  # seed
    before = yaml.safe_load(report.read_text(encoding="utf-8"))["signal_baseline"]
    _write_stores(world, [_guard("guard-a", 5)], [_sig("sig-a", 14, 5)])  # would signal
    out = _run(world, report, run=_fake_run(gate_rc={"pattern-signatures.jsonl": 1}))
    assert out["signature_signals"] == [] and out["guardrail_signals"] == []
    assert out["baseline_updated"] is False
    assert any("audit-schema-gate pattern-signatures.jsonl" in n for n in out["notes"])
    saved = yaml.safe_load(report.read_text(encoding="utf-8"))
    assert saved["signal_baseline"] == before      # window not advanced
    assert saved["analysis_count"] == 2            # the pass still counted


def test_runs_each_wrapper_once_with_the_step_arguments(tmp_path):
    world, report = _seeded(tmp_path)
    run = _fake_run()
    _run(world, report, run=run)
    joined = [" ".join(str(c) for c in cmd) for cmd in run.calls]
    assert sum("audit-schema-gate.sh" in j for j in joined) == 2
    assert any("outcome_stats.accuracy,outcome_stats.total" in j for j in joined)
    assert any("utilization.times_active" in j for j in joined)
    assert sum(j.endswith("meta-backpressure.sh status") for j in joined) == 1
    assert sum("experience-read.sh --recent 20" in j for j in joined) == 1


def test_full_cycle_step_5_55_calls_the_script_and_keeps_its_pins():
    text = (ROOT / "core" / "config" / "reflect-modes" / "full-cycle.md").read_text(encoding="utf-8")
    step = text[text.index("5.55. **Weakness Analysis"):text.index("5.7. **Meta-Reflection")]
    assert "py -3 core/scripts/weakness-signals.py --agent $MIND_AGENT" in step
    assert "window_start, notes" in step                       # vlc 4483
    for name in ("pattern_signatures", "experience", "backpressure"):   # vlc 4474
        assert name in step
    assert "HIGH" in step and "aspirations-add-goal.sh" in step         # vlc 4480
    # the script is the one writer of the counters and the baseline
    assert "analysis_count += 1" not in step
    assert "meta-backpressure.sh status" not in step
    assert "experience-read.sh" not in step
    assert "core/config/rationale/weakness-analysis.md" in step
    assert (ROOT / "core" / "config" / "rationale" / "weakness-analysis.md").is_file()


# ------------------------------------------- item 404: the weaknesses list and its write --

def _no_run(cmd):
    raise AssertionError("--update-weaknesses must call no wrapper: %s" % (cmd,))


def _update(tmp_path, report, payload, run=_no_run):
    """(rc, printed JSON) of one --update-weaknesses run; payload is written to a temp
    file as JSON, or as-is when it is a str."""
    f = tmp_path / "update.json"
    f.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ws.main(["--report-path", str(report), "--update-weaknesses", str(f)], run=run)
    return rc, json.loads(buf.getvalue())


REPORT_404 = """\
last_analyzed: '2026-12-15T21:07:44'
analysis_count: 36
notes_session_60: kept as written
weaknesses:
- id: wk-001
  type: systematic_bias
  description: bias
  severity: HIGH
  first_detected: 2026-09-23
  last_confirmed: '2026-10-27'
  times_confirmed: 13
  status: active
  remediation: {proposed: p, applied: a, goal_id: null, trend: improving}
- id: wk-007
  type: dead_end
  description: dead end
  severity: HIGH
  times_confirmed: 2
  status: active
  remediation: {proposed: null, applied: null, goal_id: g-115-8882}
- {id: wk-002, severity: MEDIUM, status: active, remediation: {goal_id: null}}
- {id: wk-003, severity: HIGH, status: retired, remediation: {goal_id: null}}
- {id: wk-004, severity: HIGH, status: active}
signal_baseline:
  captured_at: '2026-12-15T21:07:44'
  guardrail_times_active: {guard-a: 5}
  signature_outcomes: {sig-a: {total: 5, confirmed: 5}}
"""


def _report_404(tmp_path):
    report = tmp_path / "agent" / "weakness-report.yaml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(REPORT_404, encoding="utf-8")
    return report


def test_signals_run_prints_the_weaknesses_and_needs_goal(tmp_path):
    world, _ = _seeded(tmp_path)
    report = _report_404(tmp_path)
    out = _run(world, report)
    assert [w["id"] for w in out["weaknesses"]] == ["wk-001", "wk-007", "wk-002", "wk-003", "wk-004"]
    assert out["weaknesses"][0]["first_detected"] == "2026-09-23"   # a YAML date prints as text
    assert out["weaknesses"][0]["remediation"]["trend"] == "improving"
    # HIGH, active, no goal_id (a missing remediation has none); not retired, not MEDIUM
    assert out["needs_goal"] == ["wk-001", "wk-004"]
    assert not any("weaknesses" in n for n in out["notes"])

    absent = tmp_path / "other" / "weakness-report.yaml"
    out = _run(world, absent)
    assert out["weaknesses"] == [] and out["needs_goal"] == []    # absent file: the absent rule


def test_weaknesses_not_a_list_is_null_and_the_update_refuses(tmp_path):
    world, report = _seeded(tmp_path)
    report.parent.mkdir(parents=True)
    report.write_text("weaknesses: {wk-001: oops}\nanalysis_count: 3\n", encoding="utf-8")
    out = _run(world, report, "--no-baseline-update")
    assert out["weaknesses"] is None and out["needs_goal"] is None
    assert any("`weaknesses` is not a list" in n for n in out["notes"])
    before = report.read_bytes()
    rc, res = _update(tmp_path, report, {"add": [{"type": "t", "description": "d",
                                                  "evidence": {}, "severity": "LOW"}]})
    assert rc == 3 and res["written"] is False
    assert report.read_bytes() == before


def test_corrupt_report_prints_null_and_the_update_refuses(tmp_path):
    world = tmp_path / "world"
    report = tmp_path / "agent" / "weakness-report.yaml"
    report.parent.mkdir(parents=True)
    corrupt = "weaknesses: [{unclosed\n\t: bad yaml {{{"
    report.write_text(corrupt, encoding="utf-8")
    _write_stores(world, [_guard("guard-a", 5)], [])
    out = _run(world, report)
    assert out["weaknesses"] is None and out["needs_goal"] is None   # never []
    assert any("unparseable" in n for n in out["notes"])
    rc, res = _update(tmp_path, report, {"confirm": ["wk-001"]})
    assert rc == 3 and res["written"] is False and "unparseable" in res["error"]
    assert report.read_text(encoding="utf-8") == corrupt  # byte-identical


def test_update_adds_entries_with_ids_past_the_current_max(tmp_path):
    report = _report_404(tmp_path)
    ev = {"pattern_signatures": ["sig-9"], "guardrail_triggers": [],
          "experience_ids": ["exp-1"], "meta_log_entries": 2}
    rc, res = _update(tmp_path, report, {"add": [
        {"type": "regression", "description": "new one", "evidence": ev,
         "severity": "HIGH", "goal_id": "g-115-9000"},
        {"type": "stagnation", "description": "new two", "evidence": {}, "severity": "MEDIUM"}]})
    assert rc == 0 and res["written"] is True
    saved = yaml.safe_load(report.read_text(encoding="utf-8"))
    new = saved["weaknesses"][-2:]
    stamp = new[0]["first_detected"]
    assert datetime.fromisoformat(stamp)               # one timestamp, the script's clock
    born = "wk-" + stamp.replace("-", "").replace(":", "")   # wk-20261222T133328
    assert res["assigned"] == [born, born + "-2"]      # the birth time, not the next number
    assert new[0] == {"id": born, "type": "regression", "description": "new one",
                      "evidence": ev, "severity": "HIGH", "first_detected": stamp,
                      "last_confirmed": stamp, "times_confirmed": 1, "status": "active",
                      "remediation": {"proposed": None, "applied": None, "goal_id": "g-115-9000"}}
    assert new[1]["id"] == born + "-2" and new[1]["remediation"]["goal_id"] is None
    assert new[1]["status"] == "active" and new[1]["times_confirmed"] == 1

    empty = tmp_path / "e" / "weakness-report.yaml"
    rc, res = _update(tmp_path, empty, {"add": [
        {"type": "t", "description": "d", "evidence": {}, "severity": "LOW"}]})
    assert rc == 0 and len(res["assigned"]) == 1 and res["assigned"][0].startswith("wk-20")


def test_two_boxes_never_give_two_new_weaknesses_one_id():
    # Each box adds to its own copy before the two merge. The merge driver keeps both entries
    # under their ids, and an update that names a doubled id is refused whole.
    def box(stamp, description):
        mine = [{"id": "wk-002", "status": "active"}]
        entry = {"type": "regression", "description": description, "evidence": {}, "severity": "HIGH"}
        return ws.apply_update(mine, [], [entry], {}, stamp)["assigned"][0], mine
    first, one = box("2026-12-22T13:33:28", "retry storms")
    second, two = box("2026-12-22T13:40:02", "old mirrors")
    assert (first, second) == ("wk-20261222T133328", "wk-20261222T134002")
    merged = one + two[1:]
    ws.apply_update(merged, [first, second], [], {}, "2026-12-22T14:00:00")
    assert [w.get("times_confirmed") for w in merged] == [None, 2, 2]


def test_the_same_update_sent_twice_is_refused_and_an_old_one_may_come_back(tmp_path):
    report = _report_404(tmp_path)
    update = {"confirm": ["wk-001"], "add": [
        {"type": "regression", "description": "new one", "evidence": {}, "severity": "HIGH"}]}
    rc, res = _update(tmp_path, report, update)
    assert rc == 0
    after = report.read_bytes()
    rc, again = _update(tmp_path, report, update)
    assert rc == 1 and again["written"] is False and res["assigned"][0] in again["error"]
    assert report.read_bytes() == after                # the confirm was not counted twice either
    twin = {"type": "t", "description": "d", "evidence": {}, "severity": "LOW"}
    rc, res = _update(tmp_path, report, {"add": [twin, dict(twin)]})
    assert rc == 1 and "add[0]" in res["error"] and report.read_bytes() == after
    # An entry that is no longer active does not stop a new one for the same weakness.
    old = [{"id": "wk-009", "type": "t", "description": "d", "status": "addressed"}]
    assert len(ws.apply_update(old, [], [twin], {}, "2026-12-22T13:33:28")["assigned"]) == 1


def test_an_update_that_lands_during_the_signals_run_is_kept(tmp_path):
    world, _ = _seeded(tmp_path)
    report = _report_404(tmp_path)
    base, landed = _fake_run(), []

    def run(cmd):                                      # the run's own store reads take seconds
        if not landed:
            landed.append(_update(tmp_path, report, {"confirm": ["wk-001"], "add": [
                {"type": "regression", "description": "mid-run", "evidence": {}, "severity": "HIGH"}]}))
        return base(cmd)

    before = yaml.safe_load(report.read_text(encoding="utf-8"))
    out = _run(world, report, run=run)
    saved = yaml.safe_load(report.read_text(encoding="utf-8"))
    assert landed and landed[0][0] == 0 and out["counters_updated"] is True
    assert saved["weaknesses"][-1]["description"] == "mid-run"
    assert len(saved["weaknesses"]) == len(before["weaknesses"]) + 1


def test_update_confirms_and_sets_goals_merging_into_what_is_there(tmp_path):
    report = _report_404(tmp_path)
    rc, res = _update(tmp_path, report, {"confirm": ["wk-001", "wk-007"],
                                         "set_goal": {"wk-001": "g-115-9001",
                                                      "wk-004": "g-115-9002",
                                                      "wk-007": "g-115-8882"}})
    assert rc == 0 and res["confirmed"] == ["wk-001", "wk-007"] and res["assigned"] == []
    saved = {w["id"]: w for w in yaml.safe_load(report.read_text(encoding="utf-8"))["weaknesses"]}
    assert saved["wk-001"]["times_confirmed"] == 14 and saved["wk-007"]["times_confirmed"] == 3
    assert saved["wk-001"]["last_confirmed"] != "2026-10-27"
    assert saved["wk-001"]["first_detected"] == datetime(2026, 9, 23).date()   # untouched
    assert saved["wk-001"]["remediation"] == {"proposed": "p", "applied": "a",
                                              "goal_id": "g-115-9001", "trend": "improving"}
    assert saved["wk-004"]["remediation"] == {"proposed": None, "applied": None,
                                              "goal_id": "g-115-9002"}
    assert saved["wk-007"]["remediation"]["goal_id"] == "g-115-8882"   # same goal: idempotent
    assert "last_confirmed" not in saved["wk-004"]                     # not confirmed
    assert saved["wk-002"] == {"id": "wk-002", "severity": "MEDIUM", "status": "active",
                               "remediation": {"goal_id": None}}


def test_update_never_touches_the_script_owned_keys(tmp_path, monkeypatch):
    report = _report_404(tmp_path)
    before = yaml.safe_load(REPORT_404)
    writes = []
    real = ws._write_report

    def counting(path, rep):
        writes.append(path)
        return real(path, rep)
    monkeypatch.setattr(ws, "_write_report", counting)
    rc, _ = _update(tmp_path, report, {"confirm": ["wk-001"]})     # _no_run: no wrapper call
    assert rc == 0 and len(writes) == 1
    saved = yaml.safe_load(report.read_text(encoding="utf-8"))
    for key in ("signal_baseline", "last_analyzed", "analysis_count", "notes_session_60"):
        assert saved[key] == before[key]
    assert list(saved) == list(before)                              # key order kept

    rc, res = _update(tmp_path, report, {})                         # nothing to write
    assert rc == 0 and res["written"] is False and len(writes) == 1


def test_update_refuses_an_unknown_or_unsafe_id_whole(tmp_path):
    report = _report_404(tmp_path)
    before = report.read_bytes()
    add = [{"type": "t", "description": "d", "evidence": {}, "severity": "HIGH"}]
    for payload in ({"confirm": ["wk-001", "wk-404"], "add": add},     # unknown confirm
                    {"confirm": ["wk-001"], "set_goal": {"wk-999": "g-1"}},   # unknown set_goal
                    {"set_goal": {"wk-007": "g-115-1"}},             # already has another goal
                    {"confirm": ["wk-001", "wk-001"]}):              # confirmed twice
        rc, res = _update(tmp_path, report, payload)
        assert rc == 1 and res["written"] is False, payload
        assert report.read_bytes() == before, payload               # nothing half-applied


def test_update_refuses_an_unreadable_or_malformed_file(tmp_path, monkeypatch):
    report = _report_404(tmp_path)
    before = report.read_bytes()
    bad = ["not json", "[1, 2]", json.dumps({"confirm": "wk-001"}),
           json.dumps({"confirm": [], "remove": ["wk-001"]}),
           json.dumps({"add": [{"type": "t", "description": "d", "evidence": {}}]}),
           json.dumps({"add": [{"type": "t", "description": "d", "evidence": {},
                                "severity": "HIGH", "id": "wk-1"}]}),
           json.dumps({"add": [{"type": "t", "description": "d", "evidence": {},
                                "severity": "CRITICAL"}]}),
           json.dumps({"set_goal": {"wk-001": ""}})]
    for payload in bad:
        rc, res = _update(tmp_path, report, payload)
        assert rc == 2 and res["written"] is False, payload
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ws.main(["--report-path", str(report), "--update-weaknesses",
                      str(tmp_path / "missing.json")], run=_no_run)
    assert rc == 2
    assert report.read_bytes() == before

    def boom(path, rep):
        raise OSError("disk full")
    monkeypatch.setattr(ws, "_write_report", boom)
    rc, res = _update(tmp_path, report, {"confirm": ["wk-001"]})
    assert rc == 4 and res["written"] is False and "disk full" in res["error"]
    assert report.read_bytes() == before


def test_update_reads_stdin_and_feeds_the_next_signals_run(tmp_path, monkeypatch):
    world, _ = _seeded(tmp_path)
    report = _report_404(tmp_path)
    monkeypatch.setattr(ws.sys, "stdin", io.StringIO(json.dumps(
        {"set_goal": {"wk-001": "g-115-7"}, "add": [
            {"type": "regression", "description": "r", "evidence": {}, "severity": "HIGH"}]})))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ws.main(["--report-path", str(report), "--update-weaknesses", "-"], run=_no_run)
    assert rc == 0
    (new,) = json.loads(buf.getvalue())["assigned"]
    out = _run(world, report, "--no-baseline-update")
    assert out["needs_goal"] == ["wk-004", new]


def test_full_cycle_step_5_55_hands_the_weaknesses_to_the_script():
    text = (ROOT / "core" / "config" / "reflect-modes" / "full-cycle.md").read_text(encoding="utf-8")
    step = text[text.index("5.55. **Weakness Analysis"):text.index("5.7. **Meta-Reflection")]
    # A quoted heredoc: in a single-quoted echo one apostrophe of the prose breaks the call,
    # and two drop out of the text without a word.
    assert "--agent $MIND_AGENT --update-weaknesses - <<'EOF'" in step
    assert "needs_goal" in step and "set_goal" in step
    # the 150 KB report is no longer Read or Edited by hand, nor are ids or dates assigned
    assert "Read agents/<agent>/weakness-report.yaml" not in step
    assert "Edit agents/<agent>/weakness-report.yaml" not in step
    assert "wk-{next_num}" not in step and "times_confirmed += 1" not in step
