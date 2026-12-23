"""The bash client of POST /v1/hooks/eval: _hook_eval.sh through evolution-record.sh ().

test_hooks_eval.py pins the daemon half. This file pins the other half, where the failures are silent:

  1. The launcher swallows or mangles the hook's stdin. The fast path consumes stdin to build the
     envelope, so every fall-through must hand the local body the EXACT bytes it was given, however
     large (an exported payload dies E2BIG past ~128 KB, guard-1187) and whatever they contain.
  2. The launcher trusts an answer it should not: a non-silent 200, a refusal, a hang, a daemon that
     needs a bearer it does not send, or an identity it guessed.
  3. The hop costs more than the body it replaces. A hook's payload can carry whole files and bash's own
     `read` takes a pipe one byte at a time, so the capture is a block read and its cost is pinned.
  4. The hop is tried again on every call while the daemon is down or wedged. A daemon that never answers
     costs the full timeout each time, so a failure opens a window in which the hop is not tried at all.
  5. The outcomes go uncounted, so no soak can state a miss rate (plan outcome 3). Every call that considers the
     hop ends in one counted outcome, a call that never considers it is not counted, the count cannot break a hook,
     and a decline (the daemon's 409, by design) is told from a failure (guard-4178).

Each test runs the REAL evolution-record.sh and _hook_eval.sh copied into the project root the in-thread
daemon serves, with a stub in place of evolution-record.py that records the bytes it was handed. The
environment is the one the harness gives a PostToolUse hook, not a hand-run shell's: no MIND_* variables,
and the agent found from a real sessions/<sid>/binding.yaml (guard-1742). A spy on the daemon records what
reached it, so "nothing happened" assertions are paired with the control that shows the same harness seeing
a call arrive (guard-2903).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from mind_api.src import lifecycle
from mind_api.src.endpoints import hooks_eval as he

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="drives a .sh through bash with a Windows path (guard-1040)")

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
SID = "sid-hook-eval-client-0001"
KEY = ("evolution-record", "PostToolUse")

# What the stub body writes next to the bytes it was handed: the names of its environment, so a payload
# leaking into the environment is visible without printing any value.
STUB = r'''import os, sys
data = sys.stdin.buffer.read()
with open(os.environ["STUB_OUT"], "wb") as fh:
    fh.write(data)
with open(os.environ["STUB_OUT"] + ".envnames", "w") as fh:
    fh.write("\n".join(sorted(os.environ)))
'''


class _Spy:
    """Everything that reaches the endpoint, in order: ("handler", agent, sid, cwd, payload) for a
    handler call and ("reject", status, code) for every refusal, 404 and 409 included."""

    def __init__(self, monkeypatch):
        self.events: list = []
        self.details: list = []          # the human-readable detail of each refusal, in the same order
        self.result = None
        original = he.HOOKS[KEY]
        original_reject = he._reject

        def handler(ctx, env):
            self.events.append(("handler", env["agent"], env["sid"], env["cwd"], env["payload"]))
            return self.result(ctx, env) if self.result else original(ctx, env)

        def reject(status, code, detail, fields=()):
            self.events.append(("reject", status, code))
            self.details.append(detail)
            return original_reject(status, code, detail, fields)

        monkeypatch.setitem(he.HOOKS, KEY, handler)
        monkeypatch.setattr(he, "_reject", reject)

    def rejects(self) -> list:
        return [e[1:] for e in self.events if e[0] == "reject"]

    def handlers(self) -> list:
        return [e[1:] for e in self.events if e[0] == "handler"]


@pytest.fixture
def staged(running_daemon, monkeypatch):
    root, port = running_daemon
    # lifecycle.runtime_dir honors RUNTIME_DIR and the client reads <root>/mind_api/state: a run that sets it (the
    # deployment-shaped runner does) sends the port file somewhere the client never looks.
    monkeypatch.delenv("RUNTIME_DIR", raising=False)
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in ("evolution-record.sh", "_hook_eval.sh"):
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    (scripts / "_paths.sh").write_text(
        'PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"\n', encoding="utf-8")
    (scripts / "_platform.sh").write_text("", encoding="utf-8")
    (scripts / "evolution-record.py").write_text(STUB, encoding="utf-8")
    state = root / "mind_api" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
    (root / "tmp").mkdir(exist_ok=True)
    binding = root / "agents" / "alpha" / "sessions" / SID
    binding.mkdir(parents=True, exist_ok=True)
    (binding / "binding.yaml").write_text("agent: alpha\n", encoding="utf-8")
    return types.SimpleNamespace(root=root, port=port, spy=_Spy(monkeypatch))


def _raw(path: str, sid: str = SID) -> bytes:
    """A hook payload with the awkward bytes a real one carries: CRLF and blank lines in the
    whitespace, a quoted string, a backslash, a newline and tab escapes, and non-ASCII text."""
    old = json.dumps('café "quoted" back\\slash\nline', ensure_ascii=False)
    new = json.dumps('日本語\ttabs  ', ensure_ascii=False)
    return ('{ "session_id" : %s,\r\n  "tool_name": "Edit",\n  "hook_event_name": "PostToolUse",\n'
            '  "tool_input": {"file_path": %s, "old_string": %s, "new_string": %s}  }\n\n'
            % (json.dumps(sid), json.dumps(path), old, new)).encode("utf-8")


def _plant(root: Path, path: Path, *, agent: str = "alpha") -> Path:
    """The sidecar evolution-prepare would have left for this path (content is irrelevant to the daemon)."""
    key = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:6]
    sess = root / "agents" / agent / "session"
    sess.mkdir(parents=True, exist_ok=True)
    sidecar = sess / f"pending-evolution-{key}.json"
    sidecar.write_text(json.dumps({"file_kind": "no-such-kind"}), encoding="utf-8")
    return sidecar


def _env(root: Path, extra: dict | None = None) -> dict:
    # PYTEST_CURRENT_TEST out: the staged root is a scratch tree, so its wrapper counts as a real call would
    # (under pytest it counts nothing into a runtime it was not pointed at, ).
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "RT_", "HOOK", "MIND_API_")) and k not in ("TMPDIR", "PYTEST_CURRENT_TEST")}
    env.update(STUB_OUT=str(root / "stub-out.bin"), TMPDIR=str(root / "tmp"))
    env.update(extra or {})
    return env


def _run(root: Path, stdin: bytes, *, cwd: Path | None = None, extra: dict | None = None):
    t0 = time.perf_counter()
    proc = subprocess.run(["bash", str(root / "core" / "scripts" / "evolution-record.sh")], input=stdin,
                          env=_env(root, extra), cwd=str(cwd or root), capture_output=True, timeout=60)
    return proc, time.perf_counter() - t0


def _stub_ran(root: Path) -> bool:
    return (root / "stub-out.bin").exists()


def _stub_bytes(root: Path) -> bytes:
    return (root / "stub-out.bin").read_bytes()


def _no_leaks(root: Path) -> None:
    assert not list((root / "tmp").glob("hook-eval.*")), "a response file was left behind"


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@contextlib.contextmanager
def _hanging_server():
    """Accepts connections at the kernel level and never answers."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.2)
    stop = threading.Event()
    held: list = []

    def loop():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
                held.append(conn)
            except OSError:
                pass

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield srv.getsockname()[1]
    finally:
        stop.set()
        thread.join(2)
        for conn in held:
            conn.close()
        srv.close()


