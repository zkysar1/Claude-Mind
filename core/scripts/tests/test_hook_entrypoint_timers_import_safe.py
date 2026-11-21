"""test_hook_entrypoint_timers_import_safe.py -- four hook entrypoints arm their 10 s self-destruct
timer only when run as a script (g-115-4312).

The timer calls os._exit(0). Armed at import, it killed the importing pytest process with no
traceback and exit status 0, which run-full-suite reports as `INVALID (contended)`. Two of the four
also called a function the sys module does not have, so they never fired at all.

Each case runs in a subprocess with threading.Timer replaced by a recorder, so nothing here waits 10 s
and nothing here can exit the test interpreter.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPTS = ["context-reads.py", "context-budget-status.py", "consolidation-precheck.py",
           "overflow-queue-append.py"]

_IMPORT = """
import importlib.util, sys, threading
armed = []
class _Rec:
    def __init__(self, *a, **k):
        armed.append(a)
        self.daemon = False
    def start(self):
        pass
threading.Timer = _Rec
import os
sys.path.insert(0, os.path.dirname(sys.argv[1]))   # as when the script runs: its own dir is on sys.path
spec = importlib.util.spec_from_file_location("hook_under_test", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print("ARMED=%d" % len(armed))
"""

_RUN_AS_MAIN = """
import runpy, sys, threading
class _Armed(BaseException):
    pass
class _Boom:
    def __init__(self, *a, **k):
        raise _Armed(a)
threading.Timer = _Boom
sys.argv = [sys.argv[1]]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except _Armed as e:
    print("ARMED_AT_MAIN delay=%s" % (e.args[0][0],))
"""


def _run(code: str, script: str) -> str:
    r = subprocess.run([sys.executable, "-I", "-c", code, str(CORE_SCRIPTS / script)],
                       capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                       cwd=str(CORE_SCRIPTS))
    return r.stdout + r.stderr


@pytest.mark.parametrize("script", SCRIPTS)
def test_importing_the_module_arms_no_timer(script):
    out = _run(_IMPORT, script)
    assert "ARMED=0" in out, out[-800:]


@pytest.mark.parametrize("script", SCRIPTS)
def test_running_it_as_a_script_still_arms_the_ten_second_timer(script):
    out = _run(_RUN_AS_MAIN, script)
    assert "ARMED_AT_MAIN delay=10" in out, out[-800:]


def test_no_hook_entrypoint_calls_the_missing_sys_function():
    for script in SCRIPTS:
        assert "sys._exit" not in (CORE_SCRIPTS / script).read_text(encoding="utf-8"), script
