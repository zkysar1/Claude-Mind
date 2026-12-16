#!/usr/bin/env python3
"""_hook_stdin.sh: the TOTAL-time stdin bound the bash hook entry points share (, rb-1568, guard-664, guard-1737).

owncloud-push-on-write.sh sat in `input=$(cat)` for 25 hours. `$(cat)` ends only at EOF, EOF needs every holder of the write end to
close it, and a hook's stdin can be an inherited pipe or socket nobody closes. The Python hooks already degrade (hook_helpers.
_read_stdin_bounded, pinned by test_hook_stdin_timeout_ordering.py); this file pins the bash side, in four layers:

  1. The helper itself, driven by a bash program: byte-identical to `$(cat)` on EOF, EMPTY on a trip, a ceiling the environment can
     only lower, one log line in the Python twin's shape, fail-open under `set -e` and an ERR trap, and the two platform guards.
  2. WIRING for all seven hooks the goal names: each sources the helper, makes one hook_stdin_read call, and keeps no bare `$(cat)`.
  3. ORDERING for all seven: the ceiling is STRICTLY under the hook's grant (guard-1737). Each grant is read from the place that
     owns it, so a mismatch cannot hide behind a hard-coded number.
  4. END TO END for five of the seven, with the real script and a stdin the test never closes. stop-hook.sh and stop-failure-hook.sh
     are not driven: a real run of either writes core/logs lines or deletes stale bindings in the live checkout. Layers 1-3 cover them.

NEVER call communicate() on a stdin=PIPE here: it closes the pipe, which delivers the EOF these tests exist to withhold. stdin is a
descriptor this file keeps the other end of.
"""

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time

import pytest

import hook_registry

# This file lives at core/scripts/tests/, so the repo root is FOUR levels up.
REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
SCRIPTS = os.path.join(REPO_ROOT, "core", "scripts")
HELPER = os.path.join(SCRIPTS, "_hook_stdin.sh")
SETTINGS = os.path.join(REPO_ROOT, ".claude", "settings.json")
BASH = shutil.which("bash")

HOOKS = (
    "stop-hook.sh",
    "stop-failure-hook.sh",
    "user-prompt-skill-record.sh",
    "user-prompt-retrieval-inject.sh",
    "owncloud-push-on-write.sh",
    "uncommitted-edits-record.sh",
    "zakcode-session-end-hook.sh",
    "parked-body-gate.sh",   # both modes, in bash before Python: `stamp` reads the prompt, the bare PreToolUse call reads the session id (early exit)
    "assistant-carrier-hook.sh",   # the Stop hook that publishes an assistant seat's commits ()
)
# The exit status each end-to-end hook is documented to return on an empty payload. zakcode's is the "skipped" exit 2 its header lists.
E2E_RC = {
    "owncloud-push-on-write.sh": 0,
    "user-prompt-skill-record.sh": 0,
    "user-prompt-retrieval-inject.sh": 0,
    "uncommitted-edits-record.sh": 0,
    "zakcode-session-end-hook.sh": 2,
    "assistant-carrier-hook.sh": 0,
}

# A stdin read that has no file operand: `$(cat)`, `"$(cat)" || exit 1`, `$(cat 2>/dev/null)`, `$(cat 2>/dev/null || echo "{}")`.
# A Windows pipe read cannot be interrupted, so on MSYS the helper deliberately runs the plain
# `$(cat)` with no bound (_hook_stdin.sh): these cases have no subject there. A socketpair
# descriptor cannot be handed to a child on Windows either.
BOUNDED_HOSTS_ONLY = pytest.mark.skipif(
    os.name == "nt", reason="the helper runs no bound on MSYS: a Windows pipe read cannot be interrupted"
)

BARE_STDIN_CAT = re.compile(r"\$\(\s*cat\s*(?:2>\s*/dev/null\s*)?(?:\|\|[^)]*)?\)")


def _read(name):
    with open(os.path.join(SCRIPTS, name), encoding="utf-8") as fh:
        return fh.read()


def _code(name):
    """The script without its comment lines, so a prose mention of `$(cat)` cannot count as a read."""
    return "\n".join(ln for ln in _read(name).splitlines() if not ln.lstrip().startswith("#"))