# --- the helper's own contract: stdin goes back ---------------------------------------------------------

def _helper_then_cat(root: Path, stdin: bytes, extra: dict | None = None):
    """Source the helper, call hook_eval_try, then read stdin as a local body would. No launcher involved."""
    script = ('source "$1/core/scripts/_hook_eval.sh"; hook_eval_try evolution-record PostToolUse; rc=$?; '
              'echo "rc=$rc leftover=${HOOK_EVAL_STDIN+yes}" >&2; cat')
    return subprocess.run(["bash", "-c", script, "bash", str(root)], input=stdin, env=_env(root, extra),
                          cwd=str(root), capture_output=True, timeout=60)


@pytest.mark.parametrize("case", ["daemon-down", "declined", "non-silent-200", "no-port-file",
                                  "token-configured", "unresolved-identity", "not-json", "skip-window-active"])
def test_the_helper_hands_stdin_back_exactly_whatever_it_returns(staged, case):
    """The contract every launcher relies on: unless the call was served, the next reader of fd 0 gets the
    bytes the hook was handed. Whether the hop read stdin (daemon-down, declined, non-silent-200) or never
    touched it (no-port-file, token-configured, skip-window-active), the bytes must come back."""
    target = staged.root / "target.py"
    raw = _raw(str(target))
    extra: dict = {}
    if case == "daemon-down":
        (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")
    elif case == "declined":
        _plant(staged.root, target)
    elif case == "non-silent-200":
        staged.spy.result = lambda ctx, env: (0, "advisory\n", "")
    elif case == "no-port-file":
        (staged.root / "mind_api" / "state" / "daemon.port").unlink()
    elif case == "token-configured":
        extra["MIND_API_TOKEN"] = "not-a-real-token"
    elif case == "unresolved-identity":
        raw = _raw(str(target), sid="sid-without-a-binding")
    elif case == "skip-window-active":
        _arm(staged.root, 25)
    else:
        raw = b"not json at all\n"
    proc = _helper_then_cat(staged.root, raw, extra)
    assert b"rc=1 leftover=\n" in proc.stderr, proc.stderr     # and no copy of the payload left in the caller's shell
    assert proc.stdout == raw
    _no_leaks(staged.root)


def test_a_served_call_does_not_put_stdin_back_because_the_caller_exits(staged):
    raw = _raw(str(staged.root / "target.py"))
    proc = _helper_then_cat(staged.root, raw)
    assert b"rc=0 leftover=\n" in proc.stderr, proc.stderr
    assert proc.stdout == b"", "control: the read really did consume stdin, so the cases above prove a restore"
    assert len(staged.spy.handlers()) == 1


# --- the served path -------------------------------------------------------------------------

def test_a_call_the_daemon_serves_never_reaches_the_local_body(staged):
    target = staged.root / "target.py"
    raw = _raw(str(target))
    proc, _ = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert not _stub_ran(staged.root), "the local body ran although the daemon served the call"
    assert len(staged.spy.handlers()) == 1 and staged.spy.rejects() == []
    agent, sid, cwd, payload = staged.spy.handlers()[0]
    assert (agent, sid, cwd) == ("alpha", SID, str(staged.root.resolve()))
    assert payload == json.loads(raw), "the payload must reach the daemon spliced in verbatim"
    _no_leaks(staged.root)


# --- every fall-through hands the local body the exact bytes --------------------------------------

def test_a_declined_call_runs_the_local_body_on_exactly_the_bytes_the_hook_was_handed(staged):
    target = staged.root / "target.py"
    raw = _raw(str(target))
    _plant(staged.root, target)
    proc, _ = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert _stub_bytes(staged.root) == raw
    assert staged.spy.rejects() == [(409, "needs_local_body")]
    _no_leaks(staged.root)


@pytest.mark.parametrize("planted", [False, True], ids=["served", "declined"])
def test_a_payload_far_past_the_argv_ceiling_is_neither_lost_nor_exported(staged, planted):
    target = staged.root / "target.py"
    raw = json.dumps({"session_id": SID, "tool_name": "Write", "hook_event_name": "PostToolUse",
                      "tool_input": {"file_path": str(target), "content": "x" * 300_000}}).encode("utf-8")
    if planted:
        _plant(staged.root, target)
    proc, _ = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout) == (0, b"")
    if planted:
        assert _stub_bytes(staged.root) == raw, "300 KB must survive the replay (E2BIG would drop the run)"
        names = (staged.root / "stub-out.bin.envnames").read_text(encoding="utf-8").split("\n")
        assert "HOOK_EVAL_STDIN" not in names, "the payload must never be exported"
    else:
        assert not _stub_ran(staged.root)
    _no_leaks(staged.root)


def test_a_dead_daemon_costs_a_fast_refusal_and_the_local_body_runs(staged):
    (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")
    raw = _raw(str(staged.root / "target.py"))
    proc, secs = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert _stub_bytes(staged.root) == raw
    assert staged.spy.events == []
    assert secs < 5, f"a refused connection must not wait out the timeout ({secs:.1f}s)"
    _no_leaks(staged.root)


def test_a_missing_port_file_means_no_hop_and_the_local_body_runs(staged):
    (staged.root / "mind_api" / "state" / "daemon.port").unlink()
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw)
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert staged.spy.events == []


def test_the_rollback_flag_turns_the_hop_off(staged):
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw, extra={"HOOKS_DAEMON_ENABLED": "0"})
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert staged.spy.events == []
    # control: the same call with the flag on is a served call, so the zero above is the flag's doing.
    _run(staged.root, raw, extra={"HOOKS_DAEMON_ENABLED": "1"})
    assert len(staged.spy.handlers()) == 1


@pytest.mark.parametrize("result", [(0, "advisory\n", ""), (2, "", "blocked\n")],
                         ids=["advisory-output", "a-block"])
def test_only_the_silent_pass_counts_as_served(staged, result):
    """The daemon answering 200 is not enough: a body that says the hook printed or blocked is not
    something a launcher that just exits 0 may act on, so it runs its own body."""
    staged.spy.result = lambda ctx, env: result
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert _stub_bytes(staged.root) == raw
    assert len(staged.spy.handlers()) == 1 and staged.spy.rejects() == []
    _no_leaks(staged.root)


