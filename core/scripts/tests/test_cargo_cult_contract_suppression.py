""": cadence-aware auto-contract suppression in cargo-cult-detector.

For selection-gated recurring goals on a busy loop, the ACTUAL firing cadence
is set by selector competition, not the timer — contracting interval_hours is
INERT (cannot raise the firing rate) and only manufactures streak-break noise
plus floor-hit "Idea: Rebase original interval" treadmills (g-001-01: 25/25
recorded fires "broke"; 15+ rebase Ideas fleet-wide). The fix: before
contracting, compare the recent actual cadence (median of the last N
streak-breaks.jsonl actual_elapsed_hours) against streak_mult x interval; when
actual far exceeds interval, SKIP contraction and list the goal in ONE rolling
rebase-UP batch instead (g-353-69: the per-target Idea is retired).

Load-bearing regressions pinned here:
  - suppress path: actual >> interval skips contraction, logs SUPPRESSED,
    lists the target in the ONE rolling rebase-UP batch (appends to the pending
    batch, else files a fresh one), resets consecutive_deep
  - rolling batch (g-353-69): a target joins the PENDING batch only, never a
    claimed or closed one; a target already listed is a dedup hit; its entry
    carries the own-shard facts guard-4845 and guard-7369 make the reader
    compute; the first entry closes with the sentinel goal-field-append.py
    writes, so a later append of the same marker is a no-op
  - contract-as-today: actual ~= interval (or insufficient data) contracts
    exactly as before
  - treadmill regression: a floor-pinned selection-gated goal gets the
    rebase-UP framing, NOT the floor-hit "rebase original DOWN" framing
  - guard-487: unreadable input fails CLOSED (suppress, no counter reset —
    retry next close)

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_cargo_cult_contract_suppression.py -v
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
DETECTOR_PY = CORE_SCRIPTS / "cargo-cult-detector.py"

CONTRACT_CFG = {
    "deep_streak_contract_threshold": 3,
    "deep_streak_contract_divisor": 1.5,
    "contract_floor_ratio": 0.33,
    "contract_suppress_window": 5,
    "contract_suppress_min_samples": 3,
}
DETECTOR_CFG = {"multiplier": 1.5, "cap_ratio": 3.0}


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "cargo_cult_detector_suppression", DETECTOR_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_breaks(path: Path, goal_id: str, values, extra_lines=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for v in values:
            f.write(json.dumps({
                "timestamp": "2026-07-15T00:00:00", "goal_id": goal_id,
                "expected_interval_hours": 1.78,
                "actual_elapsed_hours": v, "processed": False,
            }) + "\n")
        for raw in extra_lines:
            f.write(raw + "\n")


def _write_source(path: Path, goal: dict, sibling_goals=()):
    asp = {"id": "asp-t", "status": "active",
           "goals": [goal, *sibling_goals]}
    path.write_text(json.dumps(asp) + "\n", encoding="utf-8")


def _mk_goal(interval=1.78, original=4.0, deep=3, goal_id="g-t-01"):
    return {
        "id": goal_id, "title": "Test recurring goal", "recurring": True,
        "status": "pending", "interval_hours": interval,
        "original_interval_hours": original, "consecutive_deep": deep,
    }


def _args(goal_id="g-t-01", dry_run=False):
    return argparse.Namespace(goal_id=goal_id, source="world",
                              dry_run=dry_run)


def _instrument(mod, tmp_src, cadence_result, ratio_result=(3.0, 5)):
    """Monkeypatch the write/IO seams; return the call recorder."""
    calls = {"contract": [], "reset": [], "filed": [], "filed_to": [],
             "appended": []}
    mod.source_path = lambda source, agent_override=None: tmp_src
    mod.update_interval_hours = (
        lambda gid, src, new, orig, had_original:
        calls["contract"].append((gid, new, orig)) or True)
    mod.reset_consecutive_deep = (
        lambda gid, src: calls["reset"].append(gid) or True)
    mod.file_idea = (
        lambda asp_id, source, idea:
        calls["filed"].append(idea)
        or calls["filed_to"].append((asp_id, source)) or "g-t-99")
    mod._load_streak_mult = lambda: 2.0
    if cadence_result is not None:
        mod._recent_actual_cadence = (
            lambda gid, window, min_samples, log_path=None: cadence_result)
    # The batch's home, and the two seams that would read this box's shard and
    # write the store: a test touches neither.
    mod.ESCALATION_ASP, mod.ESCALATION_SOURCE = "asp-home", "world"
    mod._ASP_VIA = "test"
    mod._newest_ratio_median = lambda gid, log_path=None: ratio_result
    mod._append_to_rebase_batch = (
        lambda batch_id, source, marker, text:
        calls["appended"].append((batch_id, source, marker, text)) or True)
    return calls


# ---- _recent_actual_cadence unit tests (real implementation, tmp file) ----

def test_cadence_median_over_window(tmp_path):
    mod = _load_module()
    log = tmp_path / "streak-breaks.jsonl"
    # 6 entries for the goal — window 5 keeps the LAST 5 (8..18, median 12).
    _write_breaks(log, "g-t-01", [5.5, 8, 10, 12, 14, 18])
    _write_breaks(tmp_path / "other.jsonl", "g-other", [99])
    median, status, samples = mod._recent_actual_cadence(
        "g-t-01", window=5, min_samples=3, log_path=log)
    assert status == "ok" and samples == 5
    assert median == 12

def test_cadence_filters_other_goals(tmp_path):
    mod = _load_module()
    log = tmp_path / "streak-breaks.jsonl"
    _write_breaks(log, "g-other", [99, 99, 99, 99])
    median, status, samples = mod._recent_actual_cadence(
        "g-t-01", window=5, min_samples=3, log_path=log)
    assert median is None and status == "insufficient" and samples == 0

def test_cadence_insufficient_samples(tmp_path):
    mod = _load_module()
    log = tmp_path / "streak-breaks.jsonl"
    _write_breaks(log, "g-t-01", [8, 10])
    median, status, samples = mod._recent_actual_cadence(
        "g-t-01", window=5, min_samples=3, log_path=log)
    assert median is None and status == "insufficient" and samples == 2

def test_cadence_missing_file_is_no_signal(tmp_path):
    mod = _load_module()
    median, status, samples = mod._recent_actual_cadence(
        "g-t-01", window=5, min_samples=3,
        log_path=tmp_path / "absent.jsonl")
    assert median is None and status == "insufficient" and samples == 0

def test_cadence_corrupt_line_skipped_with_warn(tmp_path, capsys):
    mod = _load_module()
    log = tmp_path / "streak-breaks.jsonl"
    _write_breaks(log, "g-t-01", [8, 10, 12], extra_lines=["{corrupt"])
    median, status, samples = mod._recent_actual_cadence(
        "g-t-01", window=5, min_samples=3, log_path=log)
    assert status == "ok" and samples == 3 and median == 10
    assert "corrupt" in capsys.readouterr().err


# ---- cmd_contract_per_goal integration (seams monkeypatched) ----

def test_suppress_fires_when_actual_far_exceeds_interval(tmp_path, capsys):
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _mk_goal(interval=4.0, original=4.0))
    calls = _instrument(mod, src, cadence_result=(10.0, "ok", 5))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    out = capsys.readouterr().out
    assert rc == 0
    assert "SUPPRESSED" in out and "regime-c selection-gated" in out
    assert calls["contract"] == []          # contraction skipped
    assert len(calls["filed"]) == 1         # ONE rolling batch filed...
    batch = calls["filed"][0]
    assert batch["title"] == mod.BATCH_REBASE_UP_TITLE
    assert "TARGET g-t-01:" in batch["description"]   # ...listing the target
    assert calls["filed_to"] == [("asp-home", "world")]
    assert calls["appended"] == []
    assert calls["reset"] == ["g-t-01"]     # counter reset (no re-trigger)

def test_contract_proceeds_when_actual_matches_interval(tmp_path, capsys):
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _mk_goal(interval=4.0, original=4.0))
    # actual 6h <= 2.0 x 4h boundary -> no suppression, contract as today.
    calls = _instrument(mod, src, cadence_result=(6.0, "ok", 5))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    assert rc == 0
    assert calls["contract"] == [("g-t-01", 2.67, 4.0)]
    assert calls["filed"] == []
    assert calls["reset"] == ["g-t-01"]

def test_contract_proceeds_on_insufficient_data(tmp_path):
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _mk_goal(interval=4.0, original=4.0))
    # No lateness evidence (goal fires on time) -> legitimate contraction.
    calls = _instrument(mod, src, cadence_result=(None, "insufficient", 1))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    assert rc == 0
    assert calls["contract"] == [("g-t-01", 2.67, 4.0)]
    assert calls["filed"] == []

# ---- fleet reading from the goal record () ----
# The per-box file holds only the running agent's late fires, so a goal whose
# closes are spread across agents reads "insufficient" there. The goal record is
# written by every closer: its lifetime average gap is the fleet's cadence.

def _on_record(goal, created_at, last_achieved_at, closes):
    goal.update(created_at=created_at, lastAchievedAt=last_achieved_at,
                achievedCount=closes)
    return goal


def test_record_cadence_suppresses_when_per_box_has_no_reading(tmp_path,
                                                                capsys):
    """ as measured 2026-11-29: 21.33h declared, 26 closes 122.7h apart."""
    for status in ("insufficient", "no-agent"):
        mod = _load_module()
        src = tmp_path / f"aspirations-{status}.jsonl"
        _write_source(src, _on_record(_mk_goal(interval=21.33, original=24.0),
                                      "2026-07-19T08:58:49",
                                      "2026-11-29T06:48:49", 26))
        calls = _instrument(mod, src, cadence_result=(None, status, 0))
        rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
        out = capsys.readouterr().out
        assert rc == 0
        assert "SUPPRESSED" in out and "122.69h" in out
        assert "26 closes on the goal record" in out
        assert calls["contract"] == []
        assert len(calls["filed"]) == 1
        assert "26 closes on the goal record" in (
            calls["filed"][0]["description"])
        assert calls["reset"] == ["g-t-01"]

def test_record_cadence_on_time_still_contracts(tmp_path):
    """A shared goal that keeps its cadence fleet-wide contracts as before."""
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    # 30 closes over 120h: 4.0h apart, inside 2.0 x 4.0h -> contract as today.
    _write_source(src, _on_record(_mk_goal(interval=4.0, original=4.0),
                                  "2026-11-01T00:00:00",
                                  "2026-11-06T00:00:00", 30))
    calls = _instrument(mod, src, cadence_result=(None, "insufficient", 0))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    assert rc == 0
    assert calls["contract"] == [("g-t-01", 2.67, 4.0)]
    assert calls["filed"] == []

def test_record_cadence_needs_the_sample_floor(tmp_path):
    """Two closes are not a reading, however far apart: contract as today."""
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _on_record(_mk_goal(interval=4.0, original=4.0),
                                  "2026-07-01T00:00:00",
                                  "2026-11-01T00:00:00", 2))
    calls = _instrument(mod, src, cadence_result=(None, "insufficient", 0))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    assert rc == 0
    assert calls["contract"] == [("g-t-01", 2.67, 4.0)]

def test_per_box_median_outranks_the_record(tmp_path):
    """The record is a fallback: a per-box median that reads on time contracts."""
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _on_record(_mk_goal(interval=4.0, original=4.0),
                                  "2026-07-01T00:00:00",
                                  "2026-11-01T00:00:00", 10))
    calls = _instrument(mod, src, cadence_result=(6.0, "ok", 5))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    assert rc == 0
    assert calls["contract"] == [("g-t-01", 2.67, 4.0)]

def test_treadmill_regression_floor_pinned_gets_rebase_up(tmp_path, capsys):
    """A floor-pinned selection-gated goal (proposed < floor AND actual >>
    interval) must get the rebase-UP Idea, NOT the floor-hit 'Rebase original
    interval' framing — the exact g-001-01 treadmill shape."""
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    # 1.78/1.5 = 1.19 < floor 1.32 (0.33 x 4.0) -> floor-pinned.
    _write_source(src, _mk_goal(interval=1.78, original=4.0))
    calls = _instrument(mod, src, cadence_result=(10.9, "ok", 5))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    out = capsys.readouterr().out
    assert rc == 0
    assert "SUPPRESSED" in out
    assert "floor HIT" not in out           # old escalation never reached
    assert calls["contract"] == []
    assert len(calls["filed"]) == 1
    assert calls["filed"][0]["title"] == mod.BATCH_REBASE_UP_TITLE
    assert "Rebase original interval" not in calls["filed"][0]["title"]
    assert "floor HIT" not in calls["filed"][0]["description"]