def _env(**extra):
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("HOOK_STDIN_TIMEOUT_S", "HOOK_STDIN_TIMEOUT_LOG", "CLAUDE_HOOK_NAME", "MIND_SID", "MIND_AGENT")
    }
    env.update(extra)
    return env


def _open_stdin(kind, payload):
    """(child_fd, drop_child_copy, release) for a stdin whose other end THIS process holds open until release(). Both are idempotent."""
    if kind == "pipe-open":
        child_fd, held_fd = os.pipe()
    else:
        child_sock, held_sock = socket.socketpair()
        child_fd, held_fd = child_sock.detach(), held_sock.detach()
    if payload:
        os.write(held_fd, payload)  # below one pipe or socket buffer, so this cannot block
    closed = set()

    def close(fd):
        if fd not in closed:
            closed.add(fd)
            os.close(fd)

    return child_fd, (lambda: close(child_fd)), (lambda: close(held_fd))


def _kill_group(p):
    """SIGKILL the child's whole process group (it was started with start_new_session). Killing only the child leaves its `cat`
    behind, still holding the stdout/stderr pipes: a later communicate() then waits on an EOF that only our own stdin could deliver."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _spawn(args, kind, payload=b"", env=None, deadline=60):
    """Run `args` with a stdin of the given kind and return (rc, elapsed_s, stdout, stderr).

    closed       the payload, then EOF (the healthy case)
    pipe-open    the payload written into a pipe whose write end this function keeps open: the whole payload has arrived, EOF never does
    socket-idle  one end of a socketpair whose other end this function keeps open: an open socket nobody writes to (the goal's check a)
    """
    if kind == "closed":
        t0 = time.monotonic()
        p = subprocess.run(args, input=payload, capture_output=True, env=env, timeout=deadline)
        return p.returncode, time.monotonic() - t0, p.stdout, p.stderr
    child_fd, drop_child_copy, release = _open_stdin(kind, payload)
    t0 = time.monotonic()
    p = subprocess.Popen(
        args, stdin=child_fd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True
    )
    drop_child_copy()  # the only writer left is the one this function deliberately keeps
    try:
        out, err = p.communicate(timeout=deadline)
    except subprocess.TimeoutExpired:
        _kill_group(p)
        release()  # whatever the group left behind now sees EOF and exits, so the drain below cannot wait on it
        p.communicate()
        pytest.fail("%s did not return within %ss on a %s stdin -- the read is unbounded" % (os.path.basename(args[-1]), deadline, kind))
    finally:
        release()
    return p.returncode, time.monotonic() - t0, out, err


def _still_running_after(args, kind, payload, seconds):
    """True when `args` is still blocked `seconds` after start. The positive control for 'this stdin really withholds EOF'."""
    child_fd, drop_child_copy, release = _open_stdin(kind, payload)
    p = subprocess.Popen(
        args, stdin=child_fd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
    )
    drop_child_copy()
    try:
        p.wait(timeout=seconds)
        return False
    except subprocess.TimeoutExpired:
        return True
    finally:
        _kill_group(p)
        release()
        p.wait()


def _driver(tmp_path, cap, prelude=""):
    """A bash program: source the helper, read into V, hand V's exact bytes back through a file, and report the status on stderr."""
    out = tmp_path / "var.bin"
    prog = (
        prelude
        + '\nsource "$HSR_HELPER"\nhook_stdin_read V @CAP@\nrc=$?\nprintf %s "$V" > "$HSR_OUT"\necho "RC=$rc LEN=${#V} AFTER" >&2\n'
    ).replace("@CAP@", str(cap))
    return [BASH, "-c", prog], out


def _run_driver(tmp_path, kind, payload=b"", cap=8, prelude="", **env_extra):
    args, out = _driver(tmp_path, cap, prelude)
    # A trip with no log named appends to the live checkout's core/logs/hook-stdin-timeouts.jsonl, the helper's default. This file
    # left 11 fake rows there per run (), so a test that names no log gets one under tmp_path.
    env_extra.setdefault("HOOK_STDIN_TIMEOUT_LOG", str(_log_path(tmp_path)))
    env = _env(HSR_HELPER=HELPER, HSR_OUT=str(out), **env_extra)
    rc, elapsed, stdout, stderr = _spawn(args, kind, payload, env=env)
    return rc, elapsed, out.read_bytes() if out.exists() else None, stderr.decode("utf-8", "replace")


# --------------------------------------------------------------------------------------------------------------------------------
# 1. the helper
# --------------------------------------------------------------------------------------------------------------------------------

PAYLOADS = [
    b"",
    b'{"a": 1}',
    b'{"a": 1}\n',
    b"x\n\n\n",
    b"  lead\ninner\n\ntail  \n\n",
    "é✓ unicode\n".encode("utf-8"),
    b'{"k": "' + b"v" * 300_000 + b'"}\n',
]


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: "len%d" % len(p))
def test_eof_payload_is_byte_identical_to_the_command_substitution_it_replaces(tmp_path, payload):
    # ${#V} counts characters only in a UTF-8 locale; the host's default may be C.
    rc, _elapsed, got, err = _run_driver(tmp_path, "closed", payload, LC_ALL="C.UTF-8")
    reference = subprocess.run(
        [BASH, "-c", 'V=$(cat); printf %s "$V"'], input=payload, capture_output=True, timeout=60
    ).stdout
    assert rc == 0
    assert got == reference == payload.rstrip(b"\n")
    assert "WARN" not in err and "RC=0 LEN=%d AFTER" % len(reference.decode("utf-8")) in err


