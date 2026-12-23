"""Tests for evolution-trigger-check.py: fixture pipelines and state; no daemon or store is read."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "evolution-trigger-check.py"
spec = importlib.util.spec_from_file_location("evolution_trigger_check", SCRIPT)
etc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(etc)


def rec(cat, outcome, day):
    return {"category": cat, "outcome": outcome, "outcome_date": f"2026-12-{day:02d}", "stage": "resolved"}


class Runner:
    def __init__(self, resolved=(), archived=(), state=None, session=40, pipe_rc=0):
        self.resolved, self.archived, self.state, self.session, self.pipe_rc = list(resolved), list(archived), state, session, pipe_rc
        self.calls = []

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "pipeline-read.sh":
            items = self.resolved if args[1] == "resolved" else self.archived
            return subprocess.CompletedProcess([], self.pipe_rc, json.dumps(items), "")
        if script == "world-cat.sh":
            return subprocess.CompletedProcess([], 0 if self.state else 1, self.state or "", "")
        if script == "aspirations-read.sh":
            return subprocess.CompletedProcess([], 0, json.dumps({"meta": {"session_count": self.session}}), "")
        raise AssertionError(script)


def history(cat, good, bad_tail):
    rows = [rec(cat, "CONFIRMED", 1 + i % 20) for i in range(good)]
    return rows + [rec(cat, "CORRECTED", 25 + min(i, 5)) for i in range(bad_tail)]


def test_a_recent_window_drop_fires_accuracy_drop():
    # 30 confirmed then 6 corrected: whole 30/36 = 83.3%, last 10 = 4/10 = 40% -> -43.3 points
    out = etc.check(run=Runner(resolved=history("widget", 30, 6)))
    assert {f["trigger"] for f in out["fired"]} == {"accuracy_drop", "consecutive_losses"}
    drop = next(f for f in out["fired"] if f["trigger"] == "accuracy_drop")
    assert drop["category"] == "widget" and drop["value"] == -43.3 and out["clear"] == []


def test_a_short_history_does_not_fire_accuracy_drop_and_a_confirmed_tail_breaks_the_run():
    rows = [rec("a", "CORRECTED", 1), rec("a", "CORRECTED", 2), rec("a", "CORRECTED", 3), rec("a", "CONFIRMED", 4)]
    out = etc.check(run=Runner(resolved=rows))
    assert out["fired"] == [] and out["clear"] == ["accuracy_drop", "consecutive_losses"]


def test_archived_records_count_and_ordering_is_by_outcome_date():
    archived = [rec("b", "CORRECTED", 3), rec("b", "CORRECTED", 2)]
    resolved = [rec("b", "CORRECTED", 4), rec("b", "CONFIRMED", 1)]
    out = etc.check(run=Runner(resolved=resolved, archived=archived))
    assert out["fired"] == [{"trigger": "consecutive_losses", "category": "b", "value": 3, "threshold": 3}]


def test_exploration_skips_both_and_reads_nothing():
    r = Runner(resolved=history("widget", 30, 6))
    out = etc.check(exploration=True, run=r)
    assert out["skipped_exploration"] and out["fired"] == [] and r.calls == []


def test_cooldown_holds_a_fire():
    state = "triggers:\n  consecutive_losses:\n    last_fired_session: 39\n"
    rows = [rec("c", "CORRECTED", d) for d in (1, 2, 3)]
    out = etc.check(run=Runner(resolved=rows, state=state, session=40))
    assert out["fired"] == [] and out["cooling"][0]["trigger"] == "consecutive_losses"
    out = etc.check(run=Runner(resolved=rows, state=state, session=41))
    assert out["fired"] and not out["cooling"]


def test_an_unreadable_pipeline_fires_nothing_and_three_triggers_are_not_computable():
    out = etc.check(run=Runner(resolved=history("widget", 30, 6), pipe_rc=1))
    assert out["fired"] == [] and out["error"].startswith("pipeline unreadable") and out["clear"] == []
    assert set(out["not_computable"]) == {"pattern_divergence", "stale_strategy", "context_retrieval_ineffectiveness"}


def test_bad_args():
    assert etc.main(["--x"]) == 2
