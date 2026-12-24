"""close-path.sh says which path is closing a goal, and _rt.py forwards it ().

The daemon stamp (closed_via) and the three shell wrappers are covered in
mind_api/tests/test_closed_via_stamp.py; the iteration-close probe that reads the
same script is covered in test_close_outside_loop.py.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
for _p in (CORE_SCRIPTS, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _rt  # noqa: E402
from _bash_helpers import BASH  # noqa: E402


def _word(td: Path, mode, rc: int, role) -> str:
    """Run a copy of close-path.sh beside a stub session-mode-get.sh."""
    shutil.copy(CORE_SCRIPTS / "close-path.sh", td / "close-path.sh")
    if mode is not None:
        (td / "session-mode-get.sh").write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' {json.dumps(mode)}\nexit {rc}\n", encoding="utf-8")
    env = dict(os.environ)
    env.pop("BODY_ROLE", None)
    if role:
        env["BODY_ROLE"] = role
    proc = subprocess.run([BASH, (td / "close-path.sh").as_posix()], env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


@pytest.mark.parametrize("mode,rc,role,expected", [
    ("autonomous", 0, None, "reducer"),
    ("assistant", 0, None, "session"),
    ("reader", 0, None, "session"),
    ("assistant", 0, "worker", "worker"),   # the worker role wins over the box's mode
    (None, 0, "worker", "worker"),
    ("autonomous", 0, "character", "reducer"),
    ("NO_AGENT", 0, None, ""),              # no agent bound: no path to report
    ("", 1, None, ""),                      # a failed probe
    (None, 0, None, ""),                    # a missing probe
])
def test_close_path_word(tmp_path, mode, rc, role, expected):
    assert _word(tmp_path, mode, rc, role) == expected


def _capture(monkeypatch) -> list:
    seen = []

    def fake_rt_call(method, path, query=None, body=None, headers=None):
        seen.append(headers)
        return "{}"

    monkeypatch.setattr(_rt, "rt_call", fake_rt_call)
    monkeypatch.setenv("BODY_ROLE", "worker")
    return seen


@pytest.mark.parametrize("field,value,sends", [
    ("status", "completed", True),
    ("status", {"value": "completed", "outcome_note": "n"}, True),
    ("status", "skipped", False),
    ("priority", "completed", False),
])
def test_python_update_sends_the_path_on_a_completing_write(monkeypatch, field, value, sends):
    seen = _capture(monkeypatch)
    _rt.aspirations_update_goal("g-001-01", field, value)
    assert seen == [{"X-Mind-Close-Path": "worker"} if sends else None]


def test_python_complete_by_and_add_goal_send_the_path(monkeypatch):
    seen = _capture(monkeypatch)
    _rt.aspirations_complete_by("g-001-01")
    _rt.aspirations_add_goal("asp-001", {"status": "completed"}, overrides={"Duplication": "why"})
    assert seen == [{"X-Mind-Close-Path": "worker"},
                    {"X-Mind-Close-Path": "worker", "X-Mind-Override-Duplication": "why"}]
