"""presence-tick.sh on the daemon fast path: both halves are served ( u5 and u6).

test_hooks_eval.py pins what the daemon answers and test_hook_eval_client.py pins the helper through
evolution-record.sh. This file pins the one launcher whose command is bound to TWO events, with the same
environment for both (measured on the harness's own launches, cc-09, 2026-10-19):

  1. A PreToolUse call is served by the real handler: the launcher exits 0 and says nothing, the local body
     never runs, and the daemon makes the liveness tick the script would have made.
  2. A PostToolUse call is served by the real handler too: the same silence, the body never runs, and the
     presence record and its changelog row are in the world the daemon serves. The payload names the event
     and the helper reads it, so one launcher claims both and the envelope carries the one the payload names.
  3. Every other outcome hands the local body the EXACT bytes it was given, however it got there: a daemon
     that is down, a flag, a token, a call the daemon declines, and a hook environment that names an agent or
     a world (there the script behaves differently from the daemon's record, so there is no hop at all).
  4. The launcher's claim, its marker and the position of its block are pinned, so a change to the daemon's
     table or a careless edit of the launcher fails here and not in the fleet.

Each test runs the REAL presence-tick.sh and _hook_eval.sh copied into the project root the in-thread daemon
serves, with a stub in place of presence-tick.py that records the bytes it was handed. The environment is the
one the harness gave a presence-tick launch when it was measured: STORAGE_BACKEND=own-cloud, CLAUDECODE=1,
CLAUDE_PROJECT_DIR set, and none of MIND_*, MIND_API_*, RT_*, HOOK*, WORLD_PATH; TMPDIR is pointed into the project root
so a leaked response file is visible (guard-1742). A spy on the daemon records what reached it, so every
"nothing happened" assertion is paired with the control that shows the same harness seeing a call arrive (guard-2903).
"""
from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from mind_api.src.endpoints import hooks_eval as he

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="drives a .sh through bash with a Windows path (guard-1040)")

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

SID = "sid-presence-tick-hop-0001"
PRE = ("presence-tick", "PreToolUse")
POST = ("presence-tick", "PostToolUse")

STUB = r'''import os, sys
data = sys.stdin.buffer.read()
with open(os.environ["STUB_OUT"], "wb") as fh:
    fh.write(data)
'''


class _Spy:
    """Everything that reaches the endpoint, in order: ("handler", agent, sid, tool) for a handler call
    and ("reject", status, code) for every refusal, 404 and 409 included."""

    def __init__(self, monkeypatch):
        self.events: list = []
        original_reject = he._reject

        def wrap(original):
            def handler(ctx, env):
                self.events.append(("handler", env["agent"], env["sid"], env["payload"].get("tool_name")))
                return original(ctx, env)
            return handler

        def reject(status, code, detail, fields=()):
            self.events.append(("reject", status, code))
            return original_reject(status, code, detail, fields)

        for pair in (PRE, POST):
            monkeypatch.setitem(he.HOOKS, pair, wrap(he.HOOKS[pair]))
        monkeypatch.setattr(he, "_reject", reject)

    def rejects(self) -> list:
        return [e[1:] for e in self.events if e[0] == "reject"]

    def handlers(self) -> list:
        return [e[1:] for e in self.events if e[0] == "handler"]


@pytest.fixture
def staged(running_daemon, monkeypatch):
    root, port = running_daemon
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in ("presence-tick.sh", "_hook_eval.sh"):
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    (scripts / "_paths.sh").write_text(
        'PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"\nCORE_ROOT="$PROJECT_ROOT/core"\n',
        encoding="utf-8")
    (scripts / "_platform.sh").write_text("", encoding="utf-8")
    (scripts / "presence-tick.py").write_text(STUB, encoding="utf-8")
    state = root / "mind_api" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
    (root / "tmp").mkdir(exist_ok=True)
    binding = root / "agents" / "alpha" / "sessions" / SID
    binding.mkdir(parents=True, exist_ok=True)
    (binding / "binding.yaml").write_text("agent: alpha\n", encoding="utf-8")
    he._goal_ids.clear()
    return types.SimpleNamespace(root=root, port=port, spy=_Spy(monkeypatch))


