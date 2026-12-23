"""Mutation-proof test for the  fix: the three cadence/seen stamp
scripts must route their stamp through the shared daemon-backed writer
(`_wm_stamp.wm_set_checked`) instead of a private `subprocess.run(wm.py set,
timeout=10)` with a swallowed `except Exception`.

WHAT THE DEFECT WAS. Each of scar-tissue-check.py,
completed-not-closed-triage.py and guardrail-protocol-conflict-check.py carried
its own `_wm_set(slot, value)` that shelled to `wm.py set` with timeout=10 and
`except Exception: print(one stderr line)`. The stamp is the script's cadence /
seen record, so a stamp that did not land made the next precheck treat the
cadence as crossed again and RE-FIRE the findings (observed 2026-11-19:
scar-tissue double-post). The swallowed-exception shape is the class rb-922
names: silent fail-open exceptions in subprocess wrappers mask broken
integrations.

THE THREE LOAD-BEARING ASSERTIONS, in the order a reviewer would check them:

  1. NO PRIVATE SHELL-OUT REMAINS. Each of the three scripts must no longer
     shell to `wm.py set` itself — the string "wm.py" must not appear in its
     `_wm_set` body, and the body must route through `_wm_stamp.wm_set_checked`.
     A regression back to the private helper fails this.

  2. A FAILED WRITE SURFACES, NOT SWALLOWS. With the daemon write failing and
     the read-back showing the value did NOT land, `wm_set_checked` must raise
     (non-zero exit), print a diagnostic, and append an execution-diary line —
     not print one stderr line and return quietly.

  3. A LATE LANDING DOES NOT RE-POST. With the write raising but the read-back
     showing the value DID land, `wm_set_checked` must return True WITHOUT
     raising — the read-back separates "did not land" from "landed late", so a
     second run does not re-post findings the first run already posted.

MUTATION PROOF (run against the pre-fix baseline to see it turn red):
`py -3 -m pytest core/scripts/tests/test_wm_stamp_g115_15318.py -q` passes
green with the fix; swapping in a pre-fix `_wm_set` (the private shell-out)
fails assertion 1, and a pre-fix `wm_set_checked` (swallow-and-return) fails
assertion 2.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))


def _load(name, mod_name):
    spec = importlib.util.spec_from_file_location(
        mod_name, str(_SCRIPTS / name))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ─────────────────── a fake _rt with a controllable daemon ───────────────────

class _FakeRt:
    """Stand-in for _rt with scripted write/read-back behaviour.

    write_raises: if set, the write path raises this (simulating a timeout or
    daemon outage). landed: what wm_read returns (the value actually in the
    store after the write attempt).
    """

    def __init__(self, write_raises=None, landed=None):
        self.write_raises = write_raises
        self.landed = landed
        self.write_calls = []
        self.read_calls = []

    def rt_call(self, method, path, query=None, body=None, headers=None):
        self.write_calls.append((method, path, query, body))
        if self.write_raises is not None:
            raise self.write_raises
        return ""

    def wm_read(self, slot=None, as_json=True):
        self.read_calls.append(slot)
        if self.landed is None:
            return ""
        return json.dumps(self.landed)


@pytest.fixture
def fake_rt(monkeypatch):
    """Install a fresh _FakeRt as sys.modules['_rt'] for one test."""
    fake = _FakeRt()
    monkeypatch.setitem(sys.modules, "_rt", fake)
    return fake


def _stamp_mod():
    return _load("_wm_stamp.py", "_wm_stamp_under_test")


# ─────────────────── assertion 1: no private shell-out remains ───────────────────

def _code_lines(src):
    """Source with comments AND docstrings stripped — the CODE, not the prose.

    The g-115-15318 docstrings in the three `_wm_set` bodies describe what was
    REMOVED and therefore mention `wm.py` and `subprocess`; a naive substring
    test on the full source would read that prose as the defect. Only the code
    lines are the signal.
    """
    import ast
    import io
    import tokenize

    tree = ast.parse(src)
    docstring_lines = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc is not None and node.body:
                first = node.body[0]
                if (isinstance(first, ast.Expr)
                        and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    docstring_lines.update(
                        range(first.lineno, first.end_lineno + 1))

    out = []
    for i, line in enumerate(src.splitlines(), start=1):
        if i in docstring_lines:
            continue
        out.append(line)
    return out


@pytest.mark.parametrize("script,mod_name,tag", [
    ("scar-tissue-check.py", "stc", "scar-tissue-check"),
    ("completed-not-closed-triage.py", "cnc", "cnc-triage"),
    ("guardrail-protocol-conflict-check.py", "gpc", "guardrail-protocol-conflict"),
])
def test_no_private_wm_py_shell_out_remains(script, mod_name, tag):
    """Each script's `_wm_set` must route through the shared helper and must
    not shell to `wm.py` itself in CODE. A regression to the private subprocess
    shape reintroduces the swallowed-timeout defect."""
    mod = _load(script, mod_name)
    import inspect
    src = inspect.getsource(mod._wm_set)
    code = "\n".join(_code_lines(src))
    assert "wm.py" not in code, (
        "%s._wm_set still shells to wm.py in code — the private helper is back"
        % script)
    assert "_wm_stamp" in code, (
        "%s._wm_set does not route through _wm_stamp.wm_set_checked" % script)
    assert "wm_set_checked" in code
    assert "subprocess" not in code, (
        "%s._wm_set still runs a subprocess — the private shell-out is back"
        % script)


# ─────────────────── assertion 2: a failed write surfaces ───────────────────

def test_failed_write_surfaces_as_nonzero_with_diary_line(monkeypatch, fake_rt):
    """With the daemon write failing and the value NOT in the store,
    wm_set_checked must raise SystemExit(3), print a diagnostic, and append an
    execution-diary line — not swallow and return."""
    mod = _stamp_mod()
    fake_rt.write_raises = RuntimeError("simulated timeout")
    fake_rt.landed = None  # value did NOT land

    # Capture the diary append the helper fires on failure.
    diary = []

    def _fake_run(cmd, **kw):
        diary.append(json.loads(kw.get("input", "{}")))
        class _R:
            returncode = 0
            stdout = ""
            stderr = ""
        return _R()

    monkeypatch.setattr("subprocess.run", _fake_run)

    stderr_lines = []
    monkeypatch.setattr("sys.stderr", _Capture(stderr_lines))

    with pytest.raises(SystemExit) as exc:
        mod.wm_set_checked("tag", "slot_x", {"a": 1}, goal_id="g-test")

    assert exc.value.code == 3, "failed stamp must exit non-zero (3), not 0"
    # A diagnostic line was printed (not swallowed).
    assert any("STAMP FAILED" in ln for ln in stderr_lines), (
        "failed stamp printed no diagnostic: %r" % stderr_lines)
    # An execution-diary line was appended.
    assert len(diary) >= 1, "failed stamp appended no execution-diary line"
    assert diary[0]["entry_type"] == "failure"
    assert "slot_x" in diary[0]["content"]


# ─────────────────── assertion 3: a late landing does not re-post ───────────────────

def test_late_landing_does_not_raise(fake_rt):
    """With the write raising but the read-back showing the value DID land,
    wm_set_checked must return True WITHOUT raising. This is the case the
    swallowed timeout used to misread as a miss and re-fire the whole cadence:
    the read-back separates 'did not land' from 'landed late'."""
    mod = _stamp_mod()
    value = {"timestamp": "2026-12-19T00:00:00", "goals_count_at_last_fire": 42}
    fake_rt.write_raises = RuntimeError("simulated timeout")
    fake_rt.landed = value  # the write actually committed after the client gave up

    result = mod.wm_set_checked("tag", "slot_y", value)
    assert result is True, "a late-landing stamp must read as durable, not lost"


def test_successful_write_returns_true(fake_rt):
    """Happy path: write succeeds, read-back matches, returns True, no diary."""
    mod = _stamp_mod()
    value = {"timestamp": "2026-12-19T00:00:00", "n": 7}
    fake_rt.landed = value

    assert mod.wm_set_checked("tag", "slot_z", value) is True
    assert len(fake_rt.write_calls) == 1
    assert fake_rt.write_calls[0][1] == "/v1/wm/set"


# ─────────────────── assertion 1b: exit_on_failure=False returns False ───────────────────

def test_exit_on_failure_false_returns_false_without_raising(monkeypatch, fake_rt):
    """The boolean contract: with exit_on_failure=False a lost stamp returns
    False instead of raising (for a caller that wants to decide itself)."""
    mod = _stamp_mod()
    fake_rt.write_raises = RuntimeError("simulated timeout")
    fake_rt.landed = None

    monkeypatch.setattr("subprocess.run", lambda *a, **k: None)
    monkeypatch.setattr("sys.stderr", _Capture([]))

    result = mod.wm_set_checked("tag", "slot_w", {"a": 1}, exit_on_failure=False)
    assert result is False


# ── helper to capture stderr without clobbering pytest's ──

class _Capture:
    def __init__(self, sink):
        self.sink = sink

    def write(self, s):
        self.sink.append(s)

    def flush(self):
        pass