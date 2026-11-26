"""domain-suite-gate ends a Windows runner's whole tree with a kill-on-close Job Object ().

The Windows branch cannot run for real on this Linux suite, so each case drives the REAL gate code through the two
seams it exposes, _is_windows() (the platform branch) and _kernel32() (the Win32 surface), with a recorder standing
in for kernel32 (rb-12761: a platform branch the Linux suite never takes hides defects, so take it). The recorder
reads back what the gate handed it, so a wrong flag, class, handle or order is a red test and not a shrug.

What this cannot show is that Windows honours the calls. The same shape was measured on the owner's desktop
(world/scripts/billing_accuracy_guard.py _kill_on_close_job, 2026-11-07, rb-101179); a run of the gate itself on
Windows is the goal's remaining step.
"""

from __future__ import annotations

import ctypes
import importlib.util
import os
import shutil
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "domain-suite-gate.py"


def _load():
    spec = importlib.util.spec_from_file_location("domain_suite_gate_job", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPT.parent))
    spec.loader.exec_module(mod)
    return mod


gate = _load()


class FakeK32:
    """Records every call and returns the handles a working kernel32 would."""

    JOB, PROC = 1001, 2002

    def __init__(self, job=JOB, handle=PROC, set_ok=1, assign_ok=1):
        self.calls = []
        self._job, self._handle, self._set_ok, self._assign_ok = job, handle, set_ok, assign_ok
        self.limit_flags_seen = None

    def CreateJobObjectW(self, attrs, name):
        self.calls.append(("CreateJobObjectW", attrs, name))
        return self._job

    def OpenProcess(self, access, inherit, pid):
        self.calls.append(("OpenProcess", access, inherit, pid))
        return self._handle

    def SetInformationJobObject(self, job, info_class, info, size):
        obj = getattr(info, "_obj", None)  # ctypes.byref(x)._obj is x
        self.limit_flags_seen = obj.Basic.LimitFlags if obj is not None else None
        self.calls.append(("SetInformationJobObject", job, info_class, size))
        return self._set_ok

    def AssignProcessToJobObject(self, job, handle):
        self.calls.append(("AssignProcessToJobObject", job, handle))
        return self._assign_ok

    def CloseHandle(self, handle):
        self.calls.append(("CloseHandle", handle))
        return 1

    def names(self):
        return [c[0] for c in self.calls]


class FakeProc:
    pid = 4242


def test_the_platform_branch_follows_os_name():
    assert gate._is_windows() is (os.name == "nt")


def test_the_job_struct_layout_is_the_windows_sdk_layout():
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        pytest.skip("the offsets below are the 64-bit layout from the SDK headers")
    assert ctypes.sizeof(gate._JobBasic) == 64
    assert ctypes.sizeof(gate._JobIo) == 48
    assert ctypes.sizeof(gate._JobExtended) == 144
    assert gate._JobBasic.LimitFlags.offset == 16
    assert gate._JobExtended.Io.offset == 64
    assert gate._JobExtended.ProcessMemoryLimit.offset == 112
    assert gate._JobExtended.PeakJobMemoryUsed.offset == 136


def test_the_runner_is_put_in_a_kill_on_close_job_with_exactly_these_calls(monkeypatch):
    k32 = FakeK32()
    monkeypatch.setattr(gate, "_kernel32", lambda: k32)
    close = gate._kill_on_close_job(FakeProc())
    assert callable(close)
    assert k32.names() == ["CreateJobObjectW", "OpenProcess", "SetInformationJobObject",
                           "AssignProcessToJobObject", "CloseHandle"]
    assert k32.calls[1] == ("OpenProcess", 0x0101, False, 4242)  # SET_QUOTA | TERMINATE on the runner's pid
    assert k32.calls[2][2] == 9  # JobObjectExtendedLimitInformation
    assert k32.calls[2][3] == ctypes.sizeof(gate._JobExtended)
    assert k32.limit_flags_seen == 0x2000  # kill-on-close, and nothing else
    assert k32.calls[3] == ("AssignProcessToJobObject", FakeK32.JOB, FakeK32.PROC)
    assert k32.calls[4] == ("CloseHandle", FakeK32.PROC)  # the process handle goes; the JOB handle stays open
    assert ("CloseHandle", FakeK32.JOB) not in k32.calls


