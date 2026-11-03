"""Pin  outcome 3: the watchdog reports a sleep-containing bash child of
claude that is older than an hour.

The shell that runs a Bash call carries the whole command text in its command line, so
a ``while ...; do sleep 20; done`` that never ends is a shell child of claude with
``sleep`` in its argv for as long as it lives. The wedged pane cannot tick its own
watchdog, so the probe is box-level (any Body on the box reads the same /proc) and sits
in WORKER_SAFE_PROBES.

Three layers: the /proc scan against a fabricated /proc (every exclusion pinned), the
probe's report-once behaviour, and one live run against real processes (a copy of bash
named ``claude`` as the parent), which is the layer that caught the first draft counting
age on /proc/uptime. Inside an LXD container that file is the container's uptime while
``starttime`` is counted from host boot, so every age came out about -8000 s.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load_watchdog():
    spec = importlib.util.spec_from_file_location("agent_watchdog_sleep_child", CORE_SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()

HZ = 100
SLEEP_LOOP = "while true; do sleep 20; done"


def _stat(pid, comm, ppid, start_ticks):
    """A /proc/<pid>/stat line: starttime is field 22, so 17 fields sit between ppid and it."""
    return "%d (%s) S %d %s %d 0 0\n" % (pid, comm, ppid, " ".join(["0"] * 17), start_ticks)


def _proc(tmp_path, procs):
    """procs: [(pid, comm, ppid, start_seconds, cmdline_or_None)] -> a fabricated /proc root."""
    root = tmp_path / "proc"
    root.mkdir()
    for pid, comm, ppid, start_s, cmdline in procs:
        d = root / str(pid)
        d.mkdir()
        (d / "stat").write_text(_stat(pid, comm, ppid, int(start_s * HZ)), encoding="utf-8")
        if cmdline is not None:
            (d / "cmdline").write_bytes(cmdline.replace(" ", "\0").encode("utf-8") + b"\0")
    (root / "self").mkdir()  # non-numeric entries are skipped
    return root


def _scan(root, now_boot=10_000.0):
    return WD.sleep_shell_children_of_claude(proc_root=root, clk_tck=HZ, now_boot=now_boot)


# --------------------------------------------------------------------------- the stat parser


def test_stat_fields_are_read_after_the_last_closing_paren(tmp_path):
    (tmp_path / "stat").write_text(_stat(7, "weird (name) x", 3, 4242), encoding="utf-8")
    assert WD._proc_stat_fields(tmp_path) == ("weird (name) x", 3, 4242)


@pytest.mark.parametrize("text", ["", "no parens here", "1 (a) S", "1 (a) S x y"])
def test_a_stat_line_it_cannot_read_is_none(tmp_path, text):
    (tmp_path / "stat").write_text(text, encoding="utf-8")
    assert WD._proc_stat_fields(tmp_path) is None


def test_a_missing_stat_file_is_none(tmp_path):
    assert WD._proc_stat_fields(tmp_path / "nope") is None


# --------------------------------------------------------------------------- the scan


def test_a_sleep_loop_shell_under_claude_is_found_with_its_age(tmp_path):
    root = _proc(tmp_path, [
        (100, "claude", 1, 500, None),
        (101, "bash", 100, 1000, "/bin/bash -c eval '%s'" % SLEEP_LOOP),
    ])
    rows = _scan(root, now_boot=8200.0)
    assert rows == [{"pid": 101, "ppid": 100, "started": 1000 * HZ, "age_seconds": 7200, "polls_process_table": False}]


def test_the_windows_spelling_of_claude_counts_as_a_parent(tmp_path):
    root = _proc(tmp_path, [(100, "claude.exe", 1, 0, None), (101, "bash", 100, 10, "bash -c sleep 5; true")])
    assert [r["pid"] for r in _scan(root)] == [101]


@pytest.mark.parametrize("shell", ["bash", "sh", "dash", "zsh", "ksh"])  # allow-bare-bash: shell NAMES for a fabricated /proc, never executed
def test_every_common_shell_counts(tmp_path, shell):
    root = _proc(tmp_path, [(100, "claude", 1, 0, None), (101, shell, 100, 10, "%s -c sleep 5; true" % shell)])
    assert [r["pid"] for r in _scan(root)] == [101]


def test_the_oldest_comes_first(tmp_path):
    root = _proc(tmp_path, [
        (100, "claude", 1, 0, None),
        (101, "bash", 100, 9000, "bash -c sleep 5; true"),
        (102, "bash", 100, 1000, "bash -c sleep 5; true"),
        (103, "bash", 100, 5000, "bash -c sleep 5; true"),
    ])
    assert [r["pid"] for r in _scan(root)] == [102, 103, 101]


@pytest.mark.parametrize("name,procs", [
    ("parent_is_not_claude", [(100, "node", 1, 0, None), (101, "bash", 100, 10, "bash -c sleep 5; true")]),
    ("child_is_not_a_shell", [(100, "claude", 1, 0, None), (101, "python3", 100, 10, "python3 -c sleep")]),
    ("the_sleep_process_itself", [(100, "claude", 1, 0, None), (101, "sleep", 100, 10, "sleep 5")]),
    ("shell_without_sleep", [(100, "claude", 1, 0, None), (101, "bash", 100, 10, "bash -c ls -la")]),
    ("sleep_only_inside_a_longer_word", [(100, "claude", 1, 0, None), (101, "bash", 100, 10, "bash -c sleeper insomnia")]),
    ("grandchild_not_child", [(100, "claude", 1, 0, None), (101, "bash", 100, 10, "bash"), (102, "bash", 101, 10, "bash -c sleep 5; true")]),
    ("cmdline_unreadable", [(100, "claude", 1, 0, None), (101, "bash", 100, 10, None)]),
    ("no_claude_at_all", [(101, "bash", 1, 10, "bash -c sleep 5; true")]),
])
def test_what_is_not_a_sleeping_shell_child_of_claude_is_left_out(tmp_path, name, procs):
    assert _scan(_proc(tmp_path, procs)) == [], name


def test_the_command_text_is_never_returned_only_whether_it_names_pgrep(tmp_path):
    secret = "TOKEN-4f9a-do-not-record"
    root = _proc(tmp_path, [
        (100, "claude", 1, 0, None),
        (101, "bash", 100, 10, "bash -c export K=%s; while pgrep -f x; do sleep 5; done" % secret),
        (102, "bash", 100, 10, "bash -c export K=%s; while true; do sleep 5; done" % secret),
    ])
    rows = _scan(root)
    assert {r["pid"]: r["polls_process_table"] for r in rows} == {101: True, 102: False}
    assert secret not in repr(rows)


def test_no_proc_means_no_rows_not_an_error(tmp_path):
    assert WD.sleep_shell_children_of_claude(proc_root=tmp_path / "absent", clk_tck=HZ, now_boot=1.0) == []


# --------------------------------------------------------------------------- the threshold


def test_the_threshold_is_one_hour_by_default(monkeypatch):
    monkeypatch.delenv("AGENT_WATCHDOG_SLEEP_CHILD_SECONDS", raising=False)
    assert WD._sleep_child_threshold() == 3600.0


def test_a_valid_override_is_honoured(monkeypatch):
    monkeypatch.setenv("AGENT_WATCHDOG_SLEEP_CHILD_SECONDS", "90")
    assert WD._sleep_child_threshold() == 90.0


@pytest.mark.parametrize("raw", ["", "   ", "abc", "0", "-5", "inf", "nan", "1e999"])
def test_a_malformed_override_falls_back_rather_than_disabling_the_probe(monkeypatch, raw):
    monkeypatch.setenv("AGENT_WATCHDOG_SLEEP_CHILD_SECONDS", raw)
    assert WD._sleep_child_threshold() == 3600.0


# --------------------------------------------------------------------------- the probe


class _Ctx:
    """Minimal stand-in: the probe reads no context state."""


def _row(pid=101, started=1000 * HZ, age=7200, polls=False):
    return {"pid": pid, "ppid": 100, "started": started, "age_seconds": age, "polls_process_table": polls}


def _probe(monkeypatch, rows):
    monkeypatch.delenv("AGENT_WATCHDOG_SLEEP_CHILD_SECONDS", raising=False)
    holder = {"rows": rows}
    monkeypatch.setattr(WD, "sleep_shell_children_of_claude", lambda: holder["rows"])
    probe = WD.SleepChildProbe(_Ctx())
    return probe, holder


def test_a_shell_past_the_threshold_is_one_critical_event(monkeypatch):
    probe, _ = _probe(monkeypatch, [_row(age=93600, polls=True)])
    events = probe.check()
    assert len(events) == 1
    event = events[0]
    assert (event.probe, event.event, event.severity) == ("sleep-child", "sleep_child_wedged", "critical")
    assert event.payload == {"pid": 101, "ppid": 100, "age_seconds": 93600, "threshold_seconds": 3600,
                             "polls_process_table": True}
    assert "26.0 h" in event.summary and "kill 101" in event.summary and "guard-1238" in event.summary


def test_the_summary_does_not_claim_pgrep_when_the_command_never_names_it(monkeypatch):
    probe, _ = _probe(monkeypatch, [_row(age=7200, polls=False)])
    assert "guard-1238" not in probe.check()[0].summary


def test_a_shell_under_the_threshold_is_not_reported(monkeypatch):
    probe, _ = _probe(monkeypatch, [_row(age=3599)])
    assert probe.check() == []


def test_the_threshold_is_inclusive_at_exactly_one_hour(monkeypatch):
    probe, _ = _probe(monkeypatch, [_row(age=3600)])
    assert len(probe.check()) == 1


def test_a_wedge_that_lasts_is_reported_once_not_every_tick(monkeypatch):
    probe, holder = _probe(monkeypatch, [_row(age=7200)])
    assert len(probe.check()) == 1
    holder["rows"] = [_row(age=7800)]
    assert probe.check() == []
    holder["rows"] = [_row(age=8400)]
    assert probe.check() == []


def test_the_report_survives_a_restart_through_tick_state(monkeypatch):
    first, _ = _probe(monkeypatch, [_row(age=7200)])
    assert len(first.check()) == 1
    second, _ = _probe(monkeypatch, [_row(age=7800)])
    second.from_dict(first.to_dict())
    assert second.check() == []


def test_a_recycled_pid_is_a_new_episode(monkeypatch):
    probe, holder = _probe(monkeypatch, [_row(pid=101, started=1000 * HZ, age=7200)])
    assert len(probe.check()) == 1
    holder["rows"] = []
    assert probe.check() == []
    holder["rows"] = [_row(pid=101, started=9000 * HZ, age=7300)]  # same pid, later start time
    assert len(probe.check()) == 1


def test_two_wedged_shells_are_two_events(monkeypatch):
    probe, _ = _probe(monkeypatch, [_row(pid=101), _row(pid=102, started=2000 * HZ)])
    assert sorted(e.payload["pid"] for e in probe.check()) == [101, 102]


@pytest.mark.parametrize("state", [None, {}, {"reported": None}, {"reported": "x"}, {"reported": {"a": "b"}}, [1]])
def test_from_dict_tolerates_a_torn_state(monkeypatch, state):
    probe, _ = _probe(monkeypatch, [])
    probe.from_dict(state)
    assert probe.reported == {} and probe.check() == []


# --------------------------------------------------------------------------- registration


def _ctx(role, tmp_path):
    return WD.WatchdogContext(agent_name="a", agent_dir=tmp_path, project_root_path=PROJECT_ROOT, body_role=role)


def test_the_probe_is_box_level_so_a_worker_registers_it_too(tmp_path):
    assert "sleep-child" in WD.WORKER_SAFE_PROBES
    for role in ("worker", "reducer"):
        assert "sleep-child" in {p.name for p in WD.build_probes(_ctx(role, tmp_path))}


# --------------------------------------------------------------------------- live: real processes


@pytest.mark.skipif(not sys.platform.startswith("linux") or not hasattr(time, "CLOCK_BOOTTIME") or shutil.which("bash") is None,
                    reason="needs /proc, CLOCK_BOOTTIME and bash")
def test_a_real_sleeping_shell_under_a_process_named_claude_is_found_with_a_sane_age(tmp_path):
    """A copy of bash named ``claude`` is the parent, so its comm is ``claude``. Age must be
    seconds, not -8000: that is what counting on /proc/uptime gives inside an LXD container."""
    fake_claude = tmp_path / "claude"
    shutil.copy(shutil.which("bash"), fake_claude)
    try:
        parent = subprocess.Popen([str(fake_claude), "-c", "bash -c 'sleep 30; true' & wait"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except PermissionError:
        pytest.skip("tmp is mounted noexec")
    try:
        deadline = time.time() + 10
        found = []
        while time.time() < deadline and not found:
            found = [r for r in WD.sleep_shell_children_of_claude() if r["ppid"] == parent.pid]
            time.sleep(0.1)
        assert found, "the sleeping child of the fake claude was not found"
        time.sleep(1.2)
        row = [r for r in WD.sleep_shell_children_of_claude() if r["ppid"] == parent.pid][0]
        assert 1 <= row["age_seconds"] < 60, row
        assert row["polls_process_table"] is False
    finally:
        os.killpg(parent.pid, signal.SIGKILL)
        parent.wait()
