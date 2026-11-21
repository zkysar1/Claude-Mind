"""aspirations-query.sh: the empty-answer hint for a field filter whose value is a goal id.

`--goal-field <name> <goal-id>` asks which goals have <name> equal to that id. Its empty
answer reads like "that goal has no <name>", and a worker session read it that way: it
guessed 72 field names, 171 calls in 25 minutes (measured 2026-11-20). The wrapper now
says on stderr what the empty list means. These tests pin when the hint appears (that
shape, an empty answer, a clean exit), when it does not (the id names, a value that is
not a goal id, rows in the answer, a refused call), and that stdout and the exit code
are what they were.

The wrapper runs in a throwaway project root beside the real _argv_strict.sh and a stub
_runtime.sh (the pattern of test_archive_wrapper_arg_guard.py), so no daemon is reached
and the daemon's answer is whatever the test sets.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2].parent
SCRIPTS = PROJECT_ROOT / "core" / "scripts"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

WRAPPER = "aspirations-query.sh"
HINT = "--goal-field filters goals by a field's value; it does not print a field"

# Stand-in for core/scripts/_runtime.sh: exactly what the wrapper calls. rt_call logs its
# arguments, prints the body the test chose and returns the rc the test chose.
_STUB_RUNTIME = """#!/usr/bin/env bash
rt_url_encode() { printf '%s' "$1"; }
rt_call() {
    printf '%s\\n' "$*" >> "$AQ_STUB_LOG"
    printf '%s' "$AQ_STUB_BODY"
    return "${AQ_STUB_RC:-0}"
}
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub rt_no_daemon_error: $1" >&2; exit 1; }
"""


@pytest.fixture
def sandbox(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in (WRAPPER, "_argv_strict.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    # newline="\n": a CRLF stub would break `set -e` bash on a Windows checkout.
    with open(scripts / "_runtime.sh", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_STUB_RUNTIME)
    return scripts, tmp_path / "rt_call.log"


def _run(sandbox, body, *argv, rc=0):
    scripts, log = sandbox
    env = dict(os.environ)
    # guard-955: a test subprocess must never inherit an own-cloud backend.
    env["STORAGE_BACKEND"] = "local"
    env["AQ_STUB_LOG"] = log.as_posix()
    env["AQ_STUB_BODY"] = body
    env["AQ_STUB_RC"] = str(rc)
    return subprocess.run(
        bash_cmd(scripts / WRAPPER, *argv),
        capture_output=True,
        text=True,
        input="",
        env=env,
        timeout=60,
    )


def test_an_empty_answer_to_a_field_filter_on_a_goal_id_says_what_it_means(sandbox):
    r = _run(sandbox, "[]", "--goal-field", "created_at", "g-374-2526")
    assert r.returncode == 0
    assert r.stdout == "[]"
    assert "no goal has created_at == g-374-2526" in r.stderr
    assert HINT in r.stderr
    assert "aspirations-query.sh --goal-field id g-374-2526 --full" in r.stderr


def test_the_hint_keeps_the_answer_byte_for_byte_and_the_query_unchanged(sandbox):
    r = _run(sandbox, "[]\n\n", "--goal-field", "progress_note", "g-115-10573", "--full")
    assert r.returncode == 0
    assert r.stdout == "[]\n\n"
    assert HINT in r.stderr
    _, log = sandbox
    assert log.read_text(encoding="utf-8").splitlines() == [
        "GET /v1/aspirations/query --query "
        "goal_field_name=progress_note&goal_field_value=g-115-10573&full=true"
    ]


@pytest.mark.parametrize("name", ["id", "goal_id"])
def test_the_identifier_names_get_no_hint(sandbox, name):
    r = _run(sandbox, "[]", "--goal-field", name, "g-374-2526")
    assert r.returncode == 0
    assert r.stdout == "[]"
    assert r.stderr == ""


@pytest.mark.parametrize("value", ["foxtrot", "g-374", "asp-374", "g-374-2526x", "True"])
def test_a_value_that_is_not_a_goal_id_gets_no_hint(sandbox, value):
    r = _run(sandbox, "[]\n", "--goal-field", "claimed_by", value)
    assert r.returncode == 0
    assert r.stdout == "[]\n"
    assert r.stderr == ""


def test_rows_in_the_answer_get_no_hint(sandbox):
    body = '[{"goal_id": "g-374-2531", "status": "pending"}]\n'
    r = _run(sandbox, body, "--goal-field", "superseded_by", "g-374-2526")
    assert r.returncode == 0
    assert r.stdout == body
    assert r.stderr == ""


def test_a_refused_call_gets_no_hint_and_keeps_its_exit(sandbox):
    body = '{"error": "unknown_goal_field"}'
    r = _run(sandbox, body, "--goal-field", "not_a_field", "g-374-2526", rc=2)
    assert r.returncode == 1
    assert r.stdout == body
    assert HINT not in r.stderr


def test_other_filters_stream_as_before(sandbox):
    r = _run(sandbox, "[]\n", "--goal-status", "pending")
    assert r.returncode == 0
    assert r.stdout == "[]\n"
    assert r.stderr == ""
