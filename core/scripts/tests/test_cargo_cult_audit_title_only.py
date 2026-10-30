""": --audit-all classes a goal as artifact-producing by its TITLE.

is_artifact_producing matched ARTIFACT_PRODUCING_KEYWORDS over the title AND the
description, and cmd_audit_all skipped every hit before scoring it. Measured
2026-10-28 over the live store: 143 of 165 pending recurring goals skipped, 22
audited; 60 of the 143 matched only in the description, where a long text holds
"report" or "sweep" by chance (guard-3233). 11 of those 60 genuinely produce an
artifact every fire and now carry the explicit `artifact_producing: true` flag.

What changed, and what each test below pins:
1. cmd_audit_all passes title_only=True. The per-goal path still matches the
   description: there a miss means an unreviewed interval auto-extend.
2. A title-classed producer is still listed when it is chronic-low, tagged
   `[artifact: <keyword>]`, so the reviewer knows its routine closes may be
   normal output.
3. The --dry-run listing printed c['proposed_interval_hours'] and raised
   KeyError on a not-overdue row, which has no such key. It now prints the
   same interval cell the table renders.

Run: py -3 -m pytest core/scripts/tests/test_cargo_cult_audit_title_only.py -v
"""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
DETECTOR_PY = CORE_SCRIPTS / "cargo-cult-detector.py"

CFG = {"multiplier": 1.5, "cap_ratio": 3.0, "chronic_hit_rate_threshold": 0.15,
       "chronic_min_runs": 8, "chronic_score_weight": 2.0}


def _load_module():
    # Loaded inside each call, as the sibling cargo-cult tests do: the
    # detector's import is not side-effect free.
    spec = importlib.util.spec_from_file_location("cargo_cult_detector_title_only",
                                                 DETECTOR_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ts(hours_ago: float) -> str:
    return (datetime.now() - timedelta(hours=hours_ago)).isoformat()


def _goal(gid, title, description="", **kw):
    g = {"id": gid, "title": title, "description": description, "recurring": True,
         "interval_hours": 24, "achievedCount": 20, "consecutive_routine": 2,
         "lastAchievedAt": _ts(72), "substantive_hits": 10, "substantive_runs": 20}
    g.update(kw)
    return g


def _run_audit(monkeypatch, goals, dry_run=False):
    """Drive cmd_audit_all with the REAL classifier, scorer and proposer."""
    mod = _load_module()
    captured: dict = {}
    monkeypatch.setattr(mod, "_recent_audit_all_batch", lambda hours: False)
    monkeypatch.setattr(mod, "discover_agents", lambda: [])
    monkeypatch.setattr(mod, "_gate_log", lambda *a, **k: None)
    monkeypatch.setattr(
        mod, "_iter_recurring_goals",
        lambda source, agent_override=None: (
            iter([({"id": "asp-001"}, g) for g in goals])
            if source == "world" else iter([])))
    monkeypatch.setattr(mod, "_load_contract_config",
                        lambda: {"contract_suppress_min_samples": 3})
    monkeypatch.setattr(mod, "source_path", lambda s: Path("nonexistent-zzz-test"))
    monkeypatch.setattr(mod, "file_idea",
                        lambda asp, src, idea: captured.update(idea) or "g-NEW")

    class Args:
        pass
    Args.dry_run = dry_run

    rc = mod.cmd_audit_all(Args(), CFG)
    return rc, captured


def _row(desc: str, goal_id: str) -> str:
    for line in desc.splitlines():
        if line.startswith(f"| {goal_id} "):
            return line
    raise AssertionError(f"row for {goal_id} not found:\n{desc}")


# ---- the classifier ----

def test_title_only_ignores_a_description_hit():
    mod = _load_module()
    monitor = {"title": "Check the agent inbox for alerts",
               "description": "If the verdict is NEW, report it and sweep the lane."}
    # Negative control: the audit's form no longer classes a monitor by its prose.
    assert mod.is_artifact_producing(monitor, title_only=True) == (False, None)
    # Positive control: the default form, which the per-goal path calls, still does.
    assert mod.is_artifact_producing(monitor) == (True, "report")


def test_title_only_still_classes_a_title_hit():
    mod = _load_module()
    producer = {"title": "Weekly archive pass over stale leaves", "description": ""}
    assert mod.is_artifact_producing(producer, title_only=True) == (True, "archive")
    assert mod.is_artifact_producing(producer) == (True, "archive")


def test_the_explicit_flag_wins_in_both_forms():
    mod = _load_module()
    flagged = {"title": "Grade every settled run", "description": "",
               "artifact_producing": True}
    unflagged = {"title": "Probe health via /reportapi/serverDetail", "description": "",
                 "artifact_producing": False}
    for title_only in (True, False):
        assert mod.is_artifact_producing(flagged, title_only=title_only) == (
            True, "artifact_producing:true")
        assert mod.is_artifact_producing(unflagged, title_only=title_only) == (False, None)


# ---- the audit ----

def test_audit_lists_a_description_only_match_and_skips_a_title_producer(monkeypatch):
    monitor = _goal("g-monitor", "Check the agent inbox for alerts",
                    "If the verdict is NEW, report it and sweep the lane.")
    producer = _goal("g-producer", "Weekly report refresh")
    rc, captured = _run_audit(monkeypatch, [monitor, producer])
    assert rc == 0
    desc = captured.get("description", "")
    assert desc, "no batch filed: the description-only monitor was skipped"
    _row(desc, "g-monitor")
    # Control: a title-classed producer that is not chronic stays out.
    assert "g-producer" not in desc, desc


def test_audit_lists_a_chronic_producer_with_its_tag(monkeypatch):
    chronic = _goal("g-chronic-producer", "Nightly sweep of temp files",
                    consecutive_routine=0, substantive_hits=1, substantive_runs=20)
    rc, captured = _run_audit(monkeypatch, [chronic])
    assert rc == 0
    row = _row(captured.get("description", ""), "g-chronic-producer")
    assert "[chronic 1/20]" in row and "[artifact: sweep]" in row, row
    assert "g-115-13513" in captured["description"], "legend for the tag missing"


def test_a_chronic_non_producer_carries_no_artifact_tag(monkeypatch):
    chronic = _goal("g-chronic-check", "Check the deploy hold timer",
                    consecutive_routine=0, substantive_hits=1, substantive_runs=20)
    rc, captured = _run_audit(monkeypatch, [chronic])
    assert rc == 0
    row = _row(captured.get("description", ""), "g-chronic-check")
    assert "[chronic 1/20]" in row and "[artifact:" not in row, row


def test_dry_run_lists_a_not_overdue_row(monkeypatch, capsys):
    # 18 h since the last close on a 36 h interval: meeting its cadence, so the
    # row has no proposed_interval_hours key.
    on_time = _goal("g-on-time", "Check the drift census", interval_hours=36,
                    lastAchievedAt=_ts(18))
    late = _goal("g-late", "Check the billing run", lastAchievedAt=_ts(72))
    rc, captured = _run_audit(monkeypatch, [on_time, late], dry_run=True)
    assert rc == 0
    assert captured == {}, "a dry run filed the batch"
    out = capsys.readouterr().out
    assert "g-on-time: 36h — (not overdue, no arrow)" in out, out
    # Control: an overdue row still prints its arrow.
    assert "g-late: 24h → 36h" in out, out