def _payload(event: str | None, tool: str = "Read", sid: str = SID, tool_input: dict | None = None) -> bytes:
    """A hook payload in the key order the harness writes it: the event is named before the tool input."""
    body: dict = {"session_id": sid, "transcript_path": "/x/t.jsonl", "cwd": "/x"}
    if event is not None:
        body["hook_event_name"] = event
    body["tool_name"] = tool
    body["tool_input"] = tool_input if tool_input is not None else {"file_path": "/x/a.py"}
    if event == "PostToolUse":
        body["tool_response"] = {"ok": True}
    return json.dumps(body).encode("utf-8")


def _env(root: Path, extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "RT_", "HOOK", "MIND_API_", "CLAUDE"))
           and k not in ("TMPDIR", "STORAGE_BACKEND", "WORLD_PATH")}
    env.update(STUB_OUT=str(root / "stub-out.bin"), TMPDIR=str(root / "tmp"), STORAGE_BACKEND="own-cloud",
               CLAUDECODE="1", CLAUDE_PROJECT_DIR=str(root))
    env.update(extra or {})
    return env


def _run(root: Path, stdin: bytes, extra: dict | None = None):
    return subprocess.run(["bash", str(root / "core" / "scripts" / "presence-tick.sh")], input=stdin,
                          env=_env(root, extra), cwd=str(root), capture_output=True, timeout=60)


def _stub_ran(root: Path) -> bool:
    return (root / "stub-out.bin").exists()


def _stub_bytes(root: Path) -> bytes:
    return (root / "stub-out.bin").read_bytes()


def _counting_curl(root: Path) -> dict:
    """PATH with a curl in front that appends one line to curl.log per launch, then runs the real one."""
    bindir = root / "fakebin"
    bindir.mkdir(exist_ok=True)
    wrapper = bindir / "curl"
    wrapper.write_text(f'#!/bin/bash\necho x >> "{root / "curl.log"}"\nexec "{shutil.which("curl")}" "$@"\n',
                       encoding="utf-8")
    wrapper.chmod(0o755)
    return {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}


def _curl_launches(root: Path) -> int:
    log = root / "curl.log"
    return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


def _no_leaks(root: Path) -> None:
    assert not list((root / "tmp").glob("hook-eval.*")), "a response file was left behind"


# --- the PreToolUse half is served ----------------------------------------------------------------------

@pytest.mark.parametrize("tool", ["Read", "Edit", "Bash"])
def test_a_pretooluse_call_is_served_by_the_daemon_and_never_reaches_the_local_body(staged, tool):
    proc = _run(staged.root, _payload("PreToolUse", tool))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert not _stub_ran(staged.root), "the daemon answered, so the interpreter must not have been launched"
    assert staged.spy.handlers() == [("alpha", SID, tool)]
    assert staged.spy.rejects() == []
    _no_leaks(staged.root)


def _stage_worker(root: Path) -> None:
    sess = root / "agents" / "alpha" / "session"
    sess.mkdir(parents=True, exist_ok=True)
    (sess / f"body-heartbeat-{SID}.json").write_text(json.dumps({"sid": SID}), encoding="utf-8")
    (sess / "running-session-id").write_text("some-other-session-id", encoding="utf-8")


