"""aspirations-query.sh refuses an argument it would otherwise not apply ().

A stray positional was shifted away, a value-taking flag at the end of argv lost its
filter, and an empty status, title or description filter was dropped by the query
builder. Each call then answered a broader question with exit 0. `--goal-field <name>`
with no value matched only records whose field is literally "". All are refused now,
with exit 2 and before any query is made. An explicit empty --goal-field VALUE is
still a real exact match, so it stays accepted.

The wrapper runs in a throwaway project root beside the real _argv_strict.sh and a stub
_runtime.sh (the pattern of test_aspirations_query_field_hint.py), so no daemon is
reached, and the stub's log shows whether a query was made and with what.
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

_STUB_RUNTIME = """#!/usr/bin/env bash
rt_url_encode() { printf '%s' "$1"; }
rt_call() {
    printf '%s\\n' "$*" >> "$AQ_STUB_LOG"
    printf '[]'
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


def _run(sandbox, *argv):
    scripts, log = sandbox
    env = dict(os.environ)
    # guard-955: a test subprocess must never inherit an own-cloud backend.
    env["STORAGE_BACKEND"] = "local"
    env["AQ_STUB_LOG"] = log.as_posix()
    return subprocess.run(
        bash_cmd(scripts / WRAPPER, *argv),
        capture_output=True,
        text=True,
        input="",
        env=env,
        timeout=60,
    )


def _queries(sandbox):
    log = sandbox[1]
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


STATUS = "--goal-status needs a non-empty <status>"
TITLE = "--title-contains needs a non-empty <substr>"
DESC = "--description-contains needs a non-empty <substr>"
FIELD = "--goal-field needs two arguments, a non-empty <name> then a <value>"

REFUSED = [
    ("positional-after-filter", ["--goal-status", "blocked", "EXTRA"], "unexpected extra argument 'EXTRA'"),
    ("positional-alone", ["SOMEPOSITIONAL"], "unexpected extra argument 'SOMEPOSITIONAL'"),
    # A real misuse: --goal-field read as a projection list.
    ("field-names-after-goal-field", ["--goal-field", "g-115-1", "title", "status"], "unexpected extra argument 'status'"),
    ("status-no-value", ["--title-contains", "x", "--goal-status"], STATUS),
    ("title-no-value", ["--goal-status", "pending", "--title-contains"], TITLE),
    ("description-no-value", ["--goal-status", "pending", "--description-contains"], DESC),
    ("status-empty", ["--goal-status", "", "--title-contains", "x"], STATUS),
    ("title-empty", ["--title-contains", "", "--goal-status", "pending"], TITLE),
    ("description-empty", ["--description-contains", "", "--goal-status", "pending"], DESC),
    ("goal-field-name-only", ["--goal-field", "id"], FIELD),
    ("goal-field-no-args", ["--goal-status", "pending", "--goal-field"], FIELD),
    ("goal-field-empty-name", ["--goal-field", "", "x", "--goal-status", "pending"], FIELD),
    # A flag in a goal-field slot keeps the flaglike refusal's own, more specific message.
    ("goal-field-flag-as-name", ["--title-contains", "x", "--goal-field", "--full"], "which is a flag, not a value"),
]


@pytest.mark.parametrize("argv,message", [c[1:] for c in REFUSED], ids=[c[0] for c in REFUSED])
def test_an_argument_that_would_not_be_applied_is_refused_before_any_query(sandbox, argv, message):
    r = _run(sandbox, *argv)
    assert r.returncode == 2, f"rc={r.returncode} stdout={r.stdout!r} stderr={r.stderr!r}"
    assert r.stdout == ""
    assert message in r.stderr, r.stderr
    assert "Accepted flags:" in r.stderr
    assert _queries(sandbox) == [], "a refused call must not reach the daemon"


ACCEPTED = [
    ("status", ["--goal-status", "blocked"], "goal_status=blocked"),
    ("empty-goal-field-value", ["--goal-field", "claimed_by_sid", ""],
     "goal_field_name=claimed_by_sid&goal_field_value="),
    ("goal-field-with-full", ["--goal-field", "id", "g-115-5437", "--full"],
     "goal_field_name=id&goal_field_value=g-115-5437&full=true"),
    ("composed", ["--full", "--goal-status", "completed", "--title-contains", "x",
                  "--description-contains", "y"],
     "goal_status=completed&title_contains=x&description_contains=y&full=true"),
]


@pytest.mark.parametrize("argv,query", [c[1:] for c in ACCEPTED], ids=[c[0] for c in ACCEPTED])
def test_a_well_formed_call_sends_exactly_the_filters_it_was_given(sandbox, argv, query):
    r = _run(sandbox, *argv)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "[]"
    assert _queries(sandbox) == [f"GET /v1/aspirations/query --query {query}"]


def test_help_states_the_refusal(sandbox):
    r = _run(sandbox, "--help")
    assert r.returncode == 0
    assert "REFUSED with exit 2 (g-115-5437)" in r.stdout
    assert _queries(sandbox) == []
