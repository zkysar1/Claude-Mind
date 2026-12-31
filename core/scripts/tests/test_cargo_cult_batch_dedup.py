""": one dedup for the batch calibration Idea, covering an open batch at any age.

Two checks guarded the batch Idea against a second filing, and both tested
creation age. recurring-close.sh skipped --audit-all while a batch it counted
as open was created in the last 24 h. The detector's _recent_audit_all_batch
skipped emission while a batch of any status was created in the last 72 h. A
batch left open past 72 h passed both, and the next routine streak filed
another on top: four in 25 days (2026-09-21..10-16). A batch closed inside the
window did not suppress either, so a new one could re-propose what the last
had just decided (g-115-11202 closed 2026-10-28T09:28; g-115-13488 was filed
2 h 15 min later).

What changed, and what each test below pins:
1. recurring-close.sh has no dedup of its own. It runs --audit-all whenever
   batch mode is on and resets the goal's streak on exit 0.
2. _recent_audit_all_batch returns (goal_id, why, source, asp_id) or None. It
   suppresses while a batch is open (any status outside BATCH_CLOSED_STATUSES)
   at any age, or was created (g-248-74) or closed within the window. The source
   and asp_id locate the batch's own queue so cmd_audit_all can refresh an OPEN
   batch in place (g-353-69); a created/closed hit is suppress-only.
3. A stamp more than CLOCK_SKEW_TOLERANCE_HOURS in the future is not fresh
   (guard-7500), so a bad clock cannot hold the batch back indefinitely.
4. A dry run is not stopped by the dedup. An agent executing the open batch
   re-runs it for current rows, and an open batch now suppresses for its whole
   life, so the dry run reports the hit and still prints the ranking.

Run: py -3 -m pytest core/scripts/tests/test_cargo_cult_batch_dedup.py -v
"""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
DETECTOR_PY = CORE_SCRIPTS / "cargo-cult-detector.py"
RECURRING_CLOSE_SH = CORE_SCRIPTS / "recurring-close.sh"

WINDOW = 72.0
CFG = {"multiplier": 1.5, "cap_ratio": 3.0, "chronic_hit_rate_threshold": 0.15,
       "chronic_min_runs": 8, "chronic_score_weight": 2.0,
       "audit_all_batch_dedup_hours": WINDOW}


def _load_module():
    # Loaded inside each call, as the sibling cargo-cult tests do: the
    # detector's import is not side-effect free.
    spec = importlib.util.spec_from_file_location("cargo_cult_detector_batch_dedup",
                                                 DETECTOR_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ts(hours_ago: float) -> str:
    return (datetime.now() - timedelta(hours=hours_ago)).replace(microsecond=0).isoformat()


def _batch(mod, gid, status, created_h, completed_h=None, title=None):
    g = {"id": gid, "title": title or mod.BATCH_AUDIT_TITLE, "status": status,
         "created_at": _ts(created_h)}
    if completed_h is not None:
        g["completed_at"] = _ts(completed_h)
    return g


def _queues(monkeypatch, mod, tmp_path, world_goals, agent_goals=()):
    """Point the scan at tmp stores: the world queue and one agent queue."""
    paths = {"world": tmp_path / "world" / "aspirations.jsonl",
             "agent": tmp_path / "agents" / "agent-x" / "aspirations.jsonl"}
    for source, goals in (("world", world_goals), ("agent", agent_goals)):
        paths[source].parent.mkdir(parents=True, exist_ok=True)
        paths[source].write_text(
            json.dumps({"id": "asp-001", "goals": list(goals)}) + "\n", encoding="utf-8")
    monkeypatch.setattr(mod, "discover_agents", lambda: ["agent-x"])
    monkeypatch.setattr(mod, "source_path",
                        lambda source, agent_override=None: paths[source])


# ---- the predicate ----

def test_an_open_batch_suppresses_past_the_window(monkeypatch, tmp_path):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [_batch(mod, "g-old-open", "pending", 80)])
    # : the hit now carries the batch's queue (source) and aspiration so
    # cmd_audit_all can refresh an OPEN batch in place.
    assert mod._recent_audit_all_batch(WINDOW) == (
        "g-old-open", "open (pending)", "world", "asp-001")


def test_a_parked_candidate_batch_suppresses_at_any_age(monkeypatch, tmp_path):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [_batch(mod, "g-parked", "candidate", 200)])
    assert mod._recent_audit_all_batch(WINDOW) == (
        "g-parked", "open (candidate)", "world", "asp-001")


