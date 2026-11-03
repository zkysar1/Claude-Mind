"""ColdSnapshotProbe -- is the cold snapshot being taken? ()

WHAT THIS PROBE IS FOR. cold-snapshot-tick.py decides WHEN to snapshot, and every
way the snapshot goes quiet is a way that script goes quiet with it: its marker read
errors end in a fail-open `return 0`, its stuck-claim report is skipped once a claim
is older than one interval, and when the tick is never invoked nothing runs to
notice. The verdict itself (assess()) is pinned in test_cold_snapshot_tick.py; this
file pins the OBSERVER: when it polls, when it declares, when it asks for a goal, and
that it is wired to a tick that fires without anyone asking.

WHY THE TESTS LOOK LIKE THIS. Every behavioural case injects `_cold_snapshot_check`
and records whether the probe asked for filing, so a test can assert on the ABSENCE
of a poll or of a filing request and not only on emitted events. The one
unstubbed case runs the real `--check` CLI under STORAGE_BACKEND=local, which is the
only place the probe's subprocess contract meets the script it calls.
`test_probe_is_inert_under_pytest_by_default` is the load-bearing guard: the role
tests in test_agent_watchdog_worker_role.py call check() on the whole reducer set
against the REAL project root, so without it a unit-test run would read the live
store and could file a real goal (guard-1094).
"""

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from _paths import PROJECT_ROOT
except Exception:  # pragma: no cover - fallback for a detached checkout
    PROJECT_ROOT = Path(__file__).resolve().parents[3]

WD_PATH = PROJECT_ROOT / "core" / "scripts" / "agent-watchdog.py"


def _load():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_cold_snapshot_under_test", WD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wd = _load()

HEALTHY = {"op": "cold-snapshot-check", "state": "on-cadence", "healthy": True,
           "detail": "the marker was last written 7.0h ago with status=ok",
           "age_hours": 7.0}


def bad(state="overdue", **extra):
    return {"op": "cold-snapshot-check", "state": state, "healthy": False,
            "detail": f"{state} detail", "age_hours": 40.0, "interval_hours": 24.0,
            "marker_status": "ok", "marker_verdict": "ok", **extra}


def _ctx(tmp_path, role="reducer"):
    return wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                              project_root_path=PROJECT_ROOT, body_role=role)


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """A live (not inert) probe with a stubbed check.

    `probe.result` is what the stubbed check returns and `probe.calls` records, per
    call, whether the probe ASKED for filing. A poll that confirms a finding makes two
    calls: the read-only check, then the one that asks for the filing.
    """
    p = wd.ColdSnapshotProbe(_ctx(tmp_path))
    monkeypatch.setattr(p, "INERT_UNDER_PYTEST", False)
    p.result = {}
    p.calls = []

    def _stub(root, agent, file_=False, timeout=50.0):
        p.calls.append(file_)
        res = dict(p.result)
        if not file_:
            res.pop("filed", None)      # only the call that asked for filing reports one
        return res

    monkeypatch.setattr(wd, "_cold_snapshot_check", _stub)
    return p


def _poll(p, result):
    """Rewind past the interval gate, set the verdict, and run one poll."""
    if p.last_polled is not None:
        p.last_polled -= (p.INTERVAL_MIN + 1) * 60
    p.result = result
    return p.check()


# ---- guards ---------------------------------------------------------------------

def test_probe_is_inert_under_pytest_by_default(tmp_path, monkeypatch):
    p = wd.ColdSnapshotProbe(_ctx(tmp_path))

    def _forbidden(*a, **k):
        raise AssertionError("an inert probe must not run the check")

    monkeypatch.setattr(wd, "_cold_snapshot_check", _forbidden)
    assert p.check() == []
    assert p.last_polled is None


def test_polls_at_most_once_per_interval(probe):
    _poll(probe, HEALTHY)
    assert probe.check() == []
    assert len(probe.calls) == 1


def test_a_clock_stepped_backwards_re_polls_instead_of_waiting(probe):
    _poll(probe, HEALTHY)
    probe.last_polled = time.time() + 3600      # "last poll" is in the future
    probe.check()
    assert len(probe.calls) == 2


# ---- the verdict path -----------------------------------------------------------

def test_a_healthy_reading_is_silent(probe):
    assert _poll(probe, HEALTHY) == []
    assert probe.condition == "healthy"


def test_the_first_bad_reading_only_arms_the_probe(probe):
    assert _poll(probe, bad()) == []
    assert (probe.suspect, probe.strikes) == ("overdue", 1)
    assert probe.calls == [False]               # and it did not ask for a goal


def test_the_second_consecutive_bad_reading_declares_and_asks_for_the_goal(probe):
    _poll(probe, bad())
    events = _poll(probe, bad(filed={"filed": True}))
    assert probe.calls == [False, False, True]  # the check, then the call that files
    assert len(events) == 1
    ev = events[0]
    assert (ev.probe, ev.event, ev.severity) == (
        "cold-snapshot", "cold_snapshot_not_on_cadence", "critical")
    assert ev.payload["state"] == "overdue"
    assert ev.payload["filed"] == {"filed": True}
    assert "NOT ON CADENCE (overdue)" in ev.summary
    assert "Investigate filed" in ev.summary
    assert probe.last_filed is not None