@BOUNDED_HOSTS_ONLY
@pytest.mark.parametrize(
    "kind,payload",
    [
        ("pipe-open", b'{"tool_name":"Bash","tool_input":{"command":"ls"}}'),
        ("pipe-open", b""),
        ("socket-idle", b""),
        ("socket-idle", b'{"tool_name":"Bash"}'),
    ],
    ids=["pipe-whole-payload", "pipe-idle", "socket-idle", "socket-whole-payload"],
)
def test_stdin_that_never_reaches_eof_degrades_to_empty_inside_the_bound(tmp_path, kind, payload):
    # POSITIVE CONTROL FIRST (guard-3362): the construct being replaced really does block on this exact stdin. Without it a green below
    # could only mean the test's stdin delivered EOF after all.
    assert _still_running_after([BASH, "-c", "V=$(cat); echo done"], kind, payload, 2), (
        "a plain $(cat) returned on a %s stdin: the test is not withholding EOF, so nothing below proves anything" % kind
    )
    rc, elapsed, got, err = _run_driver(tmp_path, kind, payload, HOOK_STDIN_TIMEOUT_S="1")
    assert rc == 0
    assert got == b"", "a trip must leave the variable EMPTY, never the partial bytes (a whole payload and a cut one look the same)"
    assert "did not reach EOF within 1s (rc=124" in err
    assert "RC=0 LEN=0 AFTER" in err, "the helper must return 0 and the caller must carry on"
    assert elapsed < 20


@BOUNDED_HOSTS_ONLY
@pytest.mark.parametrize(
    "cap,env_value,used",
    [(8, "1", 1), (3, "2", 2), (1, "60", 1), (1, "0", 1), (1, "abc", 1)],
    ids=["env-lowers", "env-lowers-mid", "env-cannot-raise", "zero-is-rejected", "garbage-is-rejected"],
)
def test_the_environment_can_only_lower_the_ceiling(tmp_path, cap, env_value, used):
    _rc, _elapsed, _got, err = _run_driver(tmp_path, "socket-idle", cap=cap, HOOK_STDIN_TIMEOUT_S=env_value)
    assert "did not reach EOF within %ds" % used in err, err


def _log_path(tmp_path):
    log_dir = tmp_path / "core" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "hook-stdin-timeouts.jsonl"


@BOUNDED_HOSTS_ONLY
def test_a_trip_appends_one_line_in_the_python_twins_shape(tmp_path):
    log = _log_path(tmp_path)
    _run_driver(
        tmp_path, "socket-idle", HOOK_STDIN_TIMEOUT_S="1", HOOK_STDIN_TIMEOUT_LOG=str(log),
        MIND_SID="sid-1", MIND_AGENT="agent-a", CLAUDE_HOOK_NAME="my-hook.sh",
    )
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert list(rec) == ["ts", "timeout_s", "hook", "sid", "agent", "reason"]
    assert (rec["timeout_s"], rec["hook"], rec["sid"], rec["agent"], rec["reason"]) == (
        1, "my-hook.sh", "sid-1", "agent-a", "stdin_no_eof_within_bound",
    )
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", rec["ts"])