def test_an_open_batch_in_an_agent_queue_suppresses(monkeypatch, tmp_path):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [],
            agent_goals=[_batch(mod, "g-agent-open", "in-progress", 90)])
    assert mod._recent_audit_all_batch(WINDOW) == (
        "g-agent-open", "open (in-progress)", "agent", "asp-001")


def test_a_batch_closed_inside_the_window_suppresses(monkeypatch, tmp_path):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path,
            [_batch(mod, "g-just-closed", "completed", 100, completed_h=10)])
    hit = mod._recent_audit_all_batch(WINDOW)
    assert hit is not None and hit[0] == "g-just-closed", hit
    assert hit[1].startswith("closed "), hit


def test_a_batch_closed_before_the_window_does_not(monkeypatch, tmp_path):
    # Control for the test above: the same record, closed 80 h ago.
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path,
            [_batch(mod, "g-long-closed", "completed", 100, completed_h=80)])
    assert mod._recent_audit_all_batch(WINDOW) is None


def test_a_closed_batch_created_inside_the_window_still_suppresses(monkeypatch, tmp_path):
    # 's clause, kept: it is what stopped three batches in 4 iterations.
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [_batch(mod, "g-skipped", "skipped", 10)])
    hit = mod._recent_audit_all_batch(WINDOW)
    assert hit is not None and hit[0] == "g-skipped", hit
    assert hit[1].startswith("created "), hit


def test_a_future_stamp_beyond_the_skew_tolerance_is_not_fresh(monkeypatch, tmp_path):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path,
            [_batch(mod, "g-skewed", "completed", 100, completed_h=-5)])
    assert mod._recent_audit_all_batch(WINDOW) is None
    # Control: a stamp inside the tolerance still reads as fresh.
    _queues(monkeypatch, mod, tmp_path,
            [_batch(mod, "g-skewed", "completed", 100, completed_h=-0.5)])
    hit = mod._recent_audit_all_batch(WINDOW)
    assert hit is not None and hit[0] == "g-skewed", hit


def test_a_zero_window_disables_the_check(monkeypatch, tmp_path):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [_batch(mod, "g-open", "pending", 1)])
    assert mod._recent_audit_all_batch(0) is None


def test_only_the_batch_title_counts(monkeypatch, tmp_path):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path,
            [_batch(mod, "g-other", "pending", 1, title="Idea: Extend interval for g-1-01")])
    assert mod._recent_audit_all_batch(WINDOW) is None


# ---- the audit ----

def _run_audit(monkeypatch, mod, dry_run=False):
    """Drive cmd_audit_all over one routine-streak goal with the REAL dedup."""
    goal = {"id": "g-streak", "title": "Check the deploy hold timer", "description": "",
            "recurring": True, "interval_hours": 24, "achievedCount": 20,
            "consecutive_routine": 2, "lastAchievedAt": _ts(72),
            "substantive_hits": 10, "substantive_runs": 20}
    filed, gate = [], []
    monkeypatch.setattr(
        mod, "_iter_recurring_goals",
        lambda source, agent_override=None: (
            iter([({"id": "asp-001"}, goal)]) if source == "world" else iter([])))
    monkeypatch.setattr(mod, "_load_contract_config",
                        lambda: {"contract_suppress_min_samples": 3})
    monkeypatch.setattr(mod, "is_artifact_producing", lambda g, **_: (False, None))
    monkeypatch.setattr(mod, "_gate_log", lambda *a, **k: gate.append(k))
    monkeypatch.setattr(mod, "file_idea",
                        lambda asp, src, idea: filed.append(idea) or "g-NEW")

    class Args:
        pass
    Args.dry_run = dry_run

    rc = mod.cmd_audit_all(Args(), CFG)
    return rc, filed, gate


def test_audit_refreshes_an_open_batch_instead_of_filing_another(monkeypatch, tmp_path, capsys):
    # : an OPEN batch no longer keeps its stale table forever. The dedup
    # finds it open, so cmd_audit_all REFRESHES it in place (append the current
    # ranking) instead of filing a duplicate. The refresh writer is
    # _append_to_batch, mocked here and tested below.
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [_batch(mod, "g-old-open", "pending", 80)])
    appended = []
    monkeypatch.setattr(
        mod, "_append_to_batch",
        lambda batch_id, source, marker, text: appended.append(
            (batch_id, source, marker, text)) or True)
    rc, filed, gate = _run_audit(monkeypatch, mod)
    assert rc == 0
    assert filed == [], "a second batch was filed on top of an open one"
    assert len(appended) == 1, "the open batch was not refreshed in place"
    batch_id, source, marker, text = appended[0]
    assert batch_id == "g-old-open", batch_id
    assert source == "world", source
    assert marker.startswith("audit-all-refresh-"), marker
    assert "Current ranking of" in text, text
    out = capsys.readouterr().out
    assert "refreshed open batch g-old-open" in out, out
    extra = gate[-1]["extra"]
    assert extra["decision_path"] == "audit-all-batch-refreshed", extra
    assert extra["batch_goal_id"] == "g-old-open", extra


