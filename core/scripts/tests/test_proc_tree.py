"""_proc_tree.run_with_tree_kill: a timeout that holds on Windows ().

The real-bash cases run on Windows only: the hang is in the _mswindows branch of
subprocess.run, so no POSIX runner can reproduce it. Each of them sleeps longer than
its assertion allows, so on unfixed code they fail instead of hanging the suite.
"""
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import _proc_tree
import predicate
from _bash_helpers import BASH

# Captured at import, before conftest's autouse guard wraps subprocess.run.
STDLIB_RUN = subprocess.run
PY = sys.executable
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the hang is Windows-only")


def test_a_stub_run_is_called_unchanged():
    seen = []
    _proc_tree.run_with_tree_kill(lambda *a, **k: seen.append((a, k)), ["x"], capture_output=True, timeout=3)
    assert seen == [((["x"],), {"capture_output": True, "timeout": 3})]


def test_off_windows_the_stdlib_run_is_used(monkeypatch):
    monkeypatch.setattr(_proc_tree, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(_proc_tree, "_run_bounded", lambda *a, **k: pytest.fail("took the Windows path"))
    out = _proc_tree.run_with_tree_kill(STDLIB_RUN, [PY, "-c", "print('ok')"], capture_output=True, timeout=60)
    assert out.stdout.strip() == b"ok"


def test_the_bounded_run_keeps_run_semantics():
    out = _proc_tree._run_bounded([PY, "-c", "import sys; sys.stdout.write(sys.stdin.read()); sys.exit(3)"],
                                  input="a\nb\n", capture_output=True, text=True, timeout=60)
    assert (out.returncode, out.stdout, out.stderr) == (3, "a\nb\n", "")
    with pytest.raises(subprocess.CalledProcessError) as err:
        _proc_tree._run_bounded([PY, "-c", "import sys; print('said'); sys.exit(2)"],
                                capture_output=True, check=True, timeout=60)
    assert err.value.returncode == 2 and err.value.stdout.strip() == b"said"
    with pytest.raises(ValueError):
        _proc_tree._run_bounded([PY, "-V"], capture_output=True, stdout=subprocess.DEVNULL, timeout=60)
    with pytest.raises(ValueError):
        _proc_tree._run_bounded([PY, "-V"], input="x", stdin=subprocess.DEVNULL, timeout=60)


def test_the_bounded_run_times_out_a_python_child():
    with pytest.raises(subprocess.TimeoutExpired):
        _proc_tree._run_bounded([PY, "-c", "import time; time.sleep(30)"], capture_output=True, timeout=2)


@windows_only
def test_a_timeout_ends_the_descendants_too(tmp_path):
    marker = tmp_path / "late"
    with pytest.raises(subprocess.TimeoutExpired):
        _proc_tree.run_with_tree_kill(STDLIB_RUN, [BASH, "-c", f"sleep 6; echo late > '{marker.as_posix()}'"],
                                      capture_output=True, timeout=2)
    time.sleep(8)
    assert not marker.exists()


@windows_only
@pytest.mark.parametrize("evaluate,extra", [
    (predicate._eval_command_succeeds, {}),
    (predicate._eval_metric_threshold, {"extract": "stdout_int", "min": 1}),
])
def test_a_hung_gate_command_times_out_at_its_budget(monkeypatch, evaluate, extra):
    monkeypatch.setattr(predicate.subprocess, "run", STDLIB_RUN)
    monkeypatch.setattr(predicate, "_command_allowed", lambda command: True)
    start = time.monotonic()
    result = evaluate({"id": "t", "command": "sleep 40", "timeout_seconds": 3, **extra})
    assert time.monotonic() - start < 20
    assert result.passed is False and result.reason == "timeout after 3s"
