""": precondition-defer-recheck evaluates the eligible goals' predicates
concurrently and applies the clears serially, with the same report as before.

Measured 2026-11-11 (alpha, cc-08, 20 cores, load 19-35): a dry run with the
predicate caches emptied took 85.8 and 86.3 s, of which 71.5 s was the 107
predicates evaluated one after another (58.4 s command_succeeds, one probe alone
36.7 s). The medium battery's stage cap is 180 s and the lane has been seen at
125-212 s on four boxes, so the evaluation had to overlap. The risk of overlapping
is a different one: a report whose rows are in the wrong order, or whose rows carry
another goal's verdict, or a clear that fires while evaluation is still running.

Coverage contract:
  1. Serial (--workers 1) and concurrent (--workers 4) runs over a queue that
     exercises every branch (clearable, failing, partial, free-form, uncovered
     gate, ineligible by status / by age / by defer prefix) emit the SAME JSON,
     with real predicates and no stubs.
  2. Evaluations really overlap, up to --workers and no further; --workers 1 and
     --workers 0 run one at a time.
  3. A goal that finishes last still lands in its queue position with its own
     verdict (rows are never matched by completion order).
  4. An exception from one goal's evaluation reaches the caller in both modes;
     nothing is swallowed to keep the pool going.
  5. Every clear happens after every evaluation has finished, in queue order.
  6. A goal with no structured predicates never reaches evaluate_all.

Hermetic: _read_goals is monkeypatched (no daemon, no live store),
--metrics-log "" disables the metrics JSONL. No world/meta writes.

Run: STORAGE_BACKEND=local py -3 -m pytest \
    core/scripts/tests/test_precondition_defer_recheck_parallel_eval.py -v
"""
import datetime as dt
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from predicate import PredicateResult  # noqa: E402