def test_audit_refresh_is_a_noop_when_the_ranking_is_unchanged(monkeypatch, tmp_path, capsys):
    # The refresh marker is a digest of the ranking, so a re-run with an
    # identical ranking appends nothing (goal-field-append idempotency).
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [_batch(mod, "g-old-open", "pending", 80)])
    monkeypatch.setattr(
        mod, "_append_to_batch",
        lambda batch_id, source, marker, text: False)  # marker already present
    rc, filed, gate = _run_audit(monkeypatch, mod)
    assert rc == 0
    assert filed == []
    out = capsys.readouterr().out
    assert "current ranking already listed" in out, out
    extra = gate[-1]["extra"]
    assert extra["decision_path"] == "audit-all-refresh-noop", extra


def test_append_to_batch_runs_goal_field_append_and_reads_changed(monkeypatch, capsys):
    mod = _load_module()
    seen = []

    class _Done:
        def __init__(self, rc, out="", err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    replies = [_Done(0, '{"ok": true, "changed": true}'),
               _Done(0, '{"ok": true, "changed": false}'),
               _Done(9, "", "refusing to write: concurrent append")]

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return replies.pop(0)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    args = ("g-old-open", "world", "audit-all-refresh-1", "ROWS x")
    assert mod._append_to_batch(*args) is True      # written
    assert mod._append_to_batch(*args) is False     # marker already there
    assert mod._append_to_batch(*args) is None      # failed
    assert seen[0][1].endswith("goal-field-append.py")
    assert seen[0][2:] == ["--source", "world", "g-old-open", "description",
                           "audit-all-refresh-1", "ROWS x"]
    assert "batch append failed (rc=9)" in capsys.readouterr().err


def test_a_dry_run_still_ranks_while_a_batch_is_open(monkeypatch, tmp_path, capsys):
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path, [_batch(mod, "g-old-open", "in-progress", 80)])
    rc, filed, _ = _run_audit(monkeypatch, mod, dry_run=True)
    out = capsys.readouterr().out
    assert rc == 0 and filed == []
    assert "would NOT file: batch g-old-open is open (in-progress)" in out, out
    assert "- g-streak:" in out, out


def test_audit_files_when_the_last_batch_closed_long_ago(monkeypatch, tmp_path):
    # Positive control: the harness above can see a filing.
    mod = _load_module()
    _queues(monkeypatch, mod, tmp_path,
            [_batch(mod, "g-long-closed", "completed", 100, completed_h=80)])
    rc, filed, _ = _run_audit(monkeypatch, mod)
    assert rc == 0
    assert len(filed) == 1 and filed[0]["title"] == mod.BATCH_AUDIT_TITLE, filed


# ---- the per-goal "Extend interval" Idea ----

def test_a_closed_idea_does_not_gate_the_next_one_and_an_open_one_does():
    # The skip of closed goals is deliberate: a rebuilt streak is a new finding.
    mod = _load_module()
    title = "Idea: Extend interval for g-999-01"
    for status, gated in (("completed", None), ("skipped", None), ("expired", None),
                          ("pending", "g-1"), ("in-progress", "g-1"), ("blocked", "g-1")):
        asp = {"goals": [{"id": "g-1", "title": title, "status": status}]}
        assert mod.already_filed(asp, title) == gated, status


# ---- one check, one title ----

def test_the_title_and_its_check_live_in_the_detector_only():
    title = _load_module().BATCH_AUDIT_TITLE
    holders = sorted(p.name for p in CORE_SCRIPTS.iterdir()
                     if p.suffix in (".py", ".sh")
                     and title in p.read_text(encoding="utf-8", errors="replace"))
    assert holders == ["cargo-cult-detector.py"], holders
    close = RECURRING_CLOSE_SH.read_text(encoding="utf-8")
    assert "_recent_batch_idea" not in close
    assert '"--audit-all"' in close