def test_rebase_up_dedups_against_pending_rebase_up(tmp_path, capsys):
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    pending = {"id": "g-t-77", "status": "pending",
               "title": "Idea: Rebase interval UP for g-t-01 (selection-gated)"}
    _write_source(src, _mk_goal(interval=4.0, original=4.0),
                  sibling_goals=[pending])
    calls = _instrument(mod, src, cadence_result=(10.0, "ok", 5))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    out = capsys.readouterr().out
    assert rc == 0
    assert "dedup hit" in out and "g-t-77" in out
    assert calls["filed"] == []
    assert calls["reset"] == ["g-t-01"]     # reset still happens on dedup

def test_rebase_up_dedups_against_pending_floor_hit_idea(tmp_path, capsys):
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    pending = {"id": "g-t-88", "status": "in-progress",
               "title": "Idea: Rebase original interval for g-t-01"}
    _write_source(src, _mk_goal(interval=4.0, original=4.0),
                  sibling_goals=[pending])
    calls = _instrument(mod, src, cadence_result=(10.0, "ok", 5))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    out = capsys.readouterr().out
    assert rc == 0
    assert "dedup hit" in out and "g-t-88" in out
    assert calls["filed"] == []

def test_unreadable_input_fails_closed_without_reset(tmp_path, capsys):
    """guard-487: suppression-gate input unparseable -> treat as suppressed.
    No contraction, no Idea, and NO counter reset (transient IO error retries
    on the next close via the persistent consecutive_deep counter)."""
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _mk_goal(interval=4.0, original=4.0))
    calls = _instrument(mod, src, cadence_result=(None, "unreadable", 0))
    rc = mod.cmd_contract_per_goal(_args(), DETECTOR_CFG, CONTRACT_CFG)
    out = capsys.readouterr().out
    assert rc == 0
    assert "SUPPRESSED (input unreadable)" in out and "guard-487" in out
    assert calls["contract"] == []
    assert calls["filed"] == []
    assert calls["reset"] == []             # retry semantics: counter kept

