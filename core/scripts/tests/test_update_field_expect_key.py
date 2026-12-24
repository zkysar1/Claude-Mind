"""--expect-key on the update-field wrappers ().

THE PROMISE. `<wrapper> <id> <field> <value> --expect-key <content key>` makes the daemon refuse
the write unless the record the id holds NOW has that key. An id names a record only until the next
cross-box merge, and set-field takes nothing else that says which record the caller means.

THE HAZARD THESE TESTS EXIST FOR (guard-5505). A daemon that predates the parameter IGNORES it and
answers 200: the write lands unasserted while the caller believes it was checked. So the wrapper
must see proof the compare ran, and exit 5 when it did not. Three kinds of input are tried where the
paths MUST disagree (guard-3292): an answer that echoes the key, one that carries no echo, and one
that echoes a DIFFERENT key.

HERMETIC. The wrapper is copied into a throwaway tree beside the real _argv_strict.sh and a STUB
_runtime.sh (the wrapper sources both from its own directory), so no daemon is contacted and what the
wrapper SENT is read back from the stub's log. rc is pinned exactly: 2 is the argv refusal, 5 is the
missing echo, and the daemon path also exits non-zero, so `!= 0` would stay green on a revert.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402

KEY = "0123456789abcdef"
OTHER = "fedcba9876543210"

# wrapper -> the store name its QUERY carries
WRAPPERS = {
    "reasoning-bank-update-field.sh": "reasoning-bank",
    "guardrails-update-field.sh": "guardrails",
    "pattern-signatures-update-field.sh": "pattern-signatures",
}

STUB_RUNTIME = r'''#!/usr/bin/env bash
# Stub of core/scripts/_runtime.sh: logs what the wrapper sent, answers a canned body.
rt_url_encode() { printf '%s' "$1"; }
rt_python_launcher() { printf '%s' "$STUB_PYTHON"; }
rt_call() {
  local method="$1" path="$2" query="" body="<none>"; shift 2
  while [ $# -gt 0 ]; do
    case "$1" in --query) query="$2"; shift 2;; --body-string) body="$2"; shift 2;; *) shift;; esac
  done
  printf '%s %s %s body=%s\n' "$method" "$path" "$query" "$body" > "$STUB_LOG"
  printf '%s' "$STUB_RESPONSE"; return "${STUB_RC:-0}"
}
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub: no daemon" >&2; exit 1; }
'''


def _answer(echo_key=None):
    body = {"ok": True, "record": {"id": "rb-1", "status": "retired"}}
    if echo_key is not None:
        body["precondition"] = {"checked": True, "expect_key": echo_key}
    return json.dumps(body)


@pytest.fixture
def tree(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPTS / "_argv_strict.sh", scripts / "_argv_strict.sh")
    (scripts / "_runtime.sh").write_text(STUB_RUNTIME, encoding="utf-8")
    for name in WRAPPERS:
        shutil.copy(SCRIPTS / name, scripts / name)
    return tmp_path


def _run(tree, wrapper, argv, response):
    log = tree / "stub.log"
    log.unlink(missing_ok=True)
    env = dict(os.environ)
    env.update(STORAGE_BACKEND="local", STUB_LOG=str(log), STUB_RESPONSE=response,
               STUB_PYTHON=sys.executable)
    r = subprocess.run(bash_cmd(tree / "core" / "scripts" / wrapper, *argv),
                       capture_output=True, text=True, input="", env=env, timeout=60)
    return r, (log.read_text(encoding="utf-8").strip() if log.exists() else None)


@pytest.mark.parametrize("wrapper,store", WRAPPERS.items())
def test_the_key_rides_the_query_and_the_echo_is_reported(tree, wrapper, store):
    r, sent = _run(tree, wrapper, ["rb-1", "status", "retired", "--expect-key", KEY], _answer(KEY))

    assert r.returncode == 0, r.stderr
    assert sent == (f"POST /v1/store/set-field store={store}&id=rb-1&field=status"
                    f"&expect_key={KEY} body=retired"), sent
    assert f"[{wrapper}] precondition_checked record-key={KEY}" in r.stderr, r.stderr
    assert json.loads(r.stdout)["id"] == "rb-1"


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_a_daemon_that_ignores_the_key_is_exit_5_and_the_record_is_still_printed(tree, wrapper):
    r, sent = _run(tree, wrapper, ["rb-1", "status", "retired", "--expect-key", KEY], _answer(None))

    assert r.returncode == 5, (r.returncode, r.stderr)
    assert "predates --expect-key" in r.stderr and "HAS landed" in r.stderr, r.stderr
    assert "precondition_checked" not in r.stderr
    assert json.loads(r.stdout)["id"] == "rb-1", "the record the write produced must still be shown"
    assert f"expect_key={KEY}" in sent


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_an_echo_that_names_another_key_is_exit_5(tree, wrapper):
    r, _ = _run(tree, wrapper, ["rb-1", "status", "retired", "--expect-key", KEY], _answer(OTHER))

    assert r.returncode == 5, (r.returncode, r.stderr)
    assert "precondition_checked" not in r.stderr


@pytest.mark.parametrize("wrapper,store", WRAPPERS.items())
def test_without_the_flag_the_query_names_the_record_and_the_body_is_the_value(tree, wrapper, store):
    """Control for every case above: no key, no echo required, nothing appended."""
    r, sent = _run(tree, wrapper, ["rb-1", "status", "retired"], _answer(None))

    assert r.returncode == 0, r.stderr
    assert sent == f"POST /v1/store/set-field store={store}&id=rb-1&field=status body=retired", sent
    assert "precondition_checked" not in r.stderr


def test_the_equals_form_and_an_uppercase_key_are_accepted(tree):
    wrapper = "reasoning-bank-update-field.sh"
    r, sent = _run(tree, wrapper, ["rb-1", "status", "retired", f"--expect-key={KEY.upper()}"],
                   _answer(KEY))  # the daemon lowercases what it echoes

    assert r.returncode == 0, r.stderr
    assert f"expect_key={KEY.upper()}" in sent
    assert "precondition_checked" in r.stderr


@pytest.mark.parametrize("argv", [
    ["rb-1", "status", "retired", "--expect-key"],                      # value missing
    ["rb-1", "status", "retired", "--expect-key", ""],                  # empty: would assert nothing
    ["rb-1", "status", "retired", "--expect-key="],
    ["rb-1", "status", "retired", "--expect-key", "--value-stdin"],     # swallowed the next flag
], ids=["missing", "empty", "empty-equals", "flaglike"])
def test_a_missing_empty_or_flaglike_key_is_refused_rc2_before_any_daemon_call(tree, argv):
    r, sent = _run(tree, "reasoning-bank-update-field.sh", argv, _answer(KEY))

    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "--expect-key" in r.stderr
    assert sent is None, "the refusal must precede the daemon call"


@pytest.mark.parametrize("wrapper", [
    "spark-questions-update-field.sh",    # no identity-displacement on this store: did not opt in
    "experience-update-field.sh",
    "store-field-append.sh",
])
def test_a_wrapper_that_did_not_opt_in_still_refuses_the_flag(wrapper):
    """The parser is shared. Accepting a flag a wrapper would then DROP is the defect
    _argv_strict.sh exists to remove, so the key is opt-in per wrapper (rc 2, unknown option)."""
    env = dict(os.environ, STORAGE_BACKEND="local")
    r = subprocess.run(bash_cmd(SCRIPTS / wrapper, "--expect-key", KEY, "rec-1", "status", "x"),
                       capture_output=True, text=True, input="", env=env, timeout=60)

    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "unknown option '--expect-key'" in r.stderr, r.stderr


def test_help_names_the_flag_only_where_it_is_accepted(tree):
    r, _ = _run(tree, "guardrails-update-field.sh", ["--help"], _answer(None))
    assert r.returncode == 0
    assert "--expect-key" in r.stderr, r.stderr

    env = dict(os.environ, STORAGE_BACKEND="local")
    other = subprocess.run(bash_cmd(SCRIPTS / "spark-questions-update-field.sh", "--help"),
                           capture_output=True, text=True, input="", env=env, timeout=60)
    assert "--expect-key" not in (other.stdout + other.stderr)