def test_a_blip_between_two_bad_readings_resets_the_count(probe):
    """One unreachable-store blip per poll must not file a goal every few days."""
    _poll(probe, bad("unreadable"))
    assert _poll(probe, HEALTHY) == []
    assert _poll(probe, bad("unreadable")) == []
    assert probe.strikes == 1
    # Poll 2 read healthy, so it never asked for a filing; poll 3 starts the count
    # again and does not ask either.
    assert probe.calls == [False, False, False]
    assert probe.last_filed is None


def test_a_changed_state_restarts_the_count(probe):
    _poll(probe, bad("overdue"))
    assert _poll(probe, bad("unreadable")) == []
    assert (probe.suspect, probe.strikes) == ("unreadable", 1)
    # The first reading of a new state is never filed: the filing is asked for only
    # after the reading that confirms it, so a state that changed at that poll is not
    # filed one poll early.
    assert probe.calls == [False, False]
    events = _poll(probe, bad("unreadable", filed={"filed": True}))
    assert [e.payload["state"] for e in events] == ["unreadable"]
    assert probe.calls == [False, False, False, True]


def test_a_standing_finding_neither_re_emits_nor_re_asks_inside_the_window(probe):
    _poll(probe, bad())
    _poll(probe, bad(filed={"filed": True}))
    probe.calls.clear()
    for _ in range(3):
        assert _poll(probe, bad()) == []
    assert probe.calls == [False, False, False]
    # A different state inside the window is declared once it is confirmed, and its
    # event does not claim the episode's goal is missing: the window is still open.
    assert _poll(probe, bad("last-run-failed")) == []
    events = _poll(probe, bad("last-run-failed"))
    assert [e.payload["state"] for e in events] == ["last-run-failed"]
    assert "already handled this episode" in events[0].summary
    assert "NOT filed" not in events[0].summary
    assert probe.calls == [False] * 5                   # and nothing was re-asked


def test_a_standing_finding_asks_again_after_the_window(probe):
    """The filer's own dedup decides whether that makes a second goal (48 h, or an
    open one); the probe only re-asks so a closed goal over a still-late backup is
    not the end of the signal."""
    _poll(probe, bad())
    _poll(probe, bad(filed={"filed": True}))
    probe.last_filed -= (probe.REFILE_HOURS + 1) * 3600
    assert _poll(probe, bad(filed={"filed": False, "suppressed": "recent-duplicate"})) == []
    assert probe.calls[-1] is True
    assert probe.last_filed is not None         # a suppressed ask counts as handled


def test_a_failed_filing_is_retried_on_the_next_poll_not_after_a_day(probe, capsys):
    _poll(probe, bad())
    events = _poll(probe, bad(filed={"filed": False, "error": "gate refused"}))
    assert "Investigate NOT filed yet" in events[0].summary
    assert probe.last_filed is None
    assert "gate refused" in capsys.readouterr().err
    _poll(probe, bad(filed={"filed": True}))
    assert probe.calls[-1] is True              # asked again straight away
    assert probe.last_filed is not None


def test_an_already_open_goal_is_named_in_the_event(probe):
    _poll(probe, bad())
    events = _poll(probe, bad(filed={"filed": False, "suppressed": "recent-duplicate"}))
    assert "already open (recent-duplicate)" in events[0].summary


def test_recovery_emits_info_and_clears_the_episode(probe):
    _poll(probe, bad())
    _poll(probe, bad(filed={"filed": True}))
    events = _poll(probe, HEALTHY)
    assert [(e.event, e.severity) for e in events] == [("cold_snapshot_recovered", "info")]
    assert events[0].payload["was"] == "overdue"
    assert (probe.condition, probe.suspect, probe.strikes, probe.last_filed) == (
        "healthy", None, 0, None)


def test_an_unrunnable_check_is_reported_once_and_is_not_a_finding(probe):
    events = _poll(probe, {})
    assert [(e.event, e.severity) for e in events] == [
        ("cold_snapshot_check_unrunnable", "info")]
    assert _poll(probe, {}) == []               # quiet the second time
    assert _poll(probe, {"healthy": True}) == []  # no "state": still unrunnable, no spam
    # A healthy reading afterwards recovers silently: there was no finding to recover from.
    assert _poll(probe, HEALTHY) == []
    assert probe.condition == "healthy"


@pytest.mark.parametrize("state", ["stuck-running", "last-run-failed", "overdue",
                                   "no-marker", "unreadable"])
def test_every_unhealthy_state_the_script_can_emit_is_declared(probe, state):
    """The probe must not special-case states: each one assess() emits still pages."""
    assert _poll(probe, bad(state)) == []
    events = _poll(probe, bad(state, filed={"filed": True}))
    assert [(e.event, e.payload["state"]) for e in events] == [
        ("cold_snapshot_not_on_cadence", state)]