@BOUNDED_HOSTS_ONLY
def test_the_log_line_stays_valid_json_for_hostile_or_missing_identity(tmp_path):
    log = _log_path(tmp_path)
    _run_driver(tmp_path, "socket-idle", HOOK_STDIN_TIMEOUT_S="1", HOOK_STDIN_TIMEOUT_LOG=str(log), CLAUDE_HOOK_NAME='a"b\\c')
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert rec["hook"] == "abc" and rec["sid"] is None and rec["agent"] is None


@BOUNDED_HOSTS_ONLY
def test_a_missing_log_directory_costs_the_log_line_and_nothing_else(tmp_path):
    missing = tmp_path / "no-such-dir" / "x.jsonl"
    rc, _elapsed, got, err = _run_driver(tmp_path, "socket-idle", HOOK_STDIN_TIMEOUT_S="1", HOOK_STDIN_TIMEOUT_LOG=str(missing))
    assert rc == 0 and got == b"" and "did not reach EOF" in err and not missing.parent.exists()


@pytest.mark.parametrize(
    "kind,payload",
    [("closed", b'{"a": 1}\n'), pytest.param("socket-idle", b"", marks=BOUNDED_HOSTS_ONLY)],
    ids=["eof", "trip"],
)
def test_the_helper_fails_open_under_set_e_and_an_err_trap(tmp_path, kind, payload):
    prelude = "set -Eeuo pipefail\ntrap 'echo ERRTRAP >&2; exit 9' ERR"
    rc, _elapsed, _got, err = _run_driver(tmp_path, kind, payload, prelude=prelude, HOOK_STDIN_TIMEOUT_S="1")
    assert rc == 0 and "ERRTRAP" not in err and " AFTER" in err, err


def test_without_a_timeout_binary_the_read_is_the_plain_substitution(tmp_path):
    if os.name == "nt":
        pytest.skip("a lone cat cannot run apart from its MSYS runtime, and MSYS takes this branch on every read")
    bindir = tmp_path / "onlycat"
    bindir.mkdir()
    os.symlink(shutil.which("cat"), bindir / "cat")
    rc, _elapsed, got, err = _run_driver(tmp_path, "closed", b"hello\n\n", PATH=str(bindir))
    assert rc == 0 and got == b"hello" and "WARN" not in err


def _fake_timeout(tmp_path):
    """A BASH_ENV file whose `timeout` notes the call and fails 99. A function and not a stub on PATH: Git Bash on Windows
    puts its own directories ahead of the inherited PATH (guard-4445)."""
    marker = tmp_path / "timeout-was-called"
    rc = tmp_path / "fake-timeout.sh"
    rc.write_bytes(('timeout() { : > "%s"; return 99; }\n' % marker.as_posix()).encode("utf-8"))
    return rc.as_posix(), marker


def test_any_nonzero_timeout_status_degrades_to_empty(tmp_path):
    fake, marker = _fake_timeout(tmp_path)
    # The bounded branch is off on an MSYS host, so name a host where it is on.
    rc, _elapsed, got, err = _run_driver(tmp_path, "closed", b'{"a": 1}', prelude="OSTYPE=linux-gnu", BASH_ENV=fake)
    assert marker.exists(), "the fake timeout was never called, so this test did not exercise the bounded branch"
    assert rc == 0 and got == b"" and "rc=99" in err and "RC=0 LEN=0 AFTER" in err


def test_a_trip_with_no_log_named_writes_under_tmp_path_never_the_checkout(tmp_path):
    # The helper's default log is the live checkout's: 88 rows on one box came from this file, hook "bash", sid and agent null
    # (). The fake timeout trips on every host, so this runs where the socket cases are skipped.
    fake, marker = _fake_timeout(tmp_path)
    rc, _elapsed, got, _err = _run_driver(tmp_path, "closed", b'{"a": 1}', prelude="OSTYPE=linux-gnu", BASH_ENV=fake)
    assert marker.exists() and rc == 0 and got == b""
    lines = _log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["timeout_s"] == 8, lines