def test_suppress_dry_run_files_nothing(tmp_path, capsys):
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _mk_goal(interval=4.0, original=4.0))
    calls = _instrument(mod, src, cadence_result=(10.0, "ok", 5))
    rc = mod.cmd_contract_per_goal(_args(dry_run=True),
                                   DETECTOR_CFG, CONTRACT_CFG)
    out = capsys.readouterr().out
    assert rc == 0
    assert "SUPPRESSED" in out and "DRY-RUN" in out
    assert calls["contract"] == [] and calls["filed"] == []
    assert calls["reset"] == []


# ---- the ONE rolling rebase batch () ----

def _batch(mod, status="pending", gid="g-t-60"):
    return {"id": gid, "status": status, "title": mod.BATCH_REBASE_UP_TITLE}


def _suppressed(tmp_path, mod, siblings=(), ratio=(3.0, 5), **goal_kw):
    """A queue holding the target (+ siblings), seams instrumented, and the
    cadence far enough over the interval that suppression fires."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "aspirations.jsonl"
    _write_source(src, _mk_goal(**{"interval": 4.0, "original": 4.0, **goal_kw}),
                  sibling_goals=siblings)
    return _instrument(mod, src, cadence_result=(10.0, "ok", 5),
                       ratio_result=ratio)


def _run(mod, args=None):
    return mod.cmd_contract_per_goal(args or _args(), DETECTOR_CFG, CONTRACT_CFG)


def _load_goal_field_append():
    spec = importlib.util.spec_from_file_location(
        "goal_field_append_for_batch_test", CORE_SCRIPTS / "goal-field-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_target_is_appended_to_the_pending_batch_not_filed(tmp_path, capsys):
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod)])
    rc = _run(mod)
    out = capsys.readouterr().out
    assert rc == 0
    assert calls["filed"] == []             # no per-target filing
    assert len(calls["appended"]) == 1
    batch_id, source, marker, text = calls["appended"][0]
    assert (batch_id, source, marker) == ("g-t-60", "world", "rebase-up-g-t-01")
    assert text.startswith("TARGET g-t-01: Test recurring goal\n")
    assert "appended g-t-01 to pending batch g-t-60" in out
    assert calls["reset"] == ["g-t-01"]


@pytest.mark.parametrize("status", ["in-progress", "blocked", "completed", "skipped"])
def test_claimed_or_closed_batch_takes_no_more_targets(tmp_path, status):
    """A Body that claimed the batch decides on the entries it already read, so
    an entry appended to it could close unread: that target files a fresh one."""
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod, status)])
    assert _run(mod) == 0
    assert calls["appended"] == []
    assert [i["title"] for i in calls["filed"]] == [mod.BATCH_REBASE_UP_TITLE]


def test_target_already_listed_is_a_dedup_hit(tmp_path, capsys):
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod)])
    mod._append_to_rebase_batch = lambda *a: False   # its marker is on the batch
    rc = _run(mod)
    out = capsys.readouterr().out
    assert rc == 0
    assert "dedup hit" in out and "already listed in pending batch g-t-60" in out
    assert calls["filed"] == []
    assert calls["reset"] == ["g-t-01"]


def test_failed_append_returns_1_and_still_resets(tmp_path):
    """The counter reset does not depend on the write, as for a failed filing:
    a counter left at the threshold would re-trigger on every deep close."""
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod)])
    mod._append_to_rebase_batch = lambda *a: None
    assert _run(mod) == 1
    assert calls["filed"] == []
    assert calls["reset"] == ["g-t-01"]


def test_batch_files_on_the_escalation_home_or_the_targets_own_queue(tmp_path):
    mod = _load_module()
    calls = _suppressed(tmp_path, mod)
    assert _run(mod) == 0
    assert calls["filed_to"] == [("asp-home", "world")]
    # no home resolves: the target's own aspiration and queue, as --audit-all does
    mod = _load_module()
    calls = _suppressed(tmp_path, mod)
    mod._ASP_VIA = "fallback:none-exist"
    assert _run(mod) == 0
    assert calls["filed_to"] == [("asp-t", "world")]


def test_agent_queue_target_is_owner_qualified(tmp_path, monkeypatch):
    """An agent-queue id repeats across agents (guard-2107): the key, the marker
    and the shard the numbers came from all name the owner."""
    monkeypatch.setenv("MIND_AGENT", "alpha")
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod)])
    args = argparse.Namespace(goal_id="g-t-01", source="agent", dry_run=False)
    assert _run(mod, args) == 0
    _, _, marker, text = calls["appended"][0]
    assert marker == "rebase-up-alpha-g-t-01"
    assert text.startswith("TARGET alpha-g-t-01: ")
    assert "queue agent, aspiration asp-t" in text
    assert "on the alpha shard" in text


def test_entry_carries_the_own_shard_facts(tmp_path):
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod)],
                        interval=4.0, original=6.0)
    assert _run(mod) == 0
    text = calls["appended"][0][3]
    assert ("declared interval_hours 4h, original_interval_hours 6h; "
            "consecutive_deep 3 at trigger") in text
    assert "median 10.00h, median over the last 5 recorded streak-breaks = 2.5x declared" in text
    # 10.00h / streak_mult 2 (the instrumented value)
    assert "suppressor bound 5.00h (that median / streak_mult 2)" in text


@pytest.mark.parametrize("ratio,needle", [
    ((5.5, 5), "INSIDE [5.5, 6.6)x"),       # the band is half-open: 5.5 is in
    ((6.01, 4), "INSIDE [5.5, 6.6)x"),
    ((6.6, 5), "outside [5.5, 6.6)x"),      # and 6.6 is out
    ((3.2, 5), "outside [5.5, 6.6)x"),
    ((None, 2), "not computed (2 usable record(s) on the shard, 3 needed)"),
])
def test_entry_names_the_admission_band_verdict(tmp_path, ratio, needle):
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod)], ratio=ratio)
    assert _run(mod) == 0
    text = calls["appended"][0][3]
    assert needle in text
    assert ("do not rebase" in text) == needle.startswith("INSIDE")


def test_new_batch_states_the_guard_disposition_not_the_retired_proposal(tmp_path):
    mod = _load_module()
    calls = _suppressed(tmp_path, mod)
    assert _run(mod) == 0
    batch = calls["filed"][0]
    d = batch["description"]
    assert "Default: NO REBASE" in d and "guard-4845 clause 4" in d
    assert "guard-7369" in d and "[5.5, 6.6)x" in d
    # the per-target Idea's advice, which these two rules contradict
    assert "Proposal: rebase interval_hours" not in d
    assert d.count("TARGET g-t-01:") == 1
    assert batch["status"] == "pending" and batch["participants"] == ["agent"]
    assert batch["origin_signal"] == "idea:cargo-cult-rebase-up-batch"


def test_first_entry_closes_with_the_sentinel_goal_field_append_writes(tmp_path):
    """The later append of the same marker is a no-op only because the first
    entry carries the exact sentinel line that script tests for."""
    mod = _load_module()
    calls = _suppressed(tmp_path, mod)
    assert _run(mod) == 0
    description = calls["filed"][0]["description"]
    gfa = _load_goal_field_append()
    sentinel = gfa.sentinel_for("rebase-up-g-t-01")
    assert description.splitlines()[-1] == sentinel
    assert gfa.has_sentinel_line(description, sentinel)


def test_dry_run_names_the_write_and_makes_none(tmp_path, capsys):
    mod = _load_module()
    calls = _suppressed(tmp_path, mod, siblings=[_batch(mod)])
    asp = {"id": "asp-t", "goals": []}
    rc = mod._file_rebase_up_idea(asp, "asp-t", "world", "g-t-01", "Test goal",
                                  4.0, 10.0, 5, 3, 2.0, True)
    out = capsys.readouterr().out
    assert rc == 0
    assert "DRY-RUN — would append to pending batch g-t-60" in out
    assert "TARGET g-t-01: Test goal" in out
    mod = _load_module()
    calls_none = _suppressed(tmp_path / "b", mod)   # no batch in this queue
    rc = mod._file_rebase_up_idea(asp, "asp-t", "world", "g-t-01", "Test goal",
                                  4.0, 10.0, 5, 3, 2.0, True)
    assert rc == 0
    assert "DRY-RUN — would file a new batch on asp-home" in capsys.readouterr().out
    for c in (calls, calls_none):
        assert c["appended"] == [] and c["filed"] == []


# ---- _append_to_rebase_batch / _pending_rebase_batch / _newest_ratio_median ----

def test_append_wrapper_runs_goal_field_append_and_reads_changed(monkeypatch, capsys):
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
    args = ("g-t-60", "world", "rebase-up-g-t-01", "TARGET x")
    assert mod._append_to_rebase_batch(*args) is True      # written
    assert mod._append_to_rebase_batch(*args) is False     # marker already there
    assert mod._append_to_rebase_batch(*args) is None      # failed
    cmd = seen[0]
    assert cmd[1].endswith("goal-field-append.py")
    assert cmd[2:] == ["--source", "world", "g-t-60", "description",
                       "rebase-up-g-t-01", "TARGET x"]
    assert "batch append failed (rc=9)" in capsys.readouterr().err


def test_pending_batch_finder_takes_only_a_pending_batch(tmp_path):
    mod = _load_module()
    src = tmp_path / "aspirations.jsonl"
    title = mod.BATCH_REBASE_UP_TITLE
    asp_a = {"id": "asp-a", "goals": [
        {"id": "g-a-1", "title": title, "status": "completed"}]}
    asp_b = {"id": "asp-b", "goals": [
        {"id": "g-b-1", "title": title, "status": "in-progress"},
        {"id": "g-b-2", "title": title, "status": "pending"},
        {"id": "g-b-3", "title": "Batch: something else", "status": "pending"}]}
    src.write_text(json.dumps(asp_a) + "\n{corrupt\n\n" + json.dumps(asp_b) + "\n",
                   encoding="utf-8")
    mod.source_path = lambda source, agent_override=None: src
    assert mod._pending_rebase_batch("world") == ("asp-b", "g-b-2")
    mod.source_path = lambda source, agent_override=None: tmp_path / "absent.jsonl"
    assert mod._pending_rebase_batch("world") is None

    def _unbound(source, agent_override=None):
        raise mod.SourceUnavailable("MIND_AGENT unbound")

    mod.source_path = _unbound
    assert mod._pending_rebase_batch("agent") is None


def _write_ratio_breaks(path: Path, rows):
    path.write_text("".join(json.dumps({
        "timestamp": ts, "goal_id": gid, "expected_interval_hours": exp,
        "actual_elapsed_hours": act}) + "\n" for ts, gid, exp, act in rows),
        encoding="utf-8")


def test_ratio_median_takes_the_newest_by_timestamp_not_file_order(tmp_path):
    mod = _load_module()
    log = tmp_path / "streak-breaks.jsonl"
    # The two OLD low ratios sit LAST in the file: a file-order window of 5
    # would read them and answer 4.0, outside the admission band.
    _write_ratio_breaks(log, [
        ("2026-07-05T00:00:00", "g-t-01", 4, 24),     # 6.0
        ("2026-07-06T00:00:00", "g-t-01", 4, 24.8),   # 6.2
        ("2026-07-07T00:00:00", "g-t-01", 4, 24),     # 6.0
        ("2026-07-08T00:00:00", "g-t-01", 4, 23.2),   # 5.8
        ("2026-07-09T00:00:00", "g-t-01", 4, 24),     # 6.0
        ("2026-07-01T00:00:00", "g-t-01", 4, 4),      # 1.0
        ("2026-07-02T00:00:00", "g-t-01", 4, 8),      # 2.0
        ("2026-07-10T00:00:00", "g-other", 4, 400),   # another goal's record
    ])
    median, n = mod._newest_ratio_median("g-t-01", log_path=log)
    assert n == 5 and median == pytest.approx(6.0)


def test_ratio_median_divides_each_record_by_its_own_expected_interval(tmp_path):
    """The interval changed inside the window (16 -> 10.67): every record is a
    6.0x ratio against the interval it was written under, but would read 9.0x
    against the current one."""
    mod = _load_module()
    log = tmp_path / "streak-breaks.jsonl"
    _write_ratio_breaks(log, [
        ("2026-07-01T00:00:00", "g-t-01", 16, 96),
        ("2026-07-02T00:00:00", "g-t-01", 16, 96),
        ("2026-07-03T00:00:00", "g-t-01", 10.67, 64.02),
    ])
    median, n = mod._newest_ratio_median("g-t-01", log_path=log)
    assert n == 3 and median == pytest.approx(6.0, rel=1e-3)


def test_ratio_median_needs_enough_usable_records(tmp_path):
    mod = _load_module()
    log = tmp_path / "streak-breaks.jsonl"
    _write_ratio_breaks(log, [
        ("2026-07-01T00:00:00", "g-t-01", 4, 24),
        ("2026-07-02T00:00:00", "g-t-01", 4, 24),
        ("2026-07-03T00:00:00", "g-t-01", None, 24),    # no expected: not usable
        ("2026-07-04T00:00:00", "g-t-01", 4, 0),        # no elapsed time: not usable
    ])
    assert mod._newest_ratio_median("g-t-01", log_path=log) == (None, 2)


def test_ratio_median_unreadable_shard_is_no_median(tmp_path):
    mod = _load_module()
    assert mod._newest_ratio_median("g-t-01", log_path=tmp_path / "absent.jsonl") == (None, 0)
    assert mod._newest_ratio_median("g-t-01", log_path=tmp_path) == (None, 0)   # a directory