def test_a_daemon_that_never_answers_is_waited_on_for_the_timeout_and_no_longer(staged):
    raw = _raw(str(staged.root / "target.py"))
    with _hanging_server() as port:
        (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
        proc, secs = _run(staged.root, raw)
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert 1.5 <= secs < 8, f"expected to wait out --max-time 2 and then run the body, took {secs:.1f}s"
    _no_leaks(staged.root)


# --- what the launcher refuses to guess ------------------------------------------------------------

@pytest.mark.parametrize("stdin", [b"", b"not json at all\n", b'{"tool_name": "Edit"}'],
                         ids=["empty", "not-json", "no-session-id"])
def test_a_payload_that_names_no_session_makes_no_call_and_still_reaches_the_body(staged, stdin):
    proc, _ = _run(staged.root, stdin)
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert _stub_bytes(staged.root) == stdin
    assert staged.spy.events == []


@pytest.mark.parametrize("event", ["PreToolUse", "UserPromptSubmit", None], ids=["pre", "other", "names-none"])
def test_a_payload_that_names_another_event_or_none_makes_no_call_and_still_reaches_the_body(staged, event):
    """The launcher names the event it serves and the payload must say the same ( u5: one command
    string is bound to two events elsewhere, and the harness gives both the same environment). Everything else
    here is a well-formed, bound call, so the event is the only reason for the missing hop."""
    served = _raw(str(staged.root / "target.py"))
    key = b'"hook_event_name": "PostToolUse"'
    raw = served.replace(b"  " + key + b",\n", b"") if event is None else served.replace(
        key, b'"hook_event_name": ' + json.dumps(event).encode("ascii"))
    assert raw != served, "the edit must have landed"
    proc, _ = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert _stub_bytes(staged.root) == raw
    assert staged.spy.events == []
    # control: the same call naming the event the launcher serves is a served one.
    (staged.root / "stub-out.bin").unlink()
    _run(staged.root, served)
    assert len(staged.spy.handlers()) == 1 and not _stub_ran(staged.root)


def _helper_with_claim(root: Path, stdin: bytes, *claim: str, extra: dict | None = None):
    """Source the helper and call hook_eval_try with exactly these arguments, then read stdin as a body would."""
    script = ('source "$1/core/scripts/_hook_eval.sh"; hook_eval_try "${@:2}"; rc=$?; '
              'echo "rc=$rc leftover=${HOOK_EVAL_STDIN+yes}" >&2; cat')
    return subprocess.run(["bash", "-c", script, "bash", str(root), *claim], input=stdin, env=_env(root, extra),
                          cwd=str(root), capture_output=True, timeout=60)


def _as_event(raw: bytes, event: str) -> bytes:
    out = raw.replace(b'"hook_event_name": "PostToolUse"', b'"hook_event_name": ' + json.dumps(event).encode("ascii"))
    assert out != raw or event == "PostToolUse", "the edit must have landed"
    return out


@pytest.mark.parametrize("claim", [("PreToolUse", "PostToolUse"), ("PostToolUse", "PreToolUse")],
                         ids=["post-claimed-last", "post-claimed-first"])
def test_a_claim_of_several_events_sends_the_one_the_payload_names_whatever_the_order(staged, claim):
    """The event on the envelope is the payload's, not the first or the last of the claim. Post is served for
    this hook and Pre is not, so the Post call is a served one and the Pre call is the daemon's 404, whose
    detail names the event that was sent."""
    post = _raw(str(staged.root / "target.py"))
    pre = _as_event(post, "PreToolUse")
    served = _helper_with_claim(staged.root, post, "evolution-record", *claim)
    assert (served.returncode, served.stdout) == (0, b"") and b"rc=0 leftover=\n" in served.stderr, served.stderr
    assert len(staged.spy.handlers()) == 1 and staged.spy.rejects() == []
    assert _counts(staged.root) == {"served": 1}
    refused = _helper_with_claim(staged.root, pre, "evolution-record", *claim)
    assert b"rc=1 leftover=\n" in refused.stderr and refused.stdout == pre, refused.stderr
    assert staged.spy.rejects() == [(404, "hook_not_served")]
    assert _counts(staged.root) == {"served": 1, "http": 1}, "a 404 is a failure of the claim, not a decline"
    assert "evolution-record / PreToolUse" in staged.spy.details[-1], staged.spy.details
    assert len(staged.spy.handlers()) == 1, "the 404 is before any handler"
    _no_leaks(staged.root)


@pytest.mark.parametrize("event", ["UserPromptSubmit", "Stop", "pretooluse", "POSTTOOLUSE", "PostToolUseFailure", "PostTool"],
                         ids=["other", "stop", "wrong-case-pre", "wrong-case-post", "longer-than-a-claimed-event",
                              "shorter-than-a-claimed-event"])
def test_an_event_outside_a_claim_of_several_makes_no_call_and_the_body_gets_the_bytes(staged, event):
    raw = _as_event(_raw(str(staged.root / "target.py")), event)
    proc = _helper_with_claim(staged.root, raw, "evolution-record", "PreToolUse", "PostToolUse")
    assert b"rc=1 leftover=\n" in proc.stderr and proc.stdout == raw, proc.stderr
    assert staged.spy.events == []
    # control: a claim that does name the event is a call, so the zero above is the claim's doing.
    again = _helper_with_claim(staged.root, raw, "evolution-record", event)
    assert b"rc=1 leftover=\n" in again.stderr and again.stdout == raw
    assert staged.spy.rejects() == [(404, "hook_not_served")]


@pytest.mark.parametrize("claim", [(), ("",), ("Post Tool",), ("Post-Tool",), ("Post1",), ("PostToolUse", ""),
                                   ("PostToolUse", "Pre Tool"), ("PostToolUse", "Pre;touch")],
                         ids=["no-event", "empty", "space", "hyphen", "digit", "empty-second", "space-second",
                              "metacharacter-second"])
def test_a_claim_with_no_event_or_a_malformed_one_makes_no_call_and_the_body_gets_the_bytes(staged, claim):
    """Every event in the claim is checked, not only the first: the last rows are a good claim with a bad one after it.
    A claim that is wrong on its face is refused before stdin is read (`timeout`, which does the read, is never launched)."""
    log = staged.root / "timeout-argv.log"
    extra = {"PATH": _fake_timeout(staged.root, log)}
    raw = _raw(str(staged.root / "target.py"))
    proc = _helper_with_claim(staged.root, raw, "evolution-record", *claim, extra=extra)
    assert b"rc=1 leftover=\n" in proc.stderr and proc.stdout == raw, proc.stderr
    assert staged.spy.events == []
    assert not log.exists(), "the claim was refused only after stdin had been read"
    # control: the well-formed claim for the same payload is a served call, and it does read stdin through `timeout`.
    control = _helper_with_claim(staged.root, raw, "evolution-record", "PostToolUse", extra=extra)
    assert b"rc=0 leftover=\n" in control.stderr and control.stdout == b""
    assert len(staged.spy.handlers()) == 1 and log.read_text().split() == ["8"]


@pytest.mark.parametrize("sid", ["sid-without-a-binding", "a/b", "..x", "has space"],
                         ids=["unbound", "slash", "dotdot", "space"])
def test_an_identity_that_cannot_be_resolved_is_never_guessed(staged, sid):
    raw = _raw(str(staged.root / "target.py"), sid=sid)
    proc, _ = _run(staged.root, raw)
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert staged.spy.events == []


@pytest.mark.parametrize("sid", ["a/b", "..x", "has space"], ids=["slash", "dotdot", "space"])
def test_a_malformed_session_id_is_never_sent_even_when_the_environment_names_the_agent(staged, sid):
    """With the agent known from the environment no binding is needed, so the shape check on the sid
    is the only guard between a hostile payload and an envelope the daemon would have to refuse."""
    target = staged.root / "target.py"
    raw = _raw(str(target), sid=sid)
    proc, _ = _run(staged.root, raw, extra={"MIND_AGENT": "alpha"})
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert staged.spy.events == []
    # control: the same environment with a well-formed sid is a call.
    (staged.root / "stub-out.bin").unlink()
    _run(staged.root, _raw(str(target)), extra={"MIND_AGENT": "alpha"})
    assert len(staged.spy.handlers()) == 1


def test_the_agent_comes_from_the_environment_first_as_the_script_resolves_it(staged):
    target = staged.root / "target.py"
    raw = _raw(str(target))
    _plant(staged.root, target, agent="bravo")
    proc, _ = _run(staged.root, raw, extra={"MIND_AGENT": "bravo"})
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert [h[0] for h in staged.spy.handlers()] == ["bravo"], "the binding says alpha; the env must win"
    assert staged.spy.rejects() == [(409, "needs_local_body")]


def test_a_decoy_session_id_before_the_real_one_is_caught_by_the_daemon(staged):
    """The wrapper cannot parse JSON, so it takes the first "session_id" key it sees. A nested one that
    comes first yields a wrong sid, and the endpoint's cross-check against the payload refuses it."""
    target = staged.root / "target.py"
    raw = ('{"tool_input": {"session_id": "decoy-sid", "file_path": %s}, "session_id": %s, '
           '"tool_name": "Edit", "hook_event_name": "PostToolUse"}' % (
               json.dumps(str(target)), json.dumps(SID))).encode("utf-8")
    proc, _ = _run(staged.root, raw, extra={"MIND_AGENT": "alpha"})
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert staged.spy.rejects() == [(400, "envelope_conflict")]
    assert staged.spy.handlers() == []


def test_a_working_directory_that_would_need_escaping_is_not_worth_a_hop(staged):
    weird = staged.root / 'we"ird'
    try:
        weird.mkdir()
    except OSError:
        pytest.skip("this filesystem cannot name a directory with a quote")
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw, cwd=weird)
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert staged.spy.events == []
    # control: the same call from an ordinary directory is a served call.
    (staged.root / "stub-out.bin").unlink()
    _run(staged.root, raw)
    assert len(staged.spy.handlers()) == 1 and not _stub_ran(staged.root)