@pytest.mark.parametrize("ostype", ["msys", "cygwin"])
def test_msys_and_cygwin_hosts_never_call_timeout(tmp_path, ostype):
    fake, marker = _fake_timeout(tmp_path)
    rc, _elapsed, got, err = _run_driver(tmp_path, "closed", b"hello\n", prelude="OSTYPE=%s" % ostype, BASH_ENV=fake)
    assert not marker.exists(), "timeout was called on a %s host, where it bounds nothing" % ostype
    assert rc == 0 and got == b"hello" and "WARN" not in err


# --------------------------------------------------------------------------------------------------------------------------------
# 2. wiring, all seven
# --------------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    ['x=$(cat)', 'x="$(cat)" || exit 1', 'x=$(cat 2>/dev/null)', 'x=$(cat 2>/dev/null || echo "{}")', "input=$( cat )"],
)
def test_the_bare_cat_matcher_matches_every_shape_it_must_forbid(line):
    assert BARE_STDIN_CAT.search(line)


@pytest.mark.parametrize("line", ['a=$(cat "$f")', "b=$(cat \"$_AF\" 2>/dev/null | tr -d '\\r\\n')"])
def test_the_bare_cat_matcher_leaves_file_reads_alone(line):
    assert not BARE_STDIN_CAT.search(line)


@pytest.mark.parametrize("script", HOOKS)
def test_hook_reads_stdin_only_through_the_helper(script):
    code = _code(script)
    assert re.search(r"^\s*source\s+.*_hook_stdin\.sh", code, re.M), "%s never sources _hook_stdin.sh" % script
    assert len(re.findall(r"^\s*hook_stdin_read\s+\w+\s+\d+\s*$", code, re.M)) == 1
    assert not BARE_STDIN_CAT.search(code), "%s still has a bare stdin `cat`" % script
    assert code.index("_hook_stdin.sh") < code.index("hook_stdin_read "), "%s calls the helper before sourcing it" % script


# --------------------------------------------------------------------------------------------------------------------------------
# 3. ordering, all seven (guard-1737)
# --------------------------------------------------------------------------------------------------------------------------------


def _settings_grants():
    """{script basename: smallest configured timeout} over every settings.json hook, dispatcher-registry children included."""
    with open(SETTINGS, encoding="utf-8") as fh:
        settings = hook_registry.effective_settings(json.load(fh))
    grants = {}
    for matchers in (settings.get("hooks") or {}).values():
        for matcher in matchers or []:
            for hook in matcher.get("hooks") or []:
                timeout = hook.get("timeout")
                found = re.search(r"([A-Za-z0-9_.\-]+\.sh)\s*$", str(hook.get("command") or "").strip())
                if found and isinstance(timeout, (int, float)):
                    name = found.group(1)
                    grants[name] = timeout if name not in grants else min(grants[name], timeout)
    return grants


def _grant(script):
    """The grant, read from the place that owns it. Three hooks are not registered under their own name."""
    if script == "parked-body-gate.sh":
        # Both modes read stdin in bash. `stamp` (UserPromptSubmit) is registered WITH the argument, which the end-of-command match in
        # _settings_grants does not take; the bare registrations it does take are the PreToolUse mode, whose early exit reads the session id.
        # The ceiling has to clear the smaller of the two grants.
        with open(SETTINGS, encoding="utf-8") as fh:
            settings = hook_registry.effective_settings(json.load(fh))
        stamps = [hook.get("timeout") for matchers in (settings.get("hooks") or {}).values() for matcher in matchers or []
                  for hook in matcher.get("hooks") or []
                  if str(hook.get("command") or "").strip().endswith("parked-body-gate.sh stamp")]
        assert len(stamps) == 1 and isinstance(stamps[0], (int, float)), stamps
        return float(min(stamps[0], _settings_grants()["parked-body-gate.sh"]))
    if script == "uncommitted-edits-record.sh":
        # Run inline from tree-sync-check.sh (`echo "$input" | ... uncommitted-edits-record.sh`), so it spends that hook's grant.
        return _settings_grants()["tree-sync-check.sh"]
    if script == "zakcode-session-end-hook.sh":
        # Invoked by the zakcode harness, whose config is outside this repo: the grant its own header documents is the only one known.
        m = re.search(r'"timeout":\s*(\d+)', _read(script))
        assert m, "zakcode-session-end-hook.sh no longer documents the grant its ceiling is ordered against"
        return float(m.group(1))
    return _settings_grants()[script]