def _capture_ticks(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(importlib.import_module("_shared_tick"), "spawn_detached",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setenv("MIND_DIARY_SHARED_TICK_TEST", "1")   # the sanctioned opt-in: nothing reaches a real tick
    return calls


def test_a_due_tick_is_made_by_the_daemon_with_the_arguments_the_script_would_pass(staged, monkeypatch):
    """The envelope the launcher builds is enough for the real handler to find the carrier: the agent comes
    from the session binding, the sid from the payload, and the tick is the worker's own, once."""
    _stage_worker(staged.root)
    calls = _capture_ticks(monkeypatch)
    proc = _run(staged.root, _payload("PreToolUse", "Read"))
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert not _stub_ran(staged.root)
    assert [(a[1], a[2], k["body_only"], k["via"], str(k["log_path"]), str(k["cwd"])) for a, k in calls] == [
        ("alpha", SID, True, "pre-tool", str(staged.root / "core" / "logs" / "heartbeat-hook-alpha.log"),
         str(staged.root))]


def test_a_bash_call_ticks_nothing_because_the_bash_hook_owns_that_tick(staged, monkeypatch):
    _stage_worker(staged.root)
    calls = _capture_ticks(monkeypatch)
    proc = _run(staged.root, _payload("PreToolUse", "Bash"))
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert staged.spy.handlers() == [("alpha", SID, "Bash")], "served, so the control is a handler call"
    assert calls == []


# --- the PostToolUse half is served too -----------------------------------------------------------------

def _presence_rows(root: Path) -> list:
    path = root / "world" / "presence" / "alpha.jsonl"
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()] if path.exists() else []


@pytest.mark.parametrize("tool", ["Read", "Edit", "Bash"])
def test_a_posttooluse_call_is_served_and_recorded_and_never_reaches_the_local_body(staged, tool):
    proc = _run(staged.root, _payload("PostToolUse", tool), _counting_curl(staged.root))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert not _stub_ran(staged.root), "the daemon answered, so the interpreter must not have been launched"
    assert _curl_launches(staged.root) == 1
    assert staged.spy.handlers() == [("alpha", SID, tool)] and staged.spy.rejects() == []
    rows = _presence_rows(staged.root)
    assert [(r["agent"], r["tool"], r["session_id"], r["seq"], r["phase"]) for r in rows] == [
        ("alpha", tool, SID, 1, "")]
    changelog = (staged.root / "world" / "changelog.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(ln)["file"] for ln in changelog] == ["presence/alpha.jsonl"]
    _no_leaks(staged.root)


def test_the_two_events_of_one_command_are_each_served_and_only_the_post_records(staged):
    """The control for this file: the same harness sees a Pre call and then a Post call arrive."""
    assert _run(staged.root, _payload("PreToolUse", "Read")).returncode == 0
    assert _presence_rows(staged.root) == [], "a PreToolUse call ticks and records nothing"
    assert _run(staged.root, _payload("PostToolUse", "Read")).returncode == 0
    assert len(_presence_rows(staged.root)) == 1
    assert staged.spy.handlers() == [("alpha", SID, "Read")] * 2 and not _stub_ran(staged.root)


@pytest.mark.parametrize("event", [None, "UserPromptSubmit", "pretooluse"],
                         ids=["names-none", "other-event", "wrong-case"])
def test_a_payload_that_names_an_event_the_launcher_does_not_claim_or_none_is_the_local_bodys(staged, event):
    raw = _payload(event, "Read")
    proc = _run(staged.root, raw, _counting_curl(staged.root))
    assert proc.returncode == 0
    assert _stub_bytes(staged.root) == raw
    assert (_curl_launches(staged.root), staged.spy.events) == (0, [])


_PLANTED = [("PostToolUse", "PreToolUse"), ("PreToolUse", "PostToolUse")]


@pytest.mark.parametrize("real,planted", _PLANTED, ids=["post-then-planted-pre", "pre-then-planted-post"])
def test_an_event_name_planted_inside_the_tool_input_after_the_real_one_cannot_flip_the_decision(staged, real, planted):
    """The key order the harness writes: the real name comes first, so a planted key later is never read.
    The call is served as the event the payload really names, and only a real PostToolUse records."""
    raw = _payload(real, "Read", tool_input={"hook_event_name": planted})
    proc = _run(staged.root, raw)
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert not _stub_ran(staged.root)
    assert staged.spy.handlers() == [("alpha", SID, "Read")] and staged.spy.rejects() == []
    assert len(_presence_rows(staged.root)) == (1 if real == "PostToolUse" else 0)


@pytest.mark.parametrize("real,planted", _PLANTED, ids=["real-post", "real-pre"])
def test_a_planted_key_that_comes_first_is_still_caught_by_the_daemon_and_the_body_runs(staged, real, planted):
    """If the harness ever wrote the tool input before the event name, the helper would believe the planted
    key. The daemon reads the real top-level one, rejects the conflict, and the local body runs on every byte."""
    raw = ('{"session_id": "%s", "tool_input": {"hook_event_name": "%s"}, '
           '"hook_event_name": "%s", "tool_name": "Read", "tool_response": {}}' % (SID, planted, real)).encode("utf-8")
    proc = _run(staged.root, raw)
    assert (proc.returncode, _stub_bytes(staged.root)) == (0, raw)
    assert staged.spy.rejects() == [(400, "envelope_conflict")]
    assert staged.spy.handlers() == []
    assert _presence_rows(staged.root) == []


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse"])
@pytest.mark.parametrize("case", ["daemon-down", "flag-off", "token-configured"])
def test_every_other_outcome_leaves_the_call_to_the_local_body_on_the_exact_bytes(staged, case, event):
    extra: dict = {}
    if case == "daemon-down":
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
        s.close()
        (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{dead}\n", encoding="utf-8")
    elif case == "flag-off":
        extra = {"HOOKS_DAEMON_ENABLED": "0"}
    else:
        extra = {"MIND_API_TOKEN": "t"}
    raw = _payload(event, "Read")
    proc = _run(staged.root, raw, extra)
    assert proc.returncode == 0
    assert _stub_bytes(staged.root) == raw
    assert staged.spy.events == []
    assert _presence_rows(staged.root) == [], "the daemon was not reached, so it recorded nothing"
    _no_leaks(staged.root)


def test_a_post_call_the_daemon_declines_is_the_local_bodys_on_the_exact_bytes(staged):
    """A tool name the record cannot hold (a lone surrogate) is declined with 409 before anything is written."""
    raw = ('{"session_id": "%s", "hook_event_name": "PostToolUse", "tool_name": "Re\\ud800ad", '
           '"tool_input": {}, "tool_response": {}}' % SID).encode("utf-8")
    proc = _run(staged.root, raw)
    assert proc.returncode == 0
    assert _stub_bytes(staged.root) == raw
    assert len(staged.spy.handlers()) == 1, "control: the call reached the handler, which is what declined it"
    assert staged.spy.rejects() == [(409, "needs_local_body")]
    assert _presence_rows(staged.root) == []
    _no_leaks(staged.root)


@pytest.mark.parametrize("name", ["MIND_AGENT", "MIND_AGENT_DIR", "MIND_WORLD", "WORLD_PATH"])
@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse"])
def test_a_hook_environment_that_names_an_agent_or_a_world_gets_no_hop_and_the_local_body_runs(staged, name, event):
    """With one of these set the script reads a phase from that agent's diary or writes to another world, so
    the daemon's record would not be the script's. The control is the same call without it, which hops."""
    raw = _payload(event, "Read")
    curl = _counting_curl(staged.root)
    control = _run(staged.root, raw, curl)
    assert (control.returncode, control.stdout) == (0, b"")
    assert not _stub_ran(staged.root) and _curl_launches(staged.root) == 1, "control: without it the call hops"
    staged.spy.events.clear()
    proc = _run(staged.root, raw, {**curl, name: "x"})
    assert proc.returncode == 0
    assert _stub_bytes(staged.root) == raw
    assert (_curl_launches(staged.root), staged.spy.events) == (1, []), "no further launch, nothing at the daemon"


# --- what the launcher says about itself ----------------------------------------------------------------

LAUNCHER = CORE_SCRIPTS / "presence-tick.sh"


def test_the_marker_still_names_the_file_to_the_bucket_classifier_and_says_what_changed():
    marker = LAUNCHER.read_text(encoding="utf-8").splitlines()[1]
    assert "IRREDUCIBLY LOCAL" in marker, "daemon-migration-classify.py keys on this substring"
    # no goal id among the needles: the plant strips goal ids from comments, so the shipped marker does not carry one
    for needle in ("_hook_eval.sh", "c142", "never spawns the daemon"):
        assert needle in marker, f"the marker must say the exception is bounded: {needle!r}"


def test_the_block_is_guarded_by_the_flag_and_the_environment_and_runs_before_anything_slow():
    text = LAUNCHER.read_text(encoding="utf-8")
    at = text.index("hook_eval_try presence-tick PreToolUse PostToolUse")
    guard = [ln for ln in text[:at].splitlines() if ln.startswith("if ")][-1]
    for needle in ("HOOKS_DAEMON_ENABLED", "MIND_AGENT", "MIND_AGENT_DIR", "MIND_WORLD", "WORLD_PATH"):
        assert needle in guard, f"the condition on the hop must test {needle}: {guard!r}"
    assert at < text.index("_paths.sh"), "sourcing _paths.sh is the cost the hop avoids"
    assert at < text.index("exec env STORAGE_BACKEND=local"), "the body must come after the hop"
    assert text.count("hook_eval_try") == 1


def test_the_events_the_launcher_claims_are_exactly_the_ones_the_daemon_serves_for_it():
    """One source of truth for what is served: the daemon's table. A pair dropped from it fails here, and so
    does a served pair the launcher does not claim (it would never be used)."""
    claim = re.search(r"hook_eval_try (\S+)((?: [A-Za-z]+)+)", LAUNCHER.read_text(encoding="utf-8"))
    assert claim
    hook_id, events = claim.group(1), claim.group(2).split()
    assert events and len(set(events)) == len(events)
    assert set(events) == {event for (hook, event) in he.HOOKS if hook == hook_id}