# ---- persistence ----------------------------------------------------------------

def test_state_round_trips_between_ticks(probe, tmp_path):
    _poll(probe, bad())
    _poll(probe, bad(filed={"filed": True}))
    saved = json.loads(json.dumps(probe.to_dict()))
    fresh = wd.ColdSnapshotProbe(_ctx(tmp_path))
    fresh.from_dict(saved)
    assert fresh.to_dict() == probe.to_dict()


@pytest.mark.parametrize("junk", [None, [], "x", {"strikes": "x", "last_polled": "y",
                                                  "condition": 3, "suspect": [], "last_filed": {}}])
def test_from_dict_tolerates_a_torn_or_foreign_state_file(tmp_path, junk):
    p = wd.ColdSnapshotProbe(_ctx(tmp_path))
    p.from_dict(junk)
    assert p.to_dict() == {"last_polled": None, "condition": None, "suspect": None,
                           "strikes": 0, "last_filed": None}


# ---- registration: reachability, not just behaviour ------------------------------

def test_registered_on_the_reducer_and_not_offered_to_workers(tmp_path):
    reducer = {p.name for p in wd.build_probes(_ctx(tmp_path, "reducer"))}
    worker = {p.name for p in wd.build_probes(_ctx(tmp_path, "worker"))}
    assert "cold-snapshot" in reducer
    assert "cold-snapshot" not in worker
    assert "cold-snapshot" not in wd.WORKER_SAFE_PROBES


def test_the_watchdog_tick_runs_ahead_of_the_cold_snapshot_tick_in_the_close_phase():
    """The claim in the probe's docstring: its poll has a line of its own, ahead of
    the tick's, so a break between them leaves the poll running. A unit-tested probe
    nobody ticks is indistinguishable from no probe (the g-115-5279 lesson)."""
    src = (PROJECT_ROOT / "core" / "scripts" / "iteration-close.sh").read_text(
        encoding="utf-8")
    lines = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    wd_i = next(i for i, ln in enumerate(lines) if "agent-watchdog.py" in ln and "--tick" in ln)
    cs_i = next(i for i, ln in enumerate(lines) if "cold-snapshot-tick.py" in ln)
    assert wd_i < cs_i
    assert "|| true" in lines[wd_i + 1] or "|| true" in lines[wd_i]   # fail-open, like its neighbours


# ---- _cold_snapshot_check: the subprocess contract ------------------------------

class _Proc:
    def __init__(self, rc, out=""):
        self.returncode, self.stdout, self.stderr = rc, out, ""


def _patch_run(monkeypatch, proc=None, exc=None, seen=None):
    def _run(cmd, **kw):
        if seen is not None:
            seen["cmd"], seen["kw"] = cmd, kw
        if exc is not None:
            raise exc
        return proc
    monkeypatch.setattr(wd.subprocess, "run", _run)


@pytest.mark.parametrize("rc", [0, 1])
def test_check_wrapper_treats_exit_0_and_1_as_a_verdict(monkeypatch, rc):
    _patch_run(monkeypatch, _Proc(rc, json.dumps(bad())))
    assert wd._cold_snapshot_check(PROJECT_ROOT, "a")["state"] == "overdue"


@pytest.mark.parametrize("proc", [_Proc(3, json.dumps(bad())), _Proc(2, ""), _Proc(0, "not json"),
                                  _Proc(0, "[]"), _Proc(0, "")])
def test_check_wrapper_returns_empty_when_the_check_could_not_run(monkeypatch, proc):
    _patch_run(monkeypatch, proc)
    assert wd._cold_snapshot_check(PROJECT_ROOT, "a") == {}


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired("x", 1), OSError("no interpreter")])
def test_check_wrapper_returns_empty_on_timeout_or_oserror(monkeypatch, exc):
    _patch_run(monkeypatch, exc=exc)
    assert wd._cold_snapshot_check(PROJECT_ROOT, "a") == {}


def test_check_wrapper_command_shape_and_file_flag(monkeypatch):
    seen = {}
    _patch_run(monkeypatch, _Proc(0, json.dumps(HEALTHY)), seen=seen)
    wd._cold_snapshot_check(PROJECT_ROOT, "agent-x")
    assert seen["cmd"][0] == sys.executable
    assert seen["cmd"][1].endswith("cold-snapshot-tick.py") and seen["cmd"][2:] == ["--check"]
    assert seen["kw"]["env"]["MIND_AGENT"] == "agent-x"
    assert seen["kw"]["timeout"] == 50.0
    wd._cold_snapshot_check(PROJECT_ROOT, "agent-x", file_=True)
    assert seen["cmd"][2:] == ["--check", "--file"]


def test_the_real_check_cli_answers_under_a_local_backend(monkeypatch):
    """The one unstubbed case: the probe's subprocess contract against the script it
    calls. A local backend has no object store, so the answer is not-applicable and
    healthy; it also proves the script imports and parses its own flags."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    res = wd._cold_snapshot_check(PROJECT_ROOT, "testagent")
    assert res.get("state") == "not-applicable"
    assert res.get("healthy") is True