def _ceiling(script):
    calls = re.findall(r"^\s*hook_stdin_read\s+\w+\s+(\d+)\s*$", _code(script), re.M)
    assert len(calls) == 1
    return int(calls[0])


def test_the_grant_resolver_found_its_population():
    # POSITIVE CONTROL BEFORE THE PREDICATE (guard-2421): a resolver that silently under-matches would make every ordering below
    # compare against nothing. 20 is a loose floor against the measured population; it catches a collapse, not the exact roster.
    grants = _settings_grants()
    assert len(grants) >= 20, "only %d hook scripts resolved from settings.json: %s" % (len(grants), sorted(grants))


@pytest.mark.parametrize("script", HOOKS)
def test_ceiling_is_strictly_under_the_grant(script):
    ceiling, grant = _ceiling(script), _grant(script)
    assert ceiling < grant, (
        "%s: hook_stdin_read ceiling %ss must be STRICTLY under its grant %ss. At or above it the harness kills the hook mid-read "
        "and the fail-open leaves no diagnostic at all." % (script, ceiling, grant)
    )


# --------------------------------------------------------------------------------------------------------------------------------
# 4. end to end
# --------------------------------------------------------------------------------------------------------------------------------


def _hook_env(tmp_path, log):
    env_local = tmp_path / "env.local"
    env_local.write_text("STORAGE_BACKEND=own-cloud\n", encoding="utf-8")
    return _env(
        HOOK_STDIN_TIMEOUT_S="1",
        HOOK_STDIN_TIMEOUT_LOG=str(log),
        MIND_AGENT="bound-test-agent",
        OWNCLOUD_PUSH_HOOK_ENV_LOCAL=str(env_local),
        OWNCLOUD_PUSH_HOOK_DRYRUN="1",  # a push can never leave this test, whatever the code does
    )


@BOUNDED_HOSTS_ONLY
@pytest.mark.parametrize("script", sorted(E2E_RC))
def test_real_hook_returns_inside_the_bound_on_an_open_idle_socket(tmp_path, script):
    log = _log_path(tmp_path)
    rc, elapsed, out, err = _spawn([BASH, os.path.join(SCRIPTS, script)], "socket-idle", env=_hook_env(tmp_path, log))
    text = err.decode("utf-8", "replace")
    assert rc == E2E_RC[script], (rc, text)
    assert "did not reach EOF within 1s" in text and "hook=%s" % script in text, text
    assert out == b"", "a tripped hook must inject and push nothing"
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["hook"] == script
    assert elapsed < 30


@BOUNDED_HOSTS_ONLY
def test_the_wedged_hook_discards_a_whole_payload_whose_pipe_never_closes(tmp_path):
    """owncloud-push-on-write.sh with the rb-1568 signature: every byte delivered, EOF withheld.

    The control comes first. The same payload on a CLOSED stdin must print "would push": it names a governed path, so a read that
    honoured it is visible. Without that, the empty stdout asserted for the tripped run could not tell 'discarded' from 'never matched'.
    """
    script = os.path.join(SCRIPTS, "owncloud-push-on-write.sh")
    payload = json.dumps({"tool_input": {"file_path": os.path.join(REPO_ROOT, "agents", "bound-test-agent", "note.md")}}).encode("utf-8")
    log = _log_path(tmp_path)
    env = _hook_env(tmp_path, log)

    rc, _elapsed, out, err = _spawn([BASH, script], "closed", payload, env=env)
    assert rc == 0 and b"would push" in out, (rc, out, err)

    rc, elapsed, out, err = _spawn([BASH, script], "pipe-open", payload, env=env)
    assert rc == 0 and out == b"", (rc, out, err)
    assert b"did not reach EOF within 1s" in err and elapsed < 30