def test_close_ends_the_job_once_however_often_it_is_called(monkeypatch):
    k32 = FakeK32()
    monkeypatch.setattr(gate, "_kernel32", lambda: k32)
    close = gate._kill_on_close_job(FakeProc())
    close()
    close()
    close()
    assert k32.calls.count(("CloseHandle", FakeK32.JOB)) == 1


@pytest.mark.parametrize("kwargs", [{"job": 0}, {"handle": 0}, {"set_ok": 0}, {"assign_ok": 0}])
def test_a_refused_step_returns_none_says_why_and_leaks_no_job_handle(monkeypatch, capsys, kwargs):
    k32 = FakeK32(**kwargs)
    monkeypatch.setattr(gate, "_kernel32", lambda: k32)
    assert gate._kill_on_close_job(FakeProc()) is None
    assert "no kill-on-close job" in capsys.readouterr().err
    if kwargs.get("job", 1):  # a job was made, so it must have been closed and not leaked
        assert ("CloseHandle", FakeK32.JOB) in k32.calls


def test_a_host_without_kernel32_fails_open_with_the_reason(capsys):
    if hasattr(ctypes, "WinDLL"):
        pytest.skip("this host has kernel32; the refused-step cases cover its failures")
    assert gate._kill_on_close_job(FakeProc()) is None
    assert "no kill-on-close job (AttributeError" in capsys.readouterr().err


def _scripts(tmp_path, body):
    d = tmp_path / "scripts"
    d.mkdir()
    (d / gate.RUNNER_HOOK).write_text("#!/usr/bin/env bash\n" + body + "\n")
    return d


@pytest.fixture
def quiet_gate(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "RETAINED_LOG_DIR", tmp_path / "retained")
    monkeypatch.setattr(gate, "TERM_GRACE_SECONDS", 2)
    return tmp_path


def _record_job_and_rmtree(monkeypatch, events, job_result="closer"):
    def fake_job(proc):
        events.append(("job", proc.pid, proc.poll() is None))
        return (lambda: events.append(("close",))) if job_result == "closer" else None

    real_rmtree = shutil.rmtree

    def recording_rmtree(*args, **kwargs):
        events.append(("rmtree",))
        return real_rmtree(*args, **kwargs)

    monkeypatch.setattr(gate, "_is_windows", lambda: True)
    monkeypatch.setattr(gate, "_kill_on_close_job", fake_job)
    monkeypatch.setattr(gate.shutil, "rmtree", recording_rmtree)


def test_on_windows_the_job_is_asked_for_the_live_runner_and_closed_after_a_timeout(quiet_gate, monkeypatch):
    events = []
    _record_job_and_rmtree(monkeypatch, events)
    rc, _tail, _failing, _retained, _lines = gate.run_suite(_scripts(quiet_gate, "sleep 30"), 1, "g-test")
    assert rc is None  # the run timed out
    kinds = [e[0] for e in events]
    assert kinds.count("job") == 1 and events[0][2] is True  # asked while the runner was still alive
    assert kinds.count("close") == 1
    assert kinds.index("close") < kinds.index("rmtree")  # the tree ends before its runtime dir is removed


def test_on_windows_a_clean_run_still_closes_the_job(quiet_gate, monkeypatch):
    events = []
    _record_job_and_rmtree(monkeypatch, events)
    rc, *_ = gate.run_suite(_scripts(quiet_gate, "echo '[1/1] PASS x.sh'"), 30, "g-test")
    assert rc == 0
    kinds = [e[0] for e in events]
    assert kinds.count("job") == 1 and kinds.count("close") == 1
    assert kinds.index("close") < kinds.index("rmtree")


def test_on_windows_a_run_whose_job_could_not_be_made_still_completes(quiet_gate, monkeypatch):
    events = []
    _record_job_and_rmtree(monkeypatch, events, job_result=None)
    rc, *_ = gate.run_suite(_scripts(quiet_gate, "echo '[1/1] PASS x.sh'"), 30, "g-test")
    assert rc == 0
    assert [e[0] for e in events].count("close") == 0


def test_off_windows_the_job_path_is_never_taken(quiet_gate, monkeypatch):
    monkeypatch.setattr(gate, "_is_windows", lambda: False)
    monkeypatch.setattr(gate, "_kill_on_close_job", lambda proc: pytest.fail("a job was asked for off Windows"))
    rc, *_ = gate.run_suite(_scripts(quiet_gate, "echo '[1/1] PASS x.sh'"), 30, "g-test")
    assert rc == 0
