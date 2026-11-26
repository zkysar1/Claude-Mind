"""test_journal_append_session_resolution.py -- .

journal-append.sh used to resolve the index session from active_context.session_id,
a key nothing writes (and wm-read.sh emits YAML besides), so every close indexed
under session 1. It now merges into the newest index record dated today, and lets
journal-add.sh allocate a session when none exists.

Harness: a sandbox copy of the script with stubbed journal-read/merge/add, so no
fixture supplies a session_id (the shape that kept the old code green). The
pre-fix script from git is the positive control: it must land in session 1.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH  # noqa: E402

def _day() -> str:
    """Today at assertion time: journal-append.sh dates its record by the real clock, so a value
    read at import goes stale across a UTC midnight (g-115-15513)."""
    return datetime.date.today().isoformat()

COPIED = ["journal-append.sh", "_paths.sh", "_platform.sh", "_value_framing.py"]

STUBS = {
    "journal-read.sh": '#!/usr/bin/env bash\ncat "$STUB_DIR/read.json"\n',
    "journal-merge.sh": (
        '#!/usr/bin/env bash\necho "merge $*" >> "$STUB_DIR/calls.log"\n'
        'cat >> "$STUB_DIR/calls.log"; echo >> "$STUB_DIR/calls.log"\n'
        'exit "${STUB_MERGE_RC:-0}"\n'
    ),
    "journal-add.sh": (
        '#!/usr/bin/env bash\necho "add" >> "$STUB_DIR/calls.log"\n'
        'cat >> "$STUB_DIR/calls.log"; echo >> "$STUB_DIR/calls.log"\n'
    ),
}


def _sandbox(tmp_path: Path, records: list, script_text: str | None = None) -> Path:
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in COPIED:
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    if script_text is not None:
        (scripts / "journal-append.sh").write_text(script_text, encoding="utf-8", newline="\n")
    for name, body in STUBS.items():
        (scripts / name).write_text(body, encoding="utf-8", newline="\n")
    (tmp_path / "read.json").write_text(json.dumps(records), encoding="utf-8")
    (tmp_path / "calls.log").write_text("", encoding="utf-8")
    return scripts


def _run(scripts: Path, tmp_path: Path, *extra: str, merge_rc: int = 0) -> subprocess.CompletedProcess:
    env = dict(os.environ, STUB_DIR=str(tmp_path), STUB_MERGE_RC=str(merge_rc),
               STORAGE_BACKEND="local", MIND_AGENT="testagent")
    return subprocess.run(
        [BASH, scripts.joinpath("journal-append.sh").as_posix(), "--goal", "g-test-1",
         "--outcome-class", "routine", "--summary", "x", *extra],
        capture_output=True, text=True, env=env, timeout=60,
    )


def _calls(tmp_path: Path) -> str:
    return (tmp_path / "calls.log").read_text(encoding="utf-8")


def test_merges_into_newest_record_dated_today(tmp_path):
    scripts = _sandbox(tmp_path, [{"session": 3, "date": _day()}, {"session": 7, "date": _day()}])
    r = _run(scripts, tmp_path)
    assert "session=7" in r.stdout, r.stdout + r.stderr
    assert _calls(tmp_path).startswith("merge 7")


def test_no_record_today_adds_without_a_session_so_the_store_allocates(tmp_path):
    scripts = _sandbox(tmp_path, [])
    r = _run(scripts, tmp_path)
    calls = _calls(tmp_path)
    assert calls.startswith("add"), r.stdout + r.stderr
    payload = json.loads(calls.splitlines()[1])
    assert "session" not in payload
    assert payload["date"] == _day() and payload["goals_completed"] == ["g-test-1"]


def test_failed_merge_adds_with_the_resolved_session_and_keeps_the_goal(tmp_path):
    scripts = _sandbox(tmp_path, [{"session": 5, "date": _day()}])
    _run(scripts, tmp_path, merge_rc=1)
    calls = _calls(tmp_path)
    payload = json.loads(calls.split("add\n", 1)[1].splitlines()[0])
    assert payload["session"] == 5 and payload["goals_completed"] == ["g-test-1"]


def test_explicit_session_is_honoured(tmp_path):
    scripts = _sandbox(tmp_path, [{"session": 7, "date": _day()}])
    _run(scripts, tmp_path, "--session", "42")
    assert _calls(tmp_path).startswith("merge 42")


def test_pre_fix_script_lands_in_session_1_positive_control(tmp_path):
    old = subprocess.run(["git", "show", "HEAD:core/scripts/journal-append.sh"], cwd=PROJECT_ROOT,
                         capture_output=True, text=True)
    if old.returncode != 0 or "journal-read.sh" in old.stdout:
        pytest.skip("HEAD already carries the fix; the pre-fix control is gone")
    scripts = _sandbox(tmp_path, [{"session": 7, "date": _day()}], script_text=old.stdout)
    (scripts / "wm-read.sh").write_text('#!/usr/bin/env bash\necho "summary: null"\n', encoding="utf-8", newline="\n")
    r = _run(scripts, tmp_path)
    assert "session=1" in r.stdout, r.stdout + r.stderr