# --- a daemon that wants a bearer is not paid a hop it will refuse -----------------------------------

@pytest.mark.parametrize("where,skipped", [
    ("env", True), ("env-local", True), ("env-local-comment", True), ("env-local-unrelated", False),
], ids=["token-in-env", "token-in-env-local", "token-mentioned-in-a-comment", "unrelated-env-local"])
def test_a_configured_token_means_no_hop_because_the_daemon_would_refuse_it(staged, where, skipped):
    raw = _raw(str(staged.root / "target.py"))
    extra = {}
    if where == "env":
        extra["MIND_API_TOKEN"] = "not-a-real-token"
    elif where == "env-local":
        (staged.root / ".env.local").write_text("OTHER=1\nMIND_API_TOKEN=not-a-real-token\n", encoding="utf-8")
    elif where == "env-local-comment":
        (staged.root / ".env.local").write_text("# MIND_API_TOKEN=\n", encoding="utf-8")
    else:
        (staged.root / ".env.local").write_text("OTHER=1\n", encoding="utf-8")
    proc, _ = _run(staged.root, raw, extra=extra)
    assert proc.returncode == 0
    if skipped:
        assert staged.spy.events == [] and _stub_bytes(staged.root) == raw
    else:
        assert len(staged.spy.handlers()) == 1 and not _stub_ran(staged.root)


# --- stdin is bounded ------------------------------------------------------------------------------

def test_a_stdin_that_never_reaches_eof_is_bounded_and_the_body_still_gets_the_bytes(staged):
    raw = _raw(str(staged.root / "target.py"))
    proc = subprocess.Popen(
        ["bash", str(staged.root / "core" / "scripts" / "evolution-record.sh")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=_env(staged.root, {"HOOK_STDIN_TIMEOUT_S": "1"}), cwd=str(staged.root))
    try:
        proc.stdin.write(raw)
        proc.stdin.flush()
        t0 = time.perf_counter()
        rc = proc.wait(timeout=20)       # the writer keeps the pipe open: only the bound can end this
        secs = time.perf_counter() - t0
    finally:
        proc.stdin.close()
        proc.stdout.close()
        proc.stderr.close()
        proc.kill()
    assert rc == 0
    assert 0.8 <= secs < 8, f"the read must give up after about HOOK_STDIN_TIMEOUT_S, took {secs:.1f}s"
    assert _stub_bytes(staged.root) == raw
    assert staged.spy.events == [], "a payload that never finished arriving must not be sent on"


def _fake_timeout(root: Path, log: Path) -> str:
    """A `timeout` first on PATH that records the bound it was given, then runs the real one."""
    bindir = root / "fakebin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "timeout"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$1" >> "{log}"\nexec "{shutil.which("timeout")}" "$@"\n',
                      encoding="utf-8")
    script.chmod(0o755)
    return f"{bindir}{os.pathsep}{os.environ['PATH']}"


@pytest.mark.skipif(shutil.which("timeout") is None, reason="needs the real timeout to wrap")
@pytest.mark.parametrize("value,bound", [(None, "8"), ("5", "5"), ("0", "8"), ("-3", "8"), ("abc", "8")],
                         ids=["unset", "valid-control", "zero", "negative", "word"])
def test_the_read_is_bounded_by_the_setting_only_when_it_is_a_positive_whole_number(staged, value, bound):
    """`timeout 0` means no bound at all and a bad number makes it refuse to run: either would un-bound or break
    the read, so anything but a positive whole number is replaced by the default."""
    log = staged.root / "timeout-argv.log"
    extra = {"PATH": _fake_timeout(staged.root, log)}
    if value is not None:
        extra["HOOK_STDIN_TIMEOUT_S"] = value
    target = staged.root / "target.py"
    _plant(staged.root, target)
    raw = _raw(str(target))
    proc, _ = _run(staged.root, raw, extra=extra)
    assert proc.returncode == 0
    assert log.read_text().split() == [bound]
    assert len(staged.spy.handlers()) == 1 and _stub_bytes(staged.root) == raw


@pytest.mark.parametrize("timeout_cmd", ["absent", "cannot-run", "present"],
                         ids=["no-timeout-command", "timeout-that-cannot-run", "control-timeout-present"])