def load_module():
    """Import precondition-defer-recheck.py (hyphen in name blocks plain import)."""
    spec = importlib.util.spec_from_file_location(
        "precondition_defer_recheck_parallel_eval_module",
        SCRIPT_DIR / "precondition-defer-recheck.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = load_module()

_PASSING_PATH = str(Path(__file__).resolve())
_ABSENT_PATH = "/nonexistent-g115-11949-fixture/absent-*.marker"


def _pc(pid, passes):
    """A real, deterministic structured predicate: file_check on a path that
    exists (passes) or cannot exist (fails)."""
    return {"type": "file_check", "id": pid,
            "path": _PASSING_PATH if passes else _ABSENT_PATH,
            "condition": "exists"}


def _goal(goal_id, preconditions=None, *, hours_old=5.0, status="pending",
          reason="precondition_unmet: fixture"):
    # No goal id in the default defer text: the uncovered-gate guard ()
    # refuses to clear a defer that names a gate none of the predicates mentions.
    set_at = (dt.datetime.now() - dt.timedelta(hours=hours_old)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    g = {"id": goal_id, "status": status, "defer_reason": reason,
         "defer_reason_set_at": set_at}
    if preconditions is not None:
        g["verification"] = {"preconditions": preconditions}
    return g


def _run_main(monkeypatch, capsys, goals, *extra_argv):
    """Drive main() in-process with _read_goals monkeypatched. Returns parsed JSON."""
    def fake_read_goals(source):
        if source != "world":
            return []
        out = []
        for g in goals:
            g = dict(g)
            g["_source"] = "world"
            g["_aspiration_id"] = "asp-test"
            out.append(g)
        return out

    monkeypatch.setattr(M, "_read_goals", fake_read_goals)
    monkeypatch.setattr(sys, "argv", [
        "precondition-defer-recheck.py",
        "--max-age-hours", "2",
        "--metrics-log", "",   # disable metrics JSONL — hermetic
        *extra_argv,
    ])
    assert M.main() == 0
    return json.loads(capsys.readouterr().out)


class _Probe:
    """Stands in for evaluate_all: records how many calls overlap, can delay one
    goal, can raise for one goal, and logs start/end/clear events in order."""

    def __init__(self, delay=0.0, per_goal_delay=None, boom_on=None, passes=False):
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.delay = delay
        self.per_goal_delay = per_goal_delay or {}
        self.boom_on = boom_on
        self.passes = passes
        self.events = []

    def __call__(self, struct_pcs, mode="all", include_skippable=True):
        pid = struct_pcs[0]["id"]
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.events.append(("start", pid))
        try:
            time.sleep(self.per_goal_delay.get(pid, self.delay))
            if pid == self.boom_on:
                raise RuntimeError("probe blew up: " + pid)
            return [PredicateResult(passed=self.passes, type="file_check",
                                    predicate_id=pid, reason="stub " + pid)]
        finally:
            with self.lock:
                self.active -= 1
                self.events.append(("end", pid))

    def note_clear(self, source, goal_id):
        with self.lock:
            self.events.append(("clear", goal_id))
        return True, None


def _numbered_queue(n, passes=False):
    return [_goal("g-test-%d" % i, [_pc("pc-%d" % i, passes)]) for i in range(n)]


def _mixed_queue():
    return [
        _goal("g-test-pass-1", [_pc("pc-p1", True)]),
        _goal("g-test-fail-1", [_pc("pc-f1", False)]),
        _goal("g-test-pass-2", [_pc("pc-p2", True), _pc("pc-p3", True)]),
        _goal("g-test-free-form"),   # no structured predicates at all
        # every predicate passes, but the defer text names a gate none of them mentions
        _goal("g-test-uncovered", [_pc("pc-u1", True)],
              reason="precondition_unmet: also waits on g-999-99"),
        _goal("g-test-partial", [_pc("pc-m1", True), _pc("pc-m2", False)]),
        _goal("g-test-done", [_pc("pc-d1", True)], status="completed"),
        _goal("g-test-young", [_pc("pc-y1", True)], hours_old=0.5),
        _goal("g-test-plain-defer", [_pc("pc-x1", True)], reason="waiting on a person"),
    ]


def test_serial_and_concurrent_runs_emit_identical_reports(monkeypatch, capsys):
    serial = _run_main(monkeypatch, capsys, _mixed_queue(), "--workers", "1")
    concurrent = _run_main(monkeypatch, capsys, _mixed_queue(), "--workers", "4")
    # The serial report pins what the sweep decides; the concurrent one must equal it.
    assert (serial["scanned"], serial["eligible"], serial["evaluated"]) == (9, 6, 5)
    assert serial["skipped_free_form"] == 1
    assert serial["skipped_uncovered_gate"] == 1
    assert serial["uncovered_gate_goals"] == ["g-test-uncovered"]
    assert serial["would_clear"] == ["g-test-pass-1", "g-test-pass-2"]
    assert [d["goal_id"] for d in serial["details"]] == [
        "g-test-pass-1", "g-test-fail-1", "g-test-pass-2", "g-test-free-form",
        "g-test-uncovered", "g-test-partial"]
    assert concurrent == serial


def test_evaluations_overlap_up_to_the_worker_count(monkeypatch, capsys):
    probe = _Probe(delay=0.2)
    monkeypatch.setattr(M, "evaluate_all", probe)
    _run_main(monkeypatch, capsys, _numbered_queue(8), "--workers", "4")
    assert 2 <= probe.max_active <= 4, probe.max_active


@pytest.mark.parametrize("workers", ["1", "0", "-3"])
def test_one_worker_or_fewer_runs_one_goal_at_a_time(monkeypatch, capsys, workers):
    probe = _Probe(delay=0.05)
    monkeypatch.setattr(M, "evaluate_all", probe)
    data = _run_main(monkeypatch, capsys, _numbered_queue(4), "--workers", workers)
    assert probe.max_active == 1
    assert data["evaluated"] == 4


def test_rows_keep_queue_order_when_the_first_goal_finishes_last(monkeypatch, capsys):
    probe = _Probe(per_goal_delay={"pc-0": 0.4})
    monkeypatch.setattr(M, "evaluate_all", probe)
    data = _run_main(monkeypatch, capsys, _numbered_queue(8), "--workers", "4")
    # pc-0 really did finish after the others, or this test proves nothing.
    ends = [pid for kind, pid in probe.events if kind == "end"]
    assert ends[-1] == "pc-0", ends
    assert [d["goal_id"] for d in data["details"]] == ["g-test-%d" % i for i in range(8)]
    for i, row in enumerate(data["details"]):
        assert [fp["id"] for fp in row["failing_predicates"]] == ["pc-%d" % i]


@pytest.mark.parametrize("workers", ["1", "4"])
def test_an_exception_from_one_goal_reaches_the_caller(monkeypatch, capsys, workers):
    monkeypatch.setattr(M, "evaluate_all", _Probe(boom_on="pc-3"))
    monkeypatch.setattr(M, "_read_goals",
                        lambda source: [dict(g, _source="world", _aspiration_id="asp-test")
                                        for g in _numbered_queue(6)] if source == "world" else [])
    monkeypatch.setattr(sys, "argv", ["precondition-defer-recheck.py", "--max-age-hours", "2",
                                      "--metrics-log", "", "--workers", workers])
    with pytest.raises(RuntimeError, match="pc-3"):
        M.main()


def test_clears_happen_after_every_evaluation_and_in_queue_order(monkeypatch, capsys):
    probe = _Probe(delay=0.1, passes=True)
    monkeypatch.setattr(M, "evaluate_all", probe)
    monkeypatch.setattr(M, "_clear_defer", probe.note_clear)
    data = _run_main(monkeypatch, capsys, _numbered_queue(6, passes=True),
                     "--apply", "--workers", "4")
    kinds = [kind for kind, _ in probe.events]
    first_clear = kinds.index("clear")
    assert "start" not in kinds[first_clear:] and "end" not in kinds[first_clear:], probe.events
    assert [gid for kind, gid in probe.events if kind == "clear"] == [
        "g-test-%d" % i for i in range(6)]
    assert data["cleared"] == 6
    assert data["would_clear"] == ["g-test-%d" % i for i in range(6)]


def test_goals_without_structured_predicates_never_reach_evaluate_all(monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("evaluate_all called for a goal with no structured predicates")

    monkeypatch.setattr(M, "evaluate_all", must_not_run)
    assert M._evaluate_goals([], 4) == []
    assert M._evaluate_goals([[], []], 4) == [[], []]
    assert M._evaluate_goals([[], []], 1) == [[], []]
