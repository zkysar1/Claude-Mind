"""--expect-key on the increment and replace wrappers ().

THE PROMISE. <wrapper> <id> ... --expect-key <content key> makes the daemon refuse the write unless
the record the id holds NOW has that key. An id names a record only until the next cross-box merge,
and an increment or a full replace by the old id used to land on the OTHER record.

THE HAZARD THESE TESTS EXIST FOR (guard-5505). A daemon that predates the parameter IGNORES it and
answers 200: the write lands unasserted while the caller believes it was checked. So the wrapper
must see proof the compare ran, and exit 5 when it did not. Three kinds of input are tried where the
paths MUST disagree (guard-3292): an answer that echoes the key, one that carries no echo, and one
that echoes a DIFFERENT key. A spooled answer (an old daemon sends an asserted increment to the
counter spool) carries no echo either, so it is exit 5 as well.

HERMETIC. The wrapper is copied into a throwaway tree beside the real _argv_strict.sh and a STUB
_runtime.sh (the wrapper sources both from its own directory), so no daemon is contacted and what the
wrapper SENT is read back from the stub's log. rc is pinned exactly: 2 is the argv refusal, 5 is the
missing echo, and the daemon path also exits non-zero, so != 0 would stay green on a revert.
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
COUNTER = "utilization.times_helpful"
BODY = '{"id": "sig-1", "name": "probe pattern"}'

# wrapper -> (path the daemon is called on, store, id, the positionals after the id, stdin)
WRAPPERS = {
    "reasoning-bank-increment.sh": ("/v1/store/increment", "reasoning-bank", "rb-1", [COUNTER], ""),
    "guardrails-increment.sh": ("/v1/store/increment", "guardrails", "guard-1", [COUNTER], ""),
    "pattern-signatures-update.sh": ("/v1/store/replace", "pattern-signatures", "sig-1", [], BODY),
}

STUB_RUNTIME = r'''#!/usr/bin/env bash
# Stub of core/scripts/_runtime.sh: logs what the wrapper sent, answers a canned body.
rt_url_encode() { printf '%s' "$1"; }
rt_python_launcher() { printf '%s' "$STUB_PYTHON"; }
rt_call() {
    printf '%s %s %s\n' "$1" "$2" "$4" > "$STUB_LOG"
    if [ "${5:-}" = "--body-string" ]; then printf '%s' "$6" > "$STUB_LOG.body"; fi
    printf '%s' "$STUB_RESPONSE"; return "${STUB_RC:-0}"
}
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub: no daemon" >&2; exit 1; }
'''


def _answer(echo_key=None, spooled=False):
    if spooled:
        return json.dumps({"ok": True, "spooled": True, "record": {"id": "rb-1"}})
    body = {"ok": True, "record": {"id": "rb-1", "category": "probe"}}
    if echo_key is not None:
        body["precondition"] = {"checked": True, "expect_key": echo_key}
    return json.dumps(body)


def _query(wrapper, key=None):
    """The query string this wrapper must send, with the stub's identity url-encoding."""
    _, store, rec_id, rest, _ = WRAPPERS[wrapper]
    q = "store=%s&id=%s" % (store, rec_id)
    if rest:
        q += "&field=%s" % rest[0]
    if key is not None:
        q += "&expect_key=%s" % key
    return q


@pytest.fixture
def tree(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPTS / "_argv_strict.sh", scripts / "_argv_strict.sh")
    (scripts / "_runtime.sh").write_text(STUB_RUNTIME, encoding="utf-8")
    for name in WRAPPERS:
        shutil.copy(SCRIPTS / name, scripts / name)
    return tmp_path


def _run(tree, wrapper, argv, response, stdin=None):
    log = tree / "stub.log"
    for p in (log, tree / "stub.log.body"):
        p.unlink(missing_ok=True)
    env = dict(os.environ)
    env.update(STORAGE_BACKEND="local", STUB_LOG=str(log), STUB_RESPONSE=response,
               STUB_PYTHON=sys.executable)
    r = subprocess.run(bash_cmd(tree / "core" / "scripts" / wrapper, *argv),
                       capture_output=True, text=True,
                       input=WRAPPERS[wrapper][4] if stdin is None else stdin,
                       env=env, timeout=60)
    return r, (log.read_text(encoding="utf-8").strip() if log.exists() else None)


def _argv(wrapper, *flags):
    """The wrapper's positionals (id, then any field) followed by the given flags."""
    _, _, rec_id, rest, _ = WRAPPERS[wrapper]
    return [rec_id, *rest, *flags]


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_the_key_rides_the_query_and_the_echo_is_reported(tree, wrapper):
    path = WRAPPERS[wrapper][0]
    r, sent = _run(tree, wrapper, _argv(wrapper, "--expect-key", KEY), _answer(KEY))

    assert r.returncode == 0, r.stderr
    assert sent == "POST %s %s" % (path, _query(wrapper, KEY)), sent
    assert "[%s] precondition_checked record-key=%s" % (wrapper, KEY) in r.stderr, r.stderr
    assert json.loads(r.stdout)["id"] == "rb-1"