def test_without_a_working_timeout_there_is_no_hop_and_nothing_is_taken_from_stdin(staged, timeout_cmd):
    """The block reader is `timeout N cat`. Where it is missing or cannot run, no byte may have been taken:
    the hop is skipped and the local body reads its own stdin. The control keeps the same restricted PATH and
    only adds `timeout` (and what it runs), so the difference between the cases is that one command."""
    needed = ["bash", "dirname", "mkdir", "python3", "cat", "curl"] + (["timeout"] if timeout_cmd == "present" else [])
    missing = [n for n in needed if shutil.which(n) is None]
    if missing:
        pytest.skip(f"needs {missing} on PATH")
    bindir = staged.root / "restricted-bin"
    bindir.mkdir()
    for name in needed:
        (bindir / name).symlink_to(shutil.which(name))
    if timeout_cmd == "cannot-run":
        script = bindir / "timeout"
        script.write_text("#!/bin/sh\nexit 127\n", encoding="utf-8")
        script.chmod(0o755)
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw, extra={"PATH": str(bindir)})
    assert proc.returncode == 0
    if timeout_cmd == "present":
        assert len(staged.spy.handlers()) == 1 and not _stub_ran(staged.root)
    else:
        assert staged.spy.events == [] and _stub_bytes(staged.root) == raw


def test_a_read_that_dies_before_it_reports_still_hands_every_byte_back(staged):
    """`timeout`'s status travels as a trailer printed after the read, and the trailer is also what protects the
    payload's trailing newlines from the substitution. If the substitution is killed before it, the bytes already
    passed on are all there is: they must go back to the body (minus those newlines, which JSON does not care
    about), and nothing is sent."""
    bindir = staged.root / "dying-bin"
    bindir.mkdir()
    script = bindir / "timeout"
    script.write_text("#!/bin/sh\ncat\nkill -9 $PPID\n", encoding="utf-8")
    script.chmod(0o755)
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw, extra={"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"})
    assert proc.returncode == 0
    assert staged.spy.events == [] and _stub_bytes(staged.root) == raw.rstrip(b"\n")


@pytest.mark.parametrize("ostype,hops", [("linux-gnu", True), ("msys", False), ("cygwin", False)],
                         ids=["control-linux", "msys", "cygwin"])
def test_a_windows_shell_gets_no_hop_because_timeout_cannot_bound_a_windows_pipe(staged, ostype, hops):
    target = staged.root / "target.py"
    _plant(staged.root, target)
    raw = _raw(str(target))
    proc, _ = _run(staged.root, raw, extra={"OSTYPE": ostype})
    assert proc.returncode == 0
    assert _stub_bytes(staged.root) == raw
    assert len(staged.spy.handlers()) == (1 if hops else 0)


@pytest.mark.parametrize("extra,hops", [
    ({"HOOK_EVAL_ON_MSYS": "1", "HOOK_DISPATCHER_STDIN_EOF": "1"}, True),
    ({"HOOK_EVAL_ON_MSYS": "1"}, False),
    ({"HOOK_DISPATCHER_STDIN_EOF": "1"}, False),
    ({"HOOK_EVAL_ON_MSYS": "1", "HOOK_DISPATCHER_STDIN_EOF": "yes"}, False),
], ids=["opted-in-and-dispatched", "opted-in-only", "dispatched-only", "another-marker-value"])
def test_a_windows_shell_hops_only_for_a_launcher_that_opted_in_under_the_dispatcher(staged, extra, hops):
    target = staged.root / "target.py"
    _plant(staged.root, target)
    raw = _raw(str(target))
    proc, _ = _run(staged.root, raw, extra={"OSTYPE": "msys", **extra})
    assert proc.returncode == 0
    assert _stub_bytes(staged.root) == raw
    assert len(staged.spy.handlers()) == (1 if hops else 0)


# --- the hop must cost less than the body it replaces ------------------------------------------------