def test_the_replace_wrapper_still_forwards_the_body_with_the_key(tree):
    wrapper = "pattern-signatures-update.sh"
    r, _ = _run(tree, wrapper, _argv(wrapper, "--expect-key", KEY), _answer(KEY))

    assert r.returncode == 0, r.stderr
    assert (tree / "stub.log.body").read_text(encoding="utf-8") == BODY


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_a_daemon_that_ignores_the_key_is_exit_5_and_the_record_is_still_printed(tree, wrapper):
    r, sent = _run(tree, wrapper, _argv(wrapper, "--expect-key", KEY), _answer(None))

    assert r.returncode == 5, (r.returncode, r.stderr)
    assert "predates --expect-key" in r.stderr and "HAS landed" in r.stderr, r.stderr
    assert "precondition_checked" not in r.stderr
    assert json.loads(r.stdout)["id"] == "rb-1", "the record the write produced must still be shown"
    assert "expect_key=%s" % KEY in sent


def test_an_asserted_increment_that_an_old_daemon_spooled_is_exit_5(tree):
    """An old daemon sends EVERY utilization increment to the spool lane, key or no key, and a
    spooled answer carries no echo: the caller must learn the assertion was not compared."""
    wrapper = "reasoning-bank-increment.sh"
    r, _ = _run(tree, wrapper, _argv(wrapper, "--expect-key", KEY), _answer(spooled=True))

    assert r.returncode == 5, (r.returncode, r.stderr)
    assert json.loads(r.stdout).get("spooled") is True, "the spool note must still be shown"


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_an_echo_that_names_another_key_is_exit_5(tree, wrapper):
    r, _ = _run(tree, wrapper, _argv(wrapper, "--expect-key", KEY), _answer(OTHER))

    assert r.returncode == 5, (r.returncode, r.stderr)
    assert "precondition_checked" not in r.stderr


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_without_the_flag_the_query_is_exactly_what_it_was(tree, wrapper):
    """Control for every case above: no key, no echo required, nothing appended."""
    r, sent = _run(tree, wrapper, _argv(wrapper), _answer(None))

    assert r.returncode == 0, r.stderr
    assert sent == "POST %s %s" % (WRAPPERS[wrapper][0], _query(wrapper)), sent
    assert "precondition_checked" not in r.stderr


def test_the_equals_form_an_uppercase_key_and_a_leading_flag_are_accepted(tree):
    wrapper = "reasoning-bank-increment.sh"
    r, sent = _run(tree, wrapper, ["--expect-key=%s" % KEY.upper(), "rb-1", COUNTER],
                   _answer(KEY))  # the daemon lowercases what it echoes

    assert r.returncode == 0, r.stderr
    assert "expect_key=%s" % KEY.upper() in sent
    assert "precondition_checked" in r.stderr


@pytest.mark.parametrize("wrapper", WRAPPERS)
@pytest.mark.parametrize("flags", [
    ["--expect-key"],                           # value missing
    ["--expect-key", ""],                       # empty: would assert nothing
    ["--expect-key="],
    ["--expect-key", "--bogus"],                # swallowed the next flag
], ids=["missing", "empty", "empty-equals", "flaglike"])
def test_a_missing_empty_or_flaglike_key_is_refused_rc2_before_any_daemon_call(tree, wrapper, flags):
    r, sent = _run(tree, wrapper, _argv(wrapper, *flags), _answer(KEY))

    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "--expect-key" in r.stderr
    assert "--value-file" not in r.stderr, "these wrappers take no value flag: " + r.stderr
    assert sent is None, "the refusal must precede the daemon call"


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_an_unknown_flag_and_an_extra_positional_are_still_refused_rc2(tree, wrapper):
    r, sent = _run(tree, wrapper, _argv(wrapper, "--bogus"), _answer(None))
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "unknown option '--bogus'" in r.stderr, r.stderr
    assert "--expect-key" in r.stderr, "the accepted-flags list must name the new flag"
    assert sent is None

    r, sent = _run(tree, wrapper, _argv(wrapper, "extra-positional"), _answer(None))
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert sent is None


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_help_names_the_flag(tree, wrapper):
    r, sent = _run(tree, wrapper, ["--help"], _answer(None))

    assert r.returncode == 0, r.stderr
    assert "--expect-key" in r.stdout + r.stderr
    assert sent is None


@pytest.mark.parametrize("wrapper", [
    "journal-update.sh",    # replace on a store with no identity fields: did not opt in
    "journal-merge.sh",
])
def test_a_wrapper_on_a_store_without_identity_fields_still_refuses_the_flag(wrapper):
    """The daemon would answer 400 expect_key_unsupported for these stores; the wrapper refuses
    first (rc 2, unknown option) instead of accepting a flag it would then drop."""
    env = dict(os.environ, STORAGE_BACKEND="local")
    r = subprocess.run(bash_cmd(SCRIPTS / wrapper, "--expect-key", KEY, "1"),
                       capture_output=True, text=True, input="{}", env=env, timeout=60)

    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "unknown option '--expect-key'" in r.stderr, r.stderr