def test_a_payload_in_the_megabytes_costs_the_hop_blocks_not_bytes(staged):
    """bash's own `read` takes a pipe one byte at a time (about 1.4 us a byte: 0.4 s for 300 KB), and the payload
    of a PostToolUse hook can carry whole files. With the daemon down (hop tried and refused, local body run on
    the exact bytes) 2 MB must stay far below what the byte-wise read alone costs (about 3 s)."""
    (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")
    raw = _raw(str(staged.root / "target.py")) + b" " * (2 * 1024 * 1024)
    proc, secs = _run(staged.root, raw)
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert secs < 1.5, f"2 MB took {secs:.2f}s through the launcher"


# --- a daemon that is not serving is not asked again for a while -------------------------------------------

def _marker(root: Path) -> Path:
    return root / "mind_api" / "state" / "hook-eval-skip"


def _fake_curl(root: Path, log: Path) -> str:
    """A `curl` first on PATH that records each launch, then runs the real one: the number of attempts made."""
    real = shutil.which("curl")
    if real is None:
        pytest.skip("needs curl on PATH")
    bindir = root / "fakebin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "curl"
    script.write_text(f'#!/bin/sh\nprintf "x\\n" >> "{log}"\nexec "{real}" "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    return f"{bindir}{os.pathsep}{os.environ['PATH']}"


def _launches(log: Path) -> int:
    return len(log.read_text().split()) if log.exists() else 0


def _arm(root: Path, ahead: int, content: str | None = None) -> Path:
    """Plant the marker a failure would have left, its window ending `ahead` seconds from now (a relative time,
    guard-4364), with the port file older than the marker the way a daemon that has not restarted since leaves it."""
    now = time.time()
    state = root / "mind_api" / "state"
    os.utime(state / "daemon.port", (now - 60, now - 60))
    marker = _marker(root)
    marker.write_text(f"{int(now) + ahead}\n" if content is None else content, encoding="utf-8")
    os.utime(marker, (now - 5, now - 5))
    return marker


def _point_at_a_dead_daemon(root: Path) -> None:
    (root / "mind_api" / "state" / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")


def test_a_refused_connection_opens_a_window_and_the_next_call_makes_no_attempt(staged):
    """The second call neither connects nor reads stdin (no `timeout`, no `curl`), and still hands the body its bytes."""
    curl_log, timeout_log = staged.root / "curl.log", staged.root / "timeout.log"
    _fake_timeout(staged.root, timeout_log)
    extra = {"PATH": _fake_curl(staged.root, curl_log)}
    _point_at_a_dead_daemon(staged.root)
    raw = _raw(str(staged.root / "target.py"))
    before = int(time.time())
    proc, _ = _run(staged.root, raw, extra=extra)
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert (_launches(curl_log), _launches(timeout_log)) == (1, 1)
    assert before + 30 <= int(_marker(staged.root).read_text()) <= int(time.time()) + 30, "the default window is 30 s"

    (staged.root / "stub-out.bin").unlink()
    proc, _ = _run(staged.root, raw, extra=extra)
    assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert (_launches(curl_log), _launches(timeout_log)) == (1, 1), "inside the window nothing is launched or read"
    assert proc.stderr == b""

    # control: with the marker gone the same call tries again, so the zero above is the window's doing.
    _marker(staged.root).unlink()
    (staged.root / "stub-out.bin").unlink()
    _run(staged.root, raw, extra=extra)
    assert (_launches(curl_log), _launches(timeout_log)) == (2, 2)
    _no_leaks(staged.root)


def test_a_daemon_that_never_answers_costs_the_timeout_once_per_window_not_once_per_call(staged):
    curl_log = staged.root / "curl.log"
    extra = {"PATH": _fake_curl(staged.root, curl_log)}
    raw = _raw(str(staged.root / "target.py"))
    with _hanging_server() as port:
        (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
        first_proc, first = _run(staged.root, raw, extra=extra)
        (staged.root / "stub-out.bin").unlink()
        second_proc, second = _run(staged.root, raw, extra=extra)
    assert first_proc.returncode == 0 == second_proc.returncode and _stub_bytes(staged.root) == raw
    assert 1.5 <= first < 8, f"control: the first call waits out --max-time 2, took {first:.1f}s"
    assert second < 1.0, f"the second call is inside the window and must not wait, took {second:.1f}s"
    assert _launches(curl_log) == 1
    _no_leaks(staged.root)


@pytest.mark.parametrize("ahead,skipped", [(25, True), (30, True), (0, False), (-5, False), (40, False)],
                         ids=["inside", "at-the-limit", "ends-now", "ended", "further-ahead-than-a-window"])
def test_only_a_window_that_is_still_open_and_no_longer_than_one_window_is_honoured(staged, ahead, skipped):
    """The last row is a clock that stepped back after the marker was written: more than one window ahead cannot have
    been written by this setting, so it counts for nothing instead of switching the hop off for days."""
    _arm(staged.root, ahead)
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw)
    assert proc.returncode == 0
    assert _stub_ran(staged.root) is skipped
    assert len(staged.spy.handlers()) == (0 if skipped else 1)


@pytest.mark.parametrize("content", ["", "\n", "abc\n", "-5\n", "12.5\n", "1e12\n", "42 43\n", "0x7fffffff\n", "09\n",
                                     "99999999999999999999999\n", "\x00\x00\n"],
                         ids=["empty", "blank-line", "word", "negative", "fraction", "exponent", "two-numbers", "hex",
                              "leading-zero-not-octal", "overflowing", "nul-bytes"])
def test_a_marker_that_is_not_a_plain_number_counts_for_nothing_and_says_nothing(staged, content):
    _arm(staged.root, 0, content=content)
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert len(staged.spy.handlers()) == 1 and not _stub_ran(staged.root), "the hop was made and served"


def test_a_daemon_that_restarted_since_the_failure_is_tried_at_once(staged):
    raw = _raw(str(staged.root / "target.py"))
    _arm(staged.root, 25)
    _run(staged.root, raw)
    assert _stub_bytes(staged.root) == raw and staged.spy.events == [], "control: the window holds until the daemon restarts"
    (staged.root / "stub-out.bin").unlink()
    lifecycle.write_pid_and_port_atomic(staged.root, 12345, staged.port)      # what a daemon start does
    proc, _ = _run(staged.root, raw)
    assert proc.returncode == 0 and not _stub_ran(staged.root)
    assert len(staged.spy.handlers()) == 1, "a port file newer than the marker ends the window"


def test_the_window_ends_by_itself(staged):
    curl_log = staged.root / "curl.log"
    extra = {"PATH": _fake_curl(staged.root, curl_log), "HOOK_EVAL_SKIP_S": "3"}
    _point_at_a_dead_daemon(staged.root)
    raw = _raw(str(staged.root / "target.py"))
    _run(staged.root, raw, extra=extra)
    _run(staged.root, raw, extra=extra)
    assert _launches(curl_log) == 1, "control: the second call is inside the window"
    time.sleep(3.4)                        # the clock counts whole seconds, so a 3 s window is over after 3 s and a bit
    _run(staged.root, raw, extra=extra)
    assert _launches(curl_log) == 2


@pytest.mark.parametrize("value,window", [(None, 30), ("7", 7), ("0", 30), ("-3", 30), ("abc", 30), ("1.5", 30),
                                          ("9999999", 30)],
                         ids=["unset", "valid-control", "zero", "negative", "word", "fraction", "too-long"])
def test_the_window_is_the_setting_only_when_it_is_a_positive_whole_number(staged, value, window):
    _point_at_a_dead_daemon(staged.root)
    before = int(time.time())
    _run(staged.root, _raw(str(staged.root / "target.py")), extra={} if value is None else {"HOOK_EVAL_SKIP_S": value})
    assert before + window <= int(_marker(staged.root).read_text()) <= int(time.time()) + window


@pytest.mark.parametrize("answer", ["declined", "advisory-output", "a-block"])
def test_an_answer_from_the_daemon_opens_no_window_because_the_daemon_is_up(staged, answer):
    curl_log = staged.root / "curl.log"
    extra = {"PATH": _fake_curl(staged.root, curl_log)}
    target = staged.root / "target.py"
    if answer == "declined":
        _plant(staged.root, target)
    else:
        staged.spy.result = lambda ctx, env: (0, "advisory\n", "") if answer == "advisory-output" else (2, "", "blocked\n")
    raw = _raw(str(target))
    for _ in range(2):
        (staged.root / "stub-out.bin").unlink(missing_ok=True)
        proc, _ = _run(staged.root, raw, extra=extra)
        assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert _launches(curl_log) == 2 and not _marker(staged.root).exists()
    assert len(staged.spy.handlers()) == 2, "both calls reached the daemon: the second was not skipped"


def test_a_marker_that_cannot_be_written_is_no_window_and_no_error(staged):
    """A directory where the file would go: the write fails, the hook still exits 0 in silence, and the next call
    simply tries again. A live daemon is still served past it."""
    curl_log = staged.root / "curl.log"
    extra = {"PATH": _fake_curl(staged.root, curl_log)}
    _marker(staged.root).mkdir()
    raw = _raw(str(staged.root / "target.py"))
    served, _ = _run(staged.root, raw, extra=extra)
    assert (served.returncode, served.stderr) == (0, b"") and not _stub_ran(staged.root)
    _point_at_a_dead_daemon(staged.root)
    for expected in (2, 3):
        proc, _ = _run(staged.root, raw, extra=extra)
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
        assert _stub_bytes(staged.root) == raw and _launches(curl_log) == expected
        (staged.root / "stub-out.bin").unlink()


def test_the_window_belongs_to_the_daemon_whose_port_file_the_call_used(staged):
    """RT_PORT_FILE names the daemon (a test daemon's own runtime dir): its failure must not silence the shared one."""
    curl_log = staged.root / "curl.log"
    alt = staged.root / "alt-state"
    alt.mkdir()
    (alt / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")
    extra = {"PATH": _fake_curl(staged.root, curl_log), "RT_PORT_FILE": str(alt / "daemon.port")}
    raw = _raw(str(staged.root / "target.py"))
    _run(staged.root, raw, extra=extra)
    assert (alt / "hook-eval-skip").exists() and not _marker(staged.root).exists()
    (staged.root / "stub-out.bin").unlink()
    _run(staged.root, raw, extra=extra)
    assert _launches(curl_log) == 1, "the alternate daemon's window holds"
    (staged.root / "stub-out.bin").unlink()
    proc, _ = _run(staged.root, raw, extra={"PATH": extra["PATH"]})
    assert proc.returncode == 0 and not _stub_ran(staged.root)
    assert len(staged.spy.handlers()) == 1 and _launches(curl_log) == 2, "control: the shared daemon is still asked"


# --- every call that considers the hop ends in one counted outcome ---------------------------------------

CENSUS = CORE_SCRIPTS / "hook-eval-census.sh"
HOOK = "evolution-record"
CLASSES = {"served", "declined", "skip", "noport", "refused", "timeout", "curl", "http", "body"}


def _counts(root: Path, hook: str = HOOK) -> dict:
    """{class: count} for one hook: the size of each hook-eval-count.<hook>.<class> file beside daemon.port."""
    state = root / "mind_api" / "state"
    return {p.name.rsplit(".", 1)[1]: p.stat().st_size
            for p in sorted(state.glob(f"hook-eval-count.{hook}.*")) if p.is_file()}


def _failing_curl(root: Path, rc: int, printed: str = "") -> str:
    """A `curl` first on PATH that prints `printed` on stdout (what `-w '%{http_code}'` would) and exits with this
    status without connecting."""
    bindir = root / "fakebin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "curl"
    script.write_text(f"#!/bin/sh\nprintf %s '{printed}'\nexit {rc}\n", encoding="utf-8")
    script.chmod(0o755)
    return f"{bindir}{os.pathsep}{os.environ['PATH']}"


def _census(*args: str):
    return subprocess.run(["bash", str(CENSUS), *args], capture_output=True, text=True, timeout=60)


def test_the_classes_are_the_ones_the_plan_counts_and_the_helper_is_their_only_list():
    out = subprocess.run(["bash", "-c", 'source "$1"; echo $HOOK_EVAL_CLASSES', "bash", str(CORE_SCRIPTS / "_hook_eval.sh")],
                         capture_output=True, text=True, timeout=30)
    assert set(out.stdout.split()) == CLASSES and len(out.stdout.split()) == len(CLASSES)
    assert "served skip" not in CENSUS.read_text(encoding="utf-8"), "the census must read the helper's list, not carry its own"


def test_a_served_call_is_counted_and_the_count_accumulates(staged):
    raw = _raw(str(staged.root / "target.py"))
    for expected in (1, 2, 3):
        proc, _ = _run(staged.root, raw)
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
        assert _counts(staged.root) == {"served": expected}
    assert len(staged.spy.handlers()) == 3 and not _stub_ran(staged.root), "control: the daemon served all three"
    _no_leaks(staged.root)


def _engine_failure(ctx, env):
    raise RuntimeError("the engine failed")


def _arrange_miss(staged, kind: str) -> dict:
    """Set up one kind of miss and return the extra environment its call needs."""
    state = staged.root / "mind_api" / "state"
    if kind == "declined":
        _plant(staged.root, staged.root / "target.py")                       # a sidecar to finalize: the daemon declines
    elif kind == "engine-failure":
        staged.spy.result = _engine_failure                                  # the handler raises: the daemon says 5xx
    elif kind == "body":
        staged.spy.result = lambda ctx, env: (0, "advisory\n", "")           # a 200 that is not the silent pass
    elif kind == "refused":
        _point_at_a_dead_daemon(staged.root)
    elif kind == "curl":
        return {"PATH": _failing_curl(staged.root, 56)}                      # a failure that is neither refused nor timed out
    elif kind == "noport":
        (state / "daemon.port").unlink()
    elif kind == "noport-garbage":
        (state / "daemon.port").write_text("not-a-port\n", encoding="utf-8")
    else:
        raise AssertionError(kind)
    return {}


@pytest.mark.parametrize("kind,cls", [("declined", "declined"), ("engine-failure", "http"), ("body", "body"),
                                      ("refused", "refused"), ("curl", "curl"), ("noport", "noport"),
                                      ("noport-garbage", "noport")],
                         ids=["declined-409", "engine-failure-5xx", "non-silent-200", "refused", "other-curl-failure",
                              "no-port-file", "unreadable-port-file"])
def test_every_kind_of_miss_is_counted_under_its_own_class_and_the_body_still_runs(staged, kind, cls):
    extra = _arrange_miss(staged, kind)
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw, extra=extra)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _stub_bytes(staged.root) == raw, "a miss costs the old path: the body ran on the exact bytes"
    assert _counts(staged.root) == {cls: 1}
    _no_leaks(staged.root)


@pytest.mark.parametrize("printed,cls", [("409", "declined"), ("400", "http"), ("401", "http"), ("404", "http"),
                                         ("500", "http"), ("503", "http"), ("", "http"), ("4090", "http"),
                                         ("000", "http")],
                         ids=["409", "400", "401", "404", "500", "503", "no-status", "longer-than-409", "000"])
def test_only_a_409_is_a_decline_and_any_other_status_curl_fails_on_is_an_http_failure(staged, printed, cls):
    """The status is what curl itself prints (-w), so each row is a curl that exits 22 and prints this. A decline is
    told from a failure by the exact status, and a curl that exits 22 and says nothing is a failure, never a decline."""
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw, extra={"PATH": _failing_curl(staged.root, 22, printed)})
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _stub_bytes(staged.root) == raw, "either way the old path ran on the exact bytes"
    assert _counts(staged.root) == {cls: 1}
    _no_leaks(staged.root)


@pytest.mark.parametrize("rc,cls", [(7, "refused"), (28, "timeout"), (56, "curl"), (0, "body")],
                         ids=["refused", "timeout", "other-curl-failure", "exit-0-without-the-silent-pass"])
def test_the_status_is_read_only_when_curl_exits_22(staged, rc, cls):
    """A 409 printed beside any other exit status changes nothing: the exit status decides the class first."""
    raw = _raw(str(staged.root / "target.py"))
    proc, _ = _run(staged.root, raw, extra={"PATH": _failing_curl(staged.root, rc, "409")})
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _stub_bytes(staged.root) == raw
    assert _counts(staged.root) == {cls: 1}


def test_the_helper_leaves_the_callers_variables_alone(staged):
    """A launcher sources the helper into its own shell, so a name the helper uses must neither leak out of it nor
    overwrite the launcher's. The declined call is the one that runs curl and reads its status."""
    target = staged.root / "target.py"
    _plant(staged.root, target)
    script = ('code=mine crc=mine cls=mine resp=mine body=mine; source "$1/core/scripts/_hook_eval.sh"; '
              'hook_eval_try evolution-record PostToolUse; echo "$code $crc $cls $resp $body" >&2')
    proc = subprocess.run(["bash", "-c", script, "bash", str(staged.root)], input=_raw(str(target)),
                          env=_env(staged.root), cwd=str(staged.root), capture_output=True, timeout=60)
    assert proc.stderr == b"mine mine mine mine mine\n", proc.stderr
    assert _counts(staged.root) == {"declined": 1}, "control: the call went through curl and was counted"


def test_a_daemon_that_never_answers_is_counted_once_as_a_timeout_and_then_as_time_away(staged):
    raw = _raw(str(staged.root / "target.py"))
    with _hanging_server() as port:
        (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
        _run(staged.root, raw)
        assert _counts(staged.root) == {"timeout": 1}
        _run(staged.root, raw)
        _run(staged.root, raw)
    assert _counts(staged.root) == {"timeout": 1, "skip": 2}, "the calls inside the window are outage time, kept apart"
    assert _stub_bytes(staged.root) == raw


def test_a_refusal_opens_a_window_and_the_calls_inside_it_count_as_skipped_not_as_refused(staged):
    _point_at_a_dead_daemon(staged.root)
    raw = _raw(str(staged.root / "target.py"))
    for _ in range(3):
        proc, _ = _run(staged.root, raw)
        assert proc.returncode == 0 and _stub_bytes(staged.root) == raw
    assert _counts(staged.root) == {"refused": 1, "skip": 2}


@pytest.mark.parametrize("case", ["flag-off", "token-in-env", "event-outside-the-claim", "names-no-event",
                                  "no-session-id", "unresolved-identity", "not-json"])
def test_a_call_that_never_considers_the_hop_is_not_counted(staged, case):
    root = staged.root
    good = _raw(str(root / "target.py"))
    raw, extra = good, {}
    if case == "flag-off":
        extra = {"HOOKS_DAEMON_ENABLED": "0"}
    elif case == "token-in-env":
        extra = {"MIND_API_TOKEN": "not-a-real-token"}
    elif case == "event-outside-the-claim":
        raw = _as_event(good, "PreToolUse")
    elif case == "names-no-event":
        raw = good.replace(b'  "hook_event_name": "PostToolUse",\n', b"")
        assert raw != good, "the edit must have landed"
    elif case == "no-session-id":
        raw = b'{"tool_name": "Edit"}'
    elif case == "unresolved-identity":
        raw = _raw(str(root / "target.py"), sid="sid-without-a-binding")
    else:
        raw = b"not json at all\n"
    proc, _ = _run(root, raw, extra=extra)
    assert proc.returncode == 0 and _stub_bytes(root) == raw
    assert _counts(root) == {}
    # control: the same harness counts the served call that follows, so the empty count above is the hop's doing.
    (root / "stub-out.bin").unlink()
    _run(root, good)
    assert _counts(root) == {"served": 1} and not _stub_ran(root)


def test_a_count_that_cannot_be_written_is_no_count_and_no_error(staged):
    """A directory where each file would go: the write fails, and the hook still exits 0 in silence, served or not."""
    state = staged.root / "mind_api" / "state"
    target = staged.root / "target.py"
    raw = _raw(str(target))
    (state / f"hook-eval-count.{HOOK}.served").mkdir()
    served, _ = _run(staged.root, raw)
    assert (served.returncode, served.stdout, served.stderr) == (0, b"", b"")
    assert not _stub_ran(staged.root) and len(staged.spy.handlers()) == 1, "still served"
    (state / f"hook-eval-count.{HOOK}.declined").mkdir()
    _plant(staged.root, target)
    declined, _ = _run(staged.root, raw)
    assert (declined.returncode, declined.stdout, declined.stderr) == (0, b"", b"")
    assert _stub_bytes(staged.root) == raw
    assert _counts(staged.root) == {}, "nothing was counted, and nothing was created in place of the directories"


def test_concurrent_calls_lose_no_count(staged):
    raw = _raw(str(staged.root / "target.py"))
    n = 12
    procs = [subprocess.Popen(["bash", str(staged.root / "core" / "scripts" / "evolution-record.sh")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=_env(staged.root), cwd=str(staged.root)) for _ in range(n)]
    outs = [p.communicate(raw, timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0] * n and all(o == (b"", b"") for o in outs)
    assert _counts(staged.root) == {"served": n}
    assert len(staged.spy.handlers()) == n, "control: all of them reached the daemon"


def test_the_census_adds_up_the_count_files_per_hook_and_in_all(tmp_path):
    def put(name: str, n: int) -> None:
        (tmp_path / name).write_bytes(b"." * n)

    put("hook-eval-count.alpha-hook.served", 97)
    put("hook-eval-count.alpha-hook.http", 2)
    put("hook-eval-count.alpha-hook.skip", 1)
    put("hook-eval-count.beta-hook.served", 10)
    # none of these is a count: an unknown class, a name that is no hook id, a directory, an unrelated file
    put("hook-eval-count.alpha-hook.bogus", 5)
    put("hook-eval-count.Bad_Hook.served", 5)
    (tmp_path / "hook-eval-count.dir-hook.served").mkdir()
    put("daemon.port", 5)
    proc = _census("--dir", str(tmp_path), "--json")
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    zero = dict.fromkeys(CLASSES, 0)
    assert got["hooks"] == {
        "alpha-hook": {**zero, "served": 97, "http": 2, "skip": 1, "missed": 3, "total": 100, "miss_pct": 3.0},
        "beta-hook": {**zero, "served": 10, "missed": 0, "total": 10, "miss_pct": 0.0},
    }
    assert got["total"] == {**zero, "served": 107, "http": 2, "skip": 1, "missed": 3, "total": 110, "miss_pct": 2.72}
    table = _census("--dir", str(tmp_path))
    rows = {line.split()[0]: line for line in table.stdout.splitlines() if line.strip()}
    assert table.returncode == 0 and rows["alpha-hook"].split()[-3:] == ["3", "100", "3.00"]
    assert rows["TOTAL"].split()[-3:] == ["3", "110", "2.72"], table.stdout


def test_the_census_of_an_empty_directory_is_all_zero_and_a_bad_call_is_refused(tmp_path):
    empty = _census("--dir", str(tmp_path), "--json")
    got = json.loads(empty.stdout)
    assert empty.returncode == 0 and got["hooks"] == {} and got["total"]["total"] == 0 and got["total"]["miss_pct"] == 0.0
    missing = _census("--dir", str(tmp_path / "nope"))
    assert missing.returncode == 2 and "no such directory" in missing.stderr
    for bad in (["--bogus"], ["--dir"]):
        refused = _census(*bad)
        assert refused.returncode == 2 and refused.stdout == "", bad


def test_the_census_reads_what_the_launcher_wrote_and_agrees_with_the_daemon_that_counted_the_same_calls(staged):
    target = staged.root / "target.py"
    raw = _raw(str(target))
    _run(staged.root, raw)
    _run(staged.root, raw)                                    # two served
    _plant(staged.root, target)
    _run(staged.root, raw)                                    # one declined: a 409 the curl reports as rc 22
    _point_at_a_dead_daemon(staged.root)
    _run(staged.root, raw)                                    # one refused, which opens a window
    _run(staged.root, raw)                                    # one inside it
    census = _census("--dir", str(staged.root / "mind_api" / "state"), "--json")
    assert census.returncode == 0, census.stderr
    row = json.loads(census.stdout)["hooks"][HOOK]
    assert (row["served"], row["declined"], row["http"], row["refused"], row["skip"]) == (2, 1, 0, 1, 1)
    assert (row["missed"], row["total"], row["miss_pct"]) == (3, 5, 60.0)
    # rb-10455: caller and callee counting the same event, their disagreement being the diagnostic. The daemon saw the
    # calls that reached it (served, declined, non-silent), and none of the refused or skipped ones.
    assert row["served"] + row["declined"] + row["http"] + row["body"] == len(staged.spy.handlers()) == 3
    assert staged.spy.rejects() == [(409, "needs_local_body")]
    assert row["declined"] == sum(1 for r in staged.spy.rejects() if r[0] == 409), "declines are the daemon's 409s"
