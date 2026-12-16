"""POST /v1/hooks/eval — the envelope contract and the presence-tick PreToolUse port ().

The endpoint lets an advisory hook's local wrapper replace "launch an interpreter,
import the framework, run the script" with one warm round trip, and fall through to
the original script body on ANY non-200. The two ways that can go wrong silently are
what these tests pin:

  1. The daemon answers 200 for a call it should not have served, or serves it with
     a guessed identity. The wrapper then believes the hook ran. Hence: every envelope
     field is required and rejected when missing or malformed (guard-2617), the
     X-Mind-Agent header must name the envelope's agent, and every (hook, event) the
     daemon does not serve is a 404 the wrapper falls through on.
  2. The daemon serves the call but does something other than the script does. Hence
     the byte-compat table: the SAME scenario is driven through presence-tick.py's own
     main() and through the endpoint, over one staged root, and the tick that reaches
     _shared_tick.spawn_detached must be identical in both (guard-2323, guard-742).

Every "nothing happened" assertion is paired with a control that proves the same harness
DOES observe the thing when it should (guard-2903): a rejection test ends with the valid
envelope being served and ticking, and each scenario's expected tick count comes from the
script's own run, so two empty lists cannot match by accident.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from mind_api.src.endpoints import hooks_eval as he  # noqa: E402

AGENT = "alpha"
WORKER = "sid-hooks-eval-worker-0001"
REDUCER = "sid-hooks-eval-reducer-0002"

# The silent pass is what a bash wrapper recognises with a substring match and no JSON
# parser, so its bytes are part of the contract.
SILENT_PASS = ('{"ok": true, "hook_id": "presence-tick", "event": "PreToolUse", '
               '"decision": "pass", "exit_code": 0, "stdout": "", "stderr": ""}')


def _envelope(tool: str = "Read", **over) -> dict:
    env = {
        "v": 1, "agent": AGENT, "sid": WORKER, "cwd": "/work/repo",
        "event": "PreToolUse", "hook_id": "presence-tick",
        "payload": {"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": WORKER},
    }
    env.update(over)
    return env


def _post(port: int, env=None, *, agent="alpha", raw: bytes | None = None):
    body = raw if raw is not None else json.dumps(env).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/hooks/eval", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent is not None:
        req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _tick():
    """The _shared_tick module the handler imports NOW (other tests reload modules)."""
    return importlib.import_module("_shared_tick")


def _capture(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(_tick(), "spawn_detached", lambda *a, **k: calls.append((a, k)))
    # The sanctioned opt-in: the spawn is captured, nothing reaches a real tick.
    monkeypatch.setenv("MIND_DIARY_SHARED_TICK_TEST", "1")
    return calls


def _norm(calls: list) -> list:
    return [(str(a[0]), a[1], a[2], k["body_only"], str(k["log_path"]), str(k["cwd"]), k["via"])
            for a, k in calls]


def _stage(root: Path, *, carrier: bool = True, running: str = REDUCER) -> None:
    """WORKER bound to AGENT under a project root the in-thread daemon also serves."""
    adir = root / "agents" / AGENT
    sess = adir / "session"
    (adir / "sessions" / WORKER).mkdir(parents=True, exist_ok=True)
    (adir / "sessions" / WORKER / "binding.yaml").write_text(f"agent: {AGENT}\n", encoding="utf-8")
    if carrier:
        (sess / f"body-heartbeat-{WORKER}.json").write_text(json.dumps({"sid": WORKER}),
                                                           encoding="utf-8")
    (sess / "running-session-id").write_text(running, encoding="utf-8")


def _stamp(root: Path) -> Path:
    return root / "core" / "logs" / "heartbeat-hook" / WORKER


def _backdate(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


# --- envelope contract -------------------------------------------------------------

def test_the_route_is_registered_for_post_only():
    from mind_api.src.endpoints import load_all
    routes = load_all()
    assert ("POST", "/v1/hooks/eval") in routes
    assert ("GET", "/v1/hooks/eval") not in routes


def test_the_silent_pass_is_pinned_byte_for_byte(running_daemon, monkeypatch):
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    status, body = _post(port, _envelope())
    assert (status, body.decode("utf-8")) == (200, SILENT_PASS)
    assert '"exit_code": 0, "stdout": "", "stderr": ""' in SILENT_PASS
    assert len(calls) == 1, "control: the served call must have made the liveness tick"


@pytest.mark.parametrize("missing", ["v", "agent", "sid", "cwd", "event", "hook_id", "payload"])
def test_a_missing_envelope_field_is_rejected_never_inferred(running_daemon, monkeypatch, missing):
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    env = _envelope()
    del env[missing]
    status, body = _post(port, env)
    doc = json.loads(body)
    assert status == 400 and doc["error"] == "malformed_envelope", doc
    assert missing in doc["fields"], doc
    assert calls == [], "a rejected envelope must have no side effect"
    status, _ = _post(port, _envelope())
    assert status == 200 and len(calls) == 1, "control: the complete envelope is served and ticks"


@pytest.mark.parametrize("field,value", [
    ("v", 2), ("v", "1"),
    ("agent", ""), ("agent", "Alpha"), ("agent", "../alpha"), ("agent", 7),
    ("sid", ""), ("sid", "a/b"), ("sid", "a b"), ("sid", "a..b"), ("sid", "a\nb"), ("sid", 3),
    ("cwd", ""), ("cwd", "relative/path"),
    ("event", ""), ("hook_id", "  "),
    ("payload", []), ("payload", "text"), ("payload", None),
])
def test_a_malformed_envelope_field_is_rejected(running_daemon, monkeypatch, field, value):
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    status, body = _post(port, _envelope(**{field: value}))
    doc = json.loads(body)
    assert status == 400 and doc["error"] == "malformed_envelope", doc
    assert field in doc["fields"], doc
    assert calls == []


def test_the_agent_header_must_name_the_envelope_agent(running_daemon, monkeypatch):
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    for header in (None, "bravo", ""):
        status, body = _post(port, _envelope(), agent=header)
        assert status == 400, (header, body)
        assert json.loads(body)["error"] == "agent_header_mismatch"
    assert calls == [], "a header that disagrees must never fall back to another agent's paths"
    status, _ = _post(port, _envelope(), agent="alpha")
    assert status == 200 and len(calls) == 1, "control: the matching header is served"


@pytest.mark.parametrize("over,field", [
    ({"payload": {"hook_event_name": "PreToolUse", "tool_name": "Read", "session_id": "other-sid"}},
     "payload.session_id"),
    ({"payload": {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": WORKER}},
     "payload.hook_event_name"),
])
def test_a_payload_that_disagrees_with_the_envelope_is_rejected(running_daemon, monkeypatch,
                                                                over, field):
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    status, body = _post(port, _envelope(**over))
    doc = json.loads(body)
    assert status == 400 and doc["error"] == "envelope_conflict", doc
    assert doc["fields"] == [field]
    assert calls == []
    # control: a payload that names neither key is not a conflict and is served.
    status, _ = _post(port, _envelope(payload={"tool_name": "Read"}))
    assert status == 200 and len(calls) == 1


@pytest.mark.parametrize("hook_id,event", [
    ("presence-tick", "Stop"),
    ("evolution-record", "PreToolUse"),
    ("no-such-hook", "PreToolUse"),
])
def test_a_pair_the_daemon_does_not_serve_is_a_404_the_caller_falls_through_on(
        running_daemon, monkeypatch, hook_id, event):
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    env = _envelope(hook_id=hook_id, event=event,
                    payload={"hook_event_name": event, "tool_name": "Read", "session_id": WORKER})
    status, body = _post(port, env)
    doc = json.loads(body)
    assert status == 404 and doc["error"] == "hook_not_served", doc
    assert calls == []
    status, _ = _post(port, _envelope())
    assert status == 200 and len(calls) == 1, "control: the served pair still ticks"


def test_a_body_that_is_not_an_envelope_is_rejected(running_daemon):
    _, port = running_daemon
    for raw in (b"not json", b"[1, 2]", b'"text"', b"\xff\xfe\x00"):
        status, body = _post(port, raw=raw)
        assert status == 400, (raw, status, body)
        assert json.loads(body)["error"] == "malformed_envelope"


def test_an_oversize_body_is_refused_before_it_is_parsed(running_daemon):
    _, port = running_daemon
    raw = b'{"pad": "' + b"x" * he.MAX_ENVELOPE_BYTES + b'"}'
    status, body = _post(port, raw=raw)
    assert status == 413 and json.loads(body)["error"] == "envelope_too_large"


def test_a_daemon_that_cannot_resolve_the_agent_answers_5xx_not_a_silent_pass(running_daemon,
                                                                              monkeypatch):
    """The caller runs the script on a 5xx, which is the parity-correct answer when the
    daemon cannot do the work. A swallowed error would be a 200 the caller trusts."""
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    env = _envelope(agent="nosuchagent")
    status, body = _post(port, env, agent="nosuchagent")
    assert status >= 500, (status, body)
    assert calls == []
    status, _ = _post(port, _envelope())
    assert status == 200 and len(calls) == 1, "control: a resolvable agent is served"


@pytest.mark.parametrize("result,decision", [
    ((0, "advisory line\n", ""), "pass"),
    ((1, "", "non-blocking problem\n"), "pass"),
    ((2, "", "blocked: café — reason\n"), "deny"),
])
def test_a_hook_result_is_relayed_verbatim_and_a_block_is_a_deny(running_daemon, monkeypatch,
                                                                 result, decision):
    """No served hook prints or blocks yet, but the framing is the wire contract every
    later hook is written against: stdout, stderr and the exit code come back exactly as
    the script would have produced them (exit 2 is the harness's block signal)."""
    root, port = running_daemon
    _stage(root)
    monkeypatch.setitem(he.HOOKS, ("stub-hook", "PreToolUse"), lambda ctx, env: result)
    env = _envelope(hook_id="stub-hook")
    status, body = _post(port, env)
    doc = json.loads(body)
    assert status == 200, doc
    assert (doc["exit_code"], doc["stdout"], doc["stderr"]) == result
    assert doc["decision"] == decision
    assert (doc["hook_id"], doc["event"]) == ("stub-hook", "PreToolUse")


# --- fast lane (plan A1) -----------------------------------------------------------

def test_the_endpoint_does_not_wait_on_the_goal_store_lock(running_daemon, monkeypatch):
    """echo-654 held the goal-store lock for 102.5 s; a hook that queued behind it would
    have stalled every tool call. Hold the same lock the aspirations writers take."""
    from mind_api.src import file_locks
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root)
    store = root / "world" / "aspirations.jsonl"
    held, release = threading.Event(), threading.Event()

    def hold():
        with file_locks.locked(store, timeout=5):
            held.set()
            release.wait(15)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(5), "the holder never took the lock"
    try:
        assert store.with_suffix(".lock").exists(), "control: the goal-store lock is really held"
        t0 = time.monotonic()
        status, body = _post(port, _envelope())
        elapsed = time.monotonic() - t0
        assert (status, body.decode("utf-8")) == (200, SILENT_PASS)
        assert elapsed < 2.0, f"hooks/eval waited {elapsed:.2f}s behind the goal-store lock"
        assert len(calls) == 1
    finally:
        release.set()
        holder.join(10)
    assert not store.with_suffix(".lock").exists(), "the holder must have released the lock"


# --- byte-compat with presence-tick.py (guard-2323, guard-742) ----------------------

def _load_script():
    spec = importlib.util.spec_from_file_location("presence_tick_he", CORE_SCRIPTS / "presence-tick.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _point_paths_at(monkeypatch, root: Path) -> None:
    """Aim the SCRIPT at the staged root. The daemon already serves it through ctx.paths."""
    paths = importlib.import_module("_paths")
    monkeypatch.setattr(paths, "PROJECT_ROOT", root)
    monkeypatch.setattr(paths, "WORLD_DIR", root / "world")
    monkeypatch.setattr(paths, "AGENT_DIR", root / "agents" / AGENT)
    # The agent must come from the staged binding, never from the env fallback.
    monkeypatch.delenv("MIND_AGENT", raising=False)


# (id, stage kwargs, [(tool, backdate the shared stamp first)])
SCENARIOS = [
    ("a-read-ticks-once", {}, [("Read", False)]),
    ("one-window-covers-a-no-bash-stretch", {}, [("Read", False), ("Edit", False), ("Grep", False)]),
    ("the-interval-passing-ticks-again", {}, [("Read", False), ("Read", True)]),
    ("a-bash-start-is-left-to-the-bash-hook", {}, [("Bash", False)]),
    ("no-tool-name-does-nothing", {}, [("", False)]),
    ("a-session-without-a-carrier-never-ticks", {"carrier": False}, [("Read", False)]),
    ("the-reducer-is-left-to-its-own-cadences", {"running": WORKER}, [("Read", False)]),
]
EXPECTED_TICKS = {
    "a-read-ticks-once": 1,
    "one-window-covers-a-no-bash-stretch": 1,
    "the-interval-passing-ticks-again": 2,
    "a-bash-start-is-left-to-the-bash-hook": 0,
    "no-tool-name-does-nothing": 0,
    "a-session-without-a-carrier-never-ticks": 0,
    "the-reducer-is-left-to-its-own-cadences": 0,
}


@pytest.mark.parametrize("name,stage_kw,steps", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_the_daemon_ticks_exactly_as_presence_tick_does_on_pre_tool_use(
        running_daemon, monkeypatch, name, stage_kw, steps):
    root, port = running_daemon
    calls = _capture(monkeypatch)
    _stage(root, **stage_kw)
    script = _load_script()
    _point_paths_at(monkeypatch, root)

    def run_script(tool: str) -> int:
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": WORKER}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        return script.main()

    def run_daemon(tool: str) -> int:
        status, body = _post(port, _envelope(tool))
        assert status == 200, (status, body)
        return json.loads(body)["exit_code"]

    def drive(send) -> list:
        del calls[:]
        shutil.rmtree(root / "core" / "logs" / "heartbeat-hook", ignore_errors=True)
        for tool, backdate in steps:
            if backdate:
                _backdate(_stamp(root), _tick().SHARED_HEARTBEAT_INTERVAL_S + 5)
            assert send(tool) == 0
        return _norm(calls)

    via_script = drive(run_script)
    via_daemon = drive(run_daemon)
    assert len(via_script) == EXPECTED_TICKS[name], (
        f"the script's own run did not tick {EXPECTED_TICKS[name]} time(s): {via_script!r}")
    assert via_daemon == via_script, (
        f"daemon and script disagree on {name}:\n script: {via_script!r}\n daemon: {via_daemon!r}")
    if via_script:
        assert all(c[-1] == "pre-tool" and c[3] is True for c in via_script)


# --- evolution-record on PostToolUse: only the provable no-op is served ( u3) --
#
# evolution-record.py finalizes the sidecar evolution-prepare.py wrote before the edit.
# Everything up to the sidecar test is a silent no-op, and that is all the daemon serves;
# a call with a sidecar is declined (409) and the wrapper runs the script. The table below
# drives each scenario through the endpoint FIRST (it mutates nothing) and then through the
# real script as a child process in the harness's PostToolUse environment: no MIND_*
# variables, the agent found from a session binding (guard-1742). "Nothing happened" is
# only believed because the control scenarios show the same harness seeing the script
# consume a sidecar (guard-2903).

EVO_SCRIPT = CORE_SCRIPTS / "evolution-record.py"
EVO_SILENT = ('{"ok": true, "hook_id": "evolution-record", "event": "PostToolUse", '
              '"decision": "pass", "exit_code": 0, "stdout": "", "stderr": ""}')


def _evo_payload(tool, file_path=None, **extra) -> dict:
    tool_input = {} if file_path is None else {"file_path": file_path}
    payload = {"hook_event_name": "PostToolUse", "tool_name": tool, "session_id": WORKER,
               "tool_input": tool_input}
    payload.update(extra)
    return payload


def _evo_envelope(payload: dict, **over) -> dict:
    env = {"v": 1, "agent": AGENT, "sid": WORKER, "cwd": "/work/repo", "event": "PostToolUse",
           "hook_id": "evolution-record", "payload": payload}
    env.update(over)
    return env


def _evo_key(keyed_on: str) -> str:
    # Re-derived here on purpose rather than imported from the daemon module: a planted
    # sidecar is only found by the script if this is the script's own rule, which the
    # control scenarios (those where the script consumes it) prove.
    return hashlib.sha256(keyed_on.encode("utf-8")).hexdigest()[:6]


def _plant(root: Path, keyed_on: str, *, agent: str = AGENT, content: str | None = None) -> Path:
    sess = root / "agents" / agent / "session"
    sess.mkdir(parents=True, exist_ok=True)
    path = sess / f"pending-evolution-{_evo_key(keyed_on)}.json"
    path.write_text(content if content is not None else json.dumps({"file_kind": "no-such-kind"}),
                    encoding="utf-8")
    return path


def _run_evolution_script(root: Path, payload: dict, cwd: Path):
    """The script as the harness runs a PostToolUse hook: a child with the payload on stdin and
    none of the MIND_* variables bash-agent-inject adds only to Bash calls."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.update(PROJECT_ROOT=str(root), STORAGE_BACKEND="local", PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, str(EVO_SCRIPT)], input=json.dumps(payload).encode("utf-8"),
                          env=env, cwd=str(cwd), capture_output=True, timeout=120)


def _verdict(status: int) -> str:
    return {200: "pass", 409: "decline"}.get(status, f"unexpected-{status}")


def _declined_form(path) -> bool:
    """A drive-letter or UNC path, which is what a native-Windows tmp path looks like. hooks_eval declines it by design
    (409 needs_local_body, the script takes the call) in _evolution_record_post_tool, _context_reads_args and
    _tree_sync_check_post_tool, so a test that needs the daemon to SERVE a call on it has nothing to observe there.
    False for every path a POSIX box makes."""
    p = str(path)
    return he._is_absolute_path(p) and not p.startswith("/")


def _target(work: Path) -> Path:
    path = work / "target.py"
    path.write_text("def f():\n    return 1\n", encoding="utf-8")
    return path


# Each builder returns (payload, planted sidecars, expected daemon verdict, the planted sidecar the
# script is expected to consume or None).
def _sc_edit_without_a_sidecar(root, work):
    return _evo_payload("Edit", str(_target(work))), [], "pass", None


def _sc_edit_with_a_sidecar(root, work):
    t = _target(work)
    s = _plant(root, str(t.resolve()))
    return _evo_payload("Edit", str(t)), [s], "decline", s


def _sc_write_with_a_sidecar(root, work):
    t = _target(work)
    s = _plant(root, str(t.resolve()))
    return _evo_payload("Write", str(t)), [s], "decline", s


def _sc_multiedit_with_a_sidecar(root, work):
    t = _target(work)
    s = _plant(root, str(t.resolve()))
    return _evo_payload("MultiEdit", str(t)), [s], "decline", s


def _sc_a_corrupt_sidecar_is_still_the_scripts_to_clear(root, work):
    t = _target(work)
    s = _plant(root, str(t.resolve()), content="{not json")
    return _evo_payload("Edit", str(t)), [s], "decline", s


def _sc_a_read_never_touches_the_sidecar(root, work):
    t = _target(work)
    s = _plant(root, str(t.resolve()))
    return _evo_payload("Read", str(t)), [s], "pass", None


def _sc_a_relative_path_is_out_of_scope(root, work):
    s = _plant(root, "rel/target.py")
    return _evo_payload("Edit", "rel/target.py"), [s], "pass", None


def _sc_no_file_path_is_out_of_scope(root, work):
    s = _plant(root, str(_target(work).resolve()))
    return _evo_payload("Edit"), [s], "pass", None


def _sc_another_paths_sidecar_is_left_alone(root, work):
    t = _target(work)
    s = _plant(root, str((work / "other.py").resolve()))
    return _evo_payload("Edit", str(t)), [s], "pass", None


def _sc_another_agents_sidecar_is_left_alone(root, work):
    t = _target(work)
    s = _plant(root, str(t.resolve()), agent="bravo")
    return _evo_payload("Edit", str(t)), [s], "pass", None


def _sc_a_symlink_is_keyed_on_its_target(root, work):
    t = _target(work)
    link = work / "link.py"
    try:
        link.symlink_to(t)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable here")
    s = _plant(root, str(t.resolve()))
    return _evo_payload("Edit", str(link)), [s], "decline", s


def _sc_a_sidecar_keyed_on_the_link_is_never_found(root, work):
    t = _target(work)
    link = work / "link.py"
    try:
        link.symlink_to(t)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable here")
    s = _plant(root, str(link))
    return _evo_payload("Edit", str(link)), [s], "pass", None


def _sc_dotdot_is_collapsed_before_keying(root, work):
    t = _target(work)
    (work / "sub").mkdir()
    s = _plant(root, str(t.resolve()))
    return _evo_payload("Edit", f"{work}/sub/../target.py"), [s], "decline", s


def _sc_a_drive_letter_path_resolves_against_the_cwd_so_it_is_declined(root, work):
    return _evo_payload("Edit", "C:/work/x.py"), [], "decline", None


def _sc_an_unresolvable_path_is_declined_to_the_script(root, work):
    return _evo_payload("Edit", "/tmp/\x00bad"), [], "decline", None


EVO_SCENARIOS = [
    # controls: the script really does consume a sidecar when it is there
    _sc_edit_with_a_sidecar, _sc_write_with_a_sidecar, _sc_multiedit_with_a_sidecar,
    _sc_a_corrupt_sidecar_is_still_the_scripts_to_clear,
    # the provable no-ops
    _sc_edit_without_a_sidecar, _sc_a_read_never_touches_the_sidecar,
    _sc_a_relative_path_is_out_of_scope, _sc_no_file_path_is_out_of_scope,
    _sc_another_paths_sidecar_is_left_alone, _sc_another_agents_sidecar_is_left_alone,
    # path resolution is the script's, not a guess
    _sc_a_symlink_is_keyed_on_its_target, _sc_a_sidecar_keyed_on_the_link_is_never_found,
    _sc_dotdot_is_collapsed_before_keying,
    # what the daemon cannot decide it hands back
    _sc_a_drive_letter_path_resolves_against_the_cwd_so_it_is_declined,
    _sc_an_unresolvable_path_is_declined_to_the_script,
]


@pytest.mark.parametrize("build", EVO_SCENARIOS, ids=[b.__name__[4:] for b in EVO_SCENARIOS])
def test_the_daemon_serves_evolution_record_only_where_the_script_would_do_nothing(
        running_daemon, tmp_path, build):
    root, port = running_daemon
    _stage(root)
    work = tmp_path.resolve() / "work"
    work.mkdir()
    payload, planted, expect_daemon, consumed_expected = build(root, work)
    if (expect_daemon == "pass" and payload["tool_name"] in he._EVOLUTION_TOOLS
            and _declined_form(payload["tool_input"].get("file_path", ""))):
        pytest.skip("native-Windows path: hooks_eval declines a drive-letter file_path (409), "
                    "so the daemon cannot serve this no-op here")

    status, body = _post(port, _evo_envelope(payload))
    assert _verdict(status) == expect_daemon, (status, body)
    if status == 200:
        assert body.decode("utf-8") == EVO_SILENT
    else:
        assert json.loads(body)["error"] == "needs_local_body"

    before = {p: p.read_bytes() for p in planted}
    proc = _run_evolution_script(root, payload, work)
    assert proc.returncode == 0 and proc.stdout == b"", (proc.returncode, proc.stdout, proc.stderr)
    consumed = {p for p in planted if not p.exists()}
    assert consumed == ({consumed_expected} if consumed_expected else set()), (
        f"the script consumed {sorted(map(str, consumed))}, the scenario expected "
        f"{consumed_expected}")
    for p in planted:
        if p not in consumed:
            assert p.read_bytes() == before[p], "the script rewrote a sidecar it should not have touched"
    if _verdict(status) == "pass":
        assert not consumed, "the daemon served a no-op for a call on which the script had work to do"


@pytest.mark.parametrize("payload", [
    {"hook_event_name": "PostToolUse", "tool_name": "Edit", "session_id": WORKER, "tool_input": "text"},
    {"hook_event_name": "PostToolUse", "tool_name": "Edit", "session_id": WORKER, "tool_input": ["x"]},
    {"hook_event_name": "PostToolUse", "tool_name": "Edit", "session_id": WORKER,
     "tool_input": {"file_path": 7}},
    {"hook_event_name": "PostToolUse", "tool_name": "Edit", "session_id": WORKER,
     "tool_input": {"file_path": ""}},
    {"hook_event_name": "PostToolUse", "tool_name": ["Edit"], "session_id": WORKER,
     "tool_input": {"file_path": "/tmp/x.py"}},
    {"hook_event_name": "PostToolUse", "tool_name": None, "session_id": WORKER,
     "tool_input": {"file_path": "/tmp/x.py"}},
    {"hook_event_name": "PostToolUse", "session_id": WORKER},
], ids=["tool_input-string", "tool_input-list", "file_path-int", "file_path-empty", "tool_name-list",
        "tool_name-null", "no-tool-keys"])
def test_a_payload_shape_the_script_ignores_is_a_silent_pass_not_an_error(running_daemon, tmp_path,
                                                                           payload):
    root, port = running_daemon
    _stage(root)
    status, body = _post(port, _evo_envelope(payload))
    assert (status, body.decode("utf-8")) == (200, EVO_SILENT)
    proc = _run_evolution_script(root, payload, tmp_path)
    assert (proc.returncode, proc.stdout) == (0, b"")
    # control: with a usable path and a sidecar the same two entry points both act.
    t = _target(tmp_path)
    _plant(root, str(t.resolve()))
    status, _ = _post(port, _evo_envelope(_evo_payload("Edit", str(t))))
    assert status == 409


def test_a_declined_call_has_a_pinned_409_body_and_a_finalized_sidecar_passes_afterwards(
        running_daemon, tmp_path):
    """The full hand-off: the daemon declines while a sidecar is pending, the script finalizes it
    (one stream row, sidecar gone), and the next call for the same path is the silent pass."""
    root, port = running_daemon
    _stage(root)
    work = tmp_path.resolve()
    t = _target(work)
    sidecar = _plant(root, str(t.resolve()), content=json.dumps({
        "file_kind": "script_edit", "file_path": str(t), "file_path_rel": "target.py",
        "before_hash": "sha256:000000000000", "history_snapshot": None,
        "previous_revision_id": None, "by_agent": AGENT, "by_session_id": WORKER,
        "ts_pre": "2026-10-18T00:00:00", "script_path": "target.py"}))
    payload = _evo_payload("Edit", str(t))

    status, body = _post(port, _evo_envelope(payload))
    assert status == 409
    assert json.loads(body) == {
        "error": "needs_local_body", "fields": [],
        "detail": "evolution-record / PostToolUse: this call needs the local hook body"}

    proc = _run_evolution_script(root, payload, work)
    assert (proc.returncode, proc.stdout) == (0, b""), proc.stderr
    assert not sidecar.exists(), "the script must consume the sidecar it finalized"
    stream = root / "world" / "script-evolution.jsonl"
    # A script_edit row is spooled, not written inside the hook (); the flush lands it.
    assert not stream.exists(), "the hook must not write the stream itself"
    flushed = subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "_evolution_spool.py"), "flush", str(root / "world")],
        env={**os.environ, "PROJECT_ROOT": str(root), "STORAGE_BACKEND": "local"},
        capture_output=True, timeout=120)
    assert flushed.returncode == 0, flushed.stdout + flushed.stderr
    rows = [json.loads(line) for line in stream.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1, rows
    assert rows[0]["status"] == "awaiting_completion" and rows[0]["file_kind"] == "script_edit"
    assert rows[0]["agent"] == AGENT and rows[0]["file_path"] == "target.py"

    status, body = _post(port, _evo_envelope(payload))
    if _declined_form(t):
        assert status == 409, (status, body)      # hooks_eval hands every drive-letter path to the script, sidecar or not
        pytest.skip("native-Windows path: the legs above ran and passed, but a drive-letter path is always declined, "
                    "so the silent pass after the sidecar is gone cannot be observed here")
    assert (status, body.decode("utf-8")) == (200, EVO_SILENT)


# --- presence-tick on PostToolUse: the record, byte for byte ( u6) -------------------------------
#
# This is the one served pair that writes, so its byte-compat table compares what the writes leave behind
# rather than a tick. presence-tick.py main() is driven in-process in the shape the harness gives it: no
# MIND_* variable (so no agent dir and no phase), STORAGE_BACKEND=local, the agent found from the staged
# binding. The endpoint is driven over the SAME world, reset between the two runs, and everything either
# leaves behind (the presence file, the counter, the changelog, a stray lock, a history snapshot) is
# compared as text once the clocks are scrubbed. Each scenario also states what the script's own run must
# have left, so two empty worlds cannot match by accident (guard-2903).

POST_SILENT_PASS = ('{"ok": true, "hook_id": "presence-tick", "event": "PostToolUse", '
                    '"decision": "pass", "exit_code": 0, "stdout": "", "stderr": ""}')
_CLOCK = re.compile(r'("(?:ts|timestamp)": )"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d"')
_PRESENCE = f"presence/{AGENT}.jsonl"
_SEQ = f"presence/.seq-{AGENT}"


def _post_payload(tool="Read", **extra) -> dict:
    p = {"hook_event_name": "PostToolUse", "tool_name": tool, "session_id": WORKER,
         "tool_input": {"file_path": "/x/a.py"}, "tool_response": {"ok": True}}
    p.update(extra)
    return p


def _post_env(payload: dict, **over) -> dict:
    return _envelope(event="PostToolUse", payload=payload, **over)


def _in_flight(goal_id: str) -> str:
    """The agent's loop's claim: the goal of the session the loop runs in, never a worker's ()."""
    return f"in_flight:\n  goal_id: {goal_id}\n"


def _body(goal_id: str) -> str:
    """WORKER's own claim, the goal its presence records name."""
    return f"in_flight_bodies:\n  {WORKER}:\n    goal_id: {goal_id}\n"


def _core(goal_id: str, last_active: str) -> str:
    return (f"agent_status:\n  {AGENT}:\n    last_active: '{last_active}'\n"
            f"    in_flight:\n      goal_id: {goal_id}\n")


def _core_body(goal_id: str, last_active: str) -> str:
    return (f"agent_status:\n  {AGENT}:\n    last_active: '{last_active}'\n"
            f"    in_flight_bodies:\n      {WORKER}:\n        goal_id: {goal_id}\n")


def _stamped(last_active: str) -> str:
    return f"last_active: '{last_active}'\n"


def _reset_world(world: Path, setup: dict) -> None:
    """The world as a scenario starts it: no presence store, changelog or history, plus the given inputs."""
    import _team_state
    for name in ("presence", ".history", "team-state"):
        shutil.rmtree(world / name, ignore_errors=True)
    for name in ("changelog.jsonl", "changelog.lock", "team-state.yaml"):
        (world / name).unlink(missing_ok=True)
    presence = world / "presence"
    if "seq" in setup or "presence" in setup:
        presence.mkdir(parents=True)
    if "seq" in setup:
        (presence / f".seq-{AGENT}").write_text(setup["seq"], encoding="utf-8")
    if "presence" in setup:
        (presence / f"{AGENT}.jsonl").write_text(setup["presence"], encoding="utf-8")
    if "row" in setup:
        row = _team_state.row_path(world, AGENT)
        row.parent.mkdir(parents=True, exist_ok=True)
        row.write_text(setup["row"], encoding="utf-8")
    if "core" in setup:
        (world / "team-state.yaml").write_text(setup["core"], encoding="utf-8")


def _snapshot(world: Path) -> dict:
    """Everything the script or the handler can leave in the world, as text, clocks scrubbed. The inputs a
    scenario stages (the fixture's aspirations, the team-state files) are not part of the comparison."""
    out = {}
    for p in sorted(world.rglob("*")):
        rel = p.relative_to(world)
        if p.is_file() and rel.name not in ("aspirations.jsonl", "team-state.yaml") and rel.parts[0] != "team-state":
            out[rel.as_posix()] = _CLOCK.sub(r'\1"<clock>"', p.read_text(encoding="utf-8"))
    return out


def _lines(text) -> list:
    return [ln for ln in (text or "").splitlines() if ln.strip()]


@pytest.fixture
def post_world(running_daemon, monkeypatch):
    """The staged root with presence-tick.py aimed at its world in the harness's shape: (root, port, world, ticks)."""
    root, port = running_daemon
    world = root / "world"
    ticks = _capture(monkeypatch)
    _stage(root)
    he._goal_ids.clear()
    paths, fileops = importlib.import_module("_paths"), importlib.import_module("_fileops")
    monkeypatch.setattr(paths, "PROJECT_ROOT", root)
    monkeypatch.setattr(paths, "WORLD_DIR", world)
    monkeypatch.setattr(paths, "AGENT_DIR", None)       # no MIND_AGENT in the hook: no agent dir, so no phase
    monkeypatch.setattr(fileops, "WORLD_DIR", world)
    monkeypatch.delenv("MIND_AGENT", raising=False)    # the write is attributed to 'system', as in the hook
    return root, port, world, ticks


def _script_call(monkeypatch, payload: dict) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    return _load_script().main()


def _daemon_call(port: int, payload: dict) -> int:
    status, body = _post(port, _post_env(payload))
    assert status == 200 and POST_SILENT_PASS == body.decode("utf-8"), (status, body)
    return json.loads(body)["exit_code"]


# (name, what the scenario stages, the tools called in turn,
#  what the SCRIPT's own run must leave: presence lines, counter text, changelog lines, ticks, last goal_id)
# The calls are WORKER's. "running" names the session the agent's loop runs in, REDUCER when absent; the loop's
# own session is not ticked here (full_allowed=False), so a scenario that makes WORKER the loop's expects 0 ticks.
POST_SCENARIOS = [
    ("the-first-call-creates-the-store", {}, ["Read"], (1, "1", 1, 1, "")),
    ("the-counter-continues", {"seq": "41", "presence": '{"seq": 41}\n'}, ["Edit", "Grep"], (3, "43", 2, 1, "")),
    ("a-bash-call-is-recorded-too", {}, ["Bash"], (1, "1", 1, 1, "")),
    ("a-counter-that-is-not-a-number-restarts-at-one", {"seq": "not-a-number"}, ["Read"], (1, "1", 1, 1, "")),
    ("an-empty-counter-restarts-at-one", {"seq": ""}, ["Read"], (1, "1", 1, 1, "")),
    ("a-counter-with-a-newline-is-read", {"seq": "7\n"}, ["Read"], (1, "8", 1, 1, "")),
    ("goal-id-from-the-row", {"row": _body("g-9-9")}, ["Read"], (1, "1", 1, 1, "g-9-9")),
    ("goal-id-from-the-core-when-there-is-no-row", {"core": _core_body("g-8-8", "2026-10-01T00:00:00")},
     ["Read"], (1, "1", 1, 1, "g-8-8")),
    ("the-newer-of-row-and-core-wins-the-core",
     {"row": _body("g-1-1") + _stamped("2026-10-01T00:00:00"), "core": _core_body("g-2-2", "2026-10-02T00:00:00")},
     ["Read"], (1, "1", 1, 1, "g-2-2")),
    ("the-newer-of-row-and-core-wins-the-row",
     {"row": _body("g-1-1") + _stamped("2026-10-02T00:00:00"), "core": _core_body("g-2-2", "2026-10-01T00:00:00")},
     ["Read"], (1, "1", 1, 1, "g-1-1")),
    ("a-row-without-in-flight-gives-no-goal-id", {"row": _stamped("2026-10-02T00:00:00")},
     ["Read"], (1, "1", 1, 1, "")),
    ("an-in-flight-that-is-not-a-mapping-gives-no-goal-id", {"row": "in_flight: [1, 2]\n", "running": WORKER},
     ["Read"], (1, "1", 1, 0, "")),
    ("a-body-row-that-is-not-a-mapping-gives-no-goal-id", {"row": f"in_flight_bodies:\n  {WORKER}: [1, 2]\n"},
     ["Read"], (1, "1", 1, 1, "")),
    ("a-corrupt-row-falls-back-to-the-core",
     {"row": "in_flight: [unclosed\n", "core": _core_body("g-3-3", "2026-10-01T00:00:00")},
     ["Read"], (1, "1", 1, 1, "g-3-3")),
    # : the loop's claim names the loop's own session's records and no other session's
    ("the-loops-goal-is-not-a-workers", {"row": _in_flight("g-7-7")}, ["Read"], (1, "1", 1, 1, "")),
    ("the-loops-goal-names-the-loops-own-session", {"row": _in_flight("g-7-7"), "running": WORKER},
     ["Read"], (1, "1", 1, 0, "g-7-7")),
    ("a-workers-own-row-beside-the-loops-goal", {"row": _in_flight("g-7-7") + _body("g-6-6")},
     ["Read"], (1, "1", 1, 1, "g-6-6")),
    ("the-core-loop-goal-is-not-a-workers", {"core": _core("g-5-5", "2026-10-01T00:00:00")},
     ["Read"], (1, "1", 1, 1, "")),
    ("no-tool-name-records-nothing", {}, [""], (0, None, 0, 0, None)),
    ("a-non-ascii-tool-name-is-escaped-alike", {}, ["Lé-ツ"], (1, "1", 1, 1, "")),
    ("calls-in-one-window-tick-once", {}, ["Read", "Grep", "Bash"], (3, "3", 3, 1, "")),
]


@pytest.mark.parametrize("name,setup,tools,expect", POST_SCENARIOS, ids=[s[0] for s in POST_SCENARIOS])
def test_the_daemon_records_exactly_as_presence_tick_does_on_post_tool_use(
        post_world, monkeypatch, name, setup, tools, expect):
    root, port, world, ticks = post_world
    rows, counter, changes, nticks, goal_id = expect
    (root / "agents" / AGENT / "session" / "running-session-id").write_text(setup.get("running", REDUCER),
                                                                           encoding="utf-8")

    def drive(send):
        _reset_world(world, setup)
        shutil.rmtree(root / "core" / "logs" / "heartbeat-hook", ignore_errors=True)
        del ticks[:]
        for tool in tools:
            assert send(_post_payload(tool)) == 0
        return _snapshot(world), _norm(ticks)

    via_script, ticks_script = drive(lambda payload: _script_call(monkeypatch, payload))
    via_daemon, ticks_daemon = drive(lambda payload: _daemon_call(port, payload))
    written = _lines(via_script.get(_PRESENCE))
    assert len(written) == rows, f"the script's own run did not leave {rows} presence line(s): {via_script!r}"
    assert via_script.get(_SEQ) == counter, via_script
    assert len(_lines(via_script.get("changelog.jsonl"))) == changes, via_script
    if goal_id is not None:
        assert json.loads(written[-1])["goal_id"] == goal_id, written[-1]
    assert len(ticks_script) == nticks and all(t[-1] == "post-tool" and t[3] is True for t in ticks_script), ticks_script
    assert not [k for k in via_script if k.endswith(".lock") or k.startswith(".history")], via_script
    assert via_daemon == via_script, (
        f"daemon and script disagree on {name}:\n script: {via_script!r}\n daemon: {via_daemon!r}")
    assert ticks_daemon == ticks_script, (ticks_script, ticks_daemon)


def test_the_counter_and_the_stream_continue_across_the_script_and_the_daemon(post_world, monkeypatch):
    """A call the daemon declines, or one it is down for, is the script's: the two must share one sequence."""
    root, port, world, _ = post_world
    _reset_world(world, {"row": _body("g-5-5")})
    for send, tool in [(lambda p: _script_call(monkeypatch, p), "Read"), (lambda p: _daemon_call(port, p), "Edit"),
                       (lambda p: _script_call(monkeypatch, p), "Grep"), (lambda p: _daemon_call(port, p), "Bash")]:
        assert send(_post_payload(tool)) == 0
    rows = [json.loads(ln) for ln in _lines((world / _PRESENCE).read_text(encoding="utf-8"))]
    assert [(r["seq"], r["tool"], r["goal_id"]) for r in rows] == [
        (1, "Read", "g-5-5"), (2, "Edit", "g-5-5"), (3, "Grep", "g-5-5"), (4, "Bash", "g-5-5")]
    assert len(_lines((world / "changelog.jsonl").read_text(encoding="utf-8"))) == 4


def test_a_record_has_the_scripts_fields_in_the_scripts_order_and_a_changelog_row_for_system(post_world):
    root, port, world, _ = post_world
    _reset_world(world, {})
    assert _daemon_call(port, _post_payload("Read")) == 0
    record = json.loads(_lines((world / _PRESENCE).read_text(encoding="utf-8"))[0])
    assert list(record) == ["ts", "agent", "tool", "goal_id", "phase", "seq", "session_id"], record
    assert (record["agent"], record["tool"], record["phase"], record["session_id"]) == (AGENT, "Read", "", WORKER)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", record["ts"])
    row = json.loads(_lines((world / "changelog.jsonl").read_text(encoding="utf-8"))[0])
    assert list(row) == ["timestamp", "agent", "file", "action", "summary", "lines_changed"], row
    assert (row["agent"], row["file"], row["action"], row["summary"], row["lines_changed"]) == (
        "system", _PRESENCE, "edit", "", 1)      # forward slashes, as _fileops.changelog_rel_path writes them ()


def _ctx(root: Path):
    from mind_api.src.agent_paths import AgentPathResolver
    return SimpleNamespace(paths=AgentPathResolver(root).resolve(AGENT))


@pytest.mark.parametrize("name", ["no-binding", "no-session-in-the-payload", "an-unpaired-surrogate"])
def test_a_call_the_daemon_cannot_do_as_the_script_does_is_declined_and_leaves_the_world_alone(
        post_world, name):
    root, port, world, ticks = post_world
    _reset_world(world, {"seq": "3", "presence": '{"seq": 3}\n'})
    payload = _post_payload("Read")
    if name == "no-binding":
        (root / "agents" / AGENT / "sessions" / WORKER / "binding.yaml").unlink()
    elif name == "no-session-in-the-payload":
        del payload["session_id"]
    else:
        payload["tool_name"] = "Rea\ud800d"
    before = _snapshot(world)
    status, body = _post(port, _post_env(payload))
    doc = json.loads(body)
    assert status == 409 and doc["error"] == "needs_local_body", (status, doc)
    assert _snapshot(world) == before and ticks == [], "a declined call must write and tick nothing"
    # control: the same harness serves and records an ordinary call
    (root / "agents" / AGENT / "sessions" / WORKER).mkdir(parents=True, exist_ok=True)
    (root / "agents" / AGENT / "sessions" / WORKER / "binding.yaml").write_text(f"agent: {AGENT}\n", encoding="utf-8")
    assert _daemon_call(port, _post_payload("Read")) == 0
    assert len(_lines((world / _PRESENCE).read_text(encoding="utf-8"))) == 2


def test_a_lock_that_is_not_free_in_time_declines_before_anything_is_written(post_world, monkeypatch):
    root, port, world, _ = post_world
    monkeypatch.setattr(he, "_LOCK_WAIT_S", 0.05)
    _reset_world(world, {})
    presence = world / _PRESENCE
    presence.parent.mkdir(parents=True)
    lock = presence.with_suffix(".lock")
    lock.write_text("someone-else", encoding="utf-8")                  # a fresh lock another process holds
    started = time.monotonic()
    assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) is None
    assert time.monotonic() - started < 1.0
    assert not presence.exists() and not (world / _SEQ).exists() and not (world / "changelog.jsonl").exists()
    assert lock.read_text(encoding="utf-8") == "someone-else", "a lock that is not ours is never released"
    lock.unlink()
    assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) == he.PASS
    assert len(_lines(presence.read_text(encoding="utf-8"))) == 1


def test_the_in_process_lock_every_daemon_writer_holds_is_honoured(post_world, monkeypatch):
    root, port, world, _ = post_world
    from mind_api.src import file_locks
    monkeypatch.setattr(he, "_LOCK_WAIT_S", 0.05)
    _reset_world(world, {})
    held = file_locks.manager().get(world / _PRESENCE)
    held.acquire()
    try:
        assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) is None
        assert not (world / _PRESENCE).exists()
    finally:
        held.release()
    assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) == he.PASS


def test_a_stale_lock_is_broken_as_the_scripts_own_backend_breaks_it(post_world):
    root, port, world, _ = post_world
    _reset_world(world, {})
    presence = world / _PRESENCE
    presence.parent.mkdir(parents=True)
    lock = presence.with_suffix(".lock")
    lock.write_text("crashed-holder", encoding="utf-8")
    old = time.time() - 120
    os.utime(lock, (old, old))
    assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) == he.PASS
    assert len(_lines(presence.read_text(encoding="utf-8"))) == 1 and not lock.exists()


def test_a_changelog_lock_that_is_not_free_drops_the_audit_row_not_the_record(post_world, monkeypatch, capsys):
    root, port, world, _ = post_world
    fileops = importlib.import_module("_fileops")
    monkeypatch.setattr(he, "_LOCK_WAIT_S", 0.05)
    _reset_world(world, {})
    world.mkdir(exist_ok=True)
    lock = world / "changelog.lock"
    lock.write_text("someone-else", encoding="utf-8")
    drops = fileops._CHANGELOG_DROPS["count"]
    assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) == he.PASS
    assert len(_lines((world / _PRESENCE).read_text(encoding="utf-8"))) == 1, "the record stands"
    assert not (world / "changelog.jsonl").exists(), "only the audit row is lost"
    assert fileops._CHANGELOG_DROPS["count"] == drops + 1 and "changelog row DROPPED" in capsys.readouterr().err
    lock.unlink()
    assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) == he.PASS
    assert len(_lines((world / "changelog.jsonl").read_text(encoding="utf-8"))) == 1


def test_the_handler_writes_with_localbackend_never_through_the_daemons_backend(post_world, monkeypatch):
    """The point of the pin (): under the daemon's own backend every one of these writes would be a
    lock-table round trip and a whole-object rewrite. A backend that fails on any use proves none is made."""
    root, port, world, _ = post_world
    storage_backend, fileops = importlib.import_module("storage_backend"), importlib.import_module("_fileops")

    class Poison:
        def __getattr__(self, name):
            raise AssertionError(f"get_backend().{name} was used by the presence handler")

    monkeypatch.setattr(storage_backend, "get_backend", lambda: Poison())
    monkeypatch.setattr(fileops, "get_backend", lambda: Poison())
    _reset_world(world, {"row": _body("g-4-4")})
    assert he._presence_tick_post_tool(_ctx(root), _post_env(_post_payload("Read"))) == he.PASS
    assert json.loads(_lines((world / _PRESENCE).read_text(encoding="utf-8"))[0])["goal_id"] == "g-4-4"
    assert len(_lines((world / "changelog.jsonl").read_text(encoding="utf-8"))) == 1


def test_presence_is_exempt_from_history_snapshots_so_the_handler_takes_none(post_world):
    """The script's locked_append_jsonl calls save_history, which returns early for this path; the handler does
    not call it. If presence/ ever leaves that exemption the script starts snapshotting and this fails first."""
    root, port, world, _ = post_world
    assert importlib.import_module("_fileops")._is_snapshot_blacklisted(world, Path("presence") / f"{AGENT}.jsonl")


@pytest.fixture
def goal_ids(tmp_path, monkeypatch):
    """A bare world and a spy on the function the script itself calls: (world, calls to read_agent_row).
    Beside the world, the agent state dir that makes REDUCER the session the agent's loop runs in (_gid)."""
    import _team_state
    he._goal_ids.clear()
    world = tmp_path / "goal-world"
    world.mkdir()
    (tmp_path / "goal-state").mkdir()
    (tmp_path / "goal-state" / "running-session-id").write_text(REDUCER + "\n", encoding="utf-8")
    calls: list = []
    real = _team_state.read_agent_row

    def spy(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(_team_state, "read_agent_row", spy)
    return world, calls


def _write_row(world: Path, text: str) -> Path:
    import _team_state
    row = _team_state.row_path(world, AGENT)
    row.parent.mkdir(parents=True, exist_ok=True)
    row.write_text(text, encoding="utf-8")
    return row


def _gid(world: Path, agent: str = AGENT, sid: str = REDUCER) -> str:
    """The goal session `sid` executes, read through the memo. These tests stage the loop's claim (in_flight),
    and REDUCER is the loop's session (the goal_ids fixture), so by default this reads that claim."""
    return he._executing_goal_id(world, agent, sid, world.parent / "goal-state")


def _bump(path: Path) -> None:
    """Move mtime on, so a rewrite of equal size cannot hide behind a coarse clock."""
    t = path.stat().st_mtime + 5
    os.utime(path, (t, t))


def test_the_goal_id_is_read_once_while_neither_file_changes(goal_ids):
    world, calls = goal_ids
    _write_row(world, _in_flight("g-1-1"))
    assert [_gid(world) for _ in range(5)] == ["g-1-1"] * 5
    assert len(calls) == 1


def test_the_remembered_row_names_each_calling_session_its_own_goal(goal_ids):
    """The memo keeps the row, never a goal: the goal is picked per call for the calling session, and the
    loop's session is read on every call. A memo of the first answer would hand it to every later session
    (g-378-18813), and a memo of running-session-id would keep naming the loop's goal on a session the loop
    has left."""
    world, calls = goal_ids
    other = "sid-hooks-eval-other-0003"
    _write_row(world, _in_flight("g-1-1") + _body("g-2-2"))
    assert [_gid(world, sid=s) for s in (REDUCER, WORKER, other, WORKER, REDUCER)] == [
        "g-1-1", "g-2-2", "", "g-2-2", "g-1-1"]
    (world.parent / "goal-state" / "running-session-id").write_text(other + "\n", encoding="utf-8")
    assert [_gid(world, sid=s) for s in (REDUCER, WORKER, other)] == ["", "g-2-2", "g-1-1"]
    assert len(calls) == 1, "neither team-state file changed, so the row is read once"


@pytest.mark.parametrize("change", ["row-rewritten", "core-appears", "core-rewritten", "row-removed"])
def test_a_change_to_either_file_is_read_again(goal_ids, change):
    world, calls = goal_ids
    row = _write_row(world, _in_flight("g-1-1") + _stamped("2026-10-01T00:00:00"))
    assert _gid(world) == "g-1-1"
    if change == "row-rewritten":
        row.write_text(_in_flight("g-2-2") + _stamped("2026-10-01T00:00:00"), encoding="utf-8")
        _bump(row)
        expected = "g-2-2"
    elif change == "core-appears":
        (world / "team-state.yaml").write_text(_core("g-3-3", "2026-10-09T00:00:00"), encoding="utf-8")
        expected = "g-3-3"
    elif change == "core-rewritten":
        core = world / "team-state.yaml"
        core.write_text(_core("g-3-3", "2026-10-09T00:00:00"), encoding="utf-8")
        assert _gid(world) == "g-3-3"
        core.write_text(_core("g-4-4", "2026-10-09T00:00:00"), encoding="utf-8")
        _bump(core)
        expected = "g-4-4"
    else:
        row.unlink()
        expected = ""
    before = len(calls)
    assert _gid(world) == expected
    assert len(calls) == before + 1, "the change must not be served from the memo"


def test_the_memo_expires_after_its_ttl(goal_ids, monkeypatch):
    world, calls = goal_ids
    _write_row(world, _in_flight("g-1-1"))
    monkeypatch.setattr(he, "_GOAL_ID_TTL_S", 0.0)
    assert [_gid(world) for _ in range(3)] == ["g-1-1"] * 3
    assert len(calls) == 3


def _clock_ahead(monkeypatch, seconds: float) -> None:
    """The handler's clock reads `seconds` later than the real one, and the files stand still."""
    real = time.monotonic
    monkeypatch.setattr(he, "time", SimpleNamespace(monotonic=lambda: real() + seconds))


def test_a_memo_older_than_the_old_ttl_is_served_while_the_files_stand(goal_ids, monkeypatch):
    """ u7: at 30 s the clock, not a write, made one Post call in four parse the 116 KB core file
    again. Production writers replace the files atomically, so the signature sees a change; the TTL only
    bounds a rewrite it could not see. The control at the end: the same shifted clock still reads a change."""
    world, calls = goal_ids
    row = _write_row(world, _in_flight("g-1-1"))
    assert _gid(world) == "g-1-1"
    _clock_ahead(monkeypatch, 120.0)
    assert _gid(world) == "g-1-1"
    assert len(calls) == 1, "120 s is older than the 30 s the memo used to live and nothing was written"
    row.write_text(_in_flight("g-2-2"), encoding="utf-8")
    _bump(row)
    assert _gid(world) == "g-2-2"
    assert len(calls) == 2


def test_the_memo_still_expires_at_the_ttl_in_force(goal_ids, monkeypatch):
    """The patched 0.0 of test_the_memo_expires_after_its_ttl proves the comparison exists; it cannot tell a
    300 s bound from none. This one reads the constant itself: held just inside it, read again just past it."""
    world, calls = goal_ids
    _write_row(world, _in_flight("g-1-1"))
    assert _gid(world) == "g-1-1"
    _clock_ahead(monkeypatch, he._GOAL_ID_TTL_S - 1.0)
    assert _gid(world) == "g-1-1"
    assert len(calls) == 1
    _clock_ahead(monkeypatch, he._GOAL_ID_TTL_S + 1.0)
    assert _gid(world) == "g-1-1"
    assert len(calls) == 2


def test_the_memo_is_capped(goal_ids, monkeypatch):
    world, calls = goal_ids
    monkeypatch.setattr(he, "_GOAL_ID_CAP", 3)
    for i in range(10):
        _gid(world, f"agent-{i}")
    assert len(he._goal_ids) == 3 and all(k[1].startswith("agent-") for k in he._goal_ids)
    assert len(calls) == 10


def test_a_failed_read_is_an_empty_goal_id_and_is_not_remembered(goal_ids, monkeypatch):
    import _team_state
    world, calls = goal_ids
    _write_row(world, _in_flight("g-1-1"))
    good = _team_state.read_agent_row

    def boom(*a, **k):
        raise RuntimeError("read failed")

    monkeypatch.setattr(_team_state, "read_agent_row", boom)
    assert _gid(world) == "" and not he._goal_ids
    monkeypatch.setattr(_team_state, "read_agent_row", good)
    assert _gid(world) == "g-1-1"


def test_a_file_that_changes_during_the_read_is_not_remembered_as_current(goal_ids, monkeypatch):
    """The signature is taken BEFORE the read, so a rewrite that lands in between leaves a memo whose
    signature is already stale: the next call reads again instead of serving the old answer."""
    import _team_state
    world, calls = goal_ids
    row = _write_row(world, _in_flight("g-1-1"))
    inner = _team_state.read_agent_row

    def rewriting(*a, **k):
        result = inner(*a, **k)
        row.write_text(_in_flight("g-2-2") + "# written during the read\n", encoding="utf-8")
        return result

    monkeypatch.setattr(_team_state, "read_agent_row", rewriting)
    assert _gid(world) == "g-1-1"
    monkeypatch.setattr(_team_state, "read_agent_row", inner)
    assert _gid(world) == "g-2-2"


def test_exactly_the_audited_pairs_are_served():
    """Serving a pair is a decision with a byte-compat table behind it. A new key here must
    arrive with its own table, so this fails until the set below is edited on purpose."""
    assert set(he.HOOKS) == {("presence-tick", "PreToolUse"), ("presence-tick", "PostToolUse"),
                             ("evolution-record", "PostToolUse"), ("context-reads-record", "PostToolUse"),
                             ("bash-edit-record", "PostToolUse"), ("lock-symmetry-lint", "PostToolUse"),
                             ("tree-sync-check", "PostToolUse"),
                             # the gates of ; their table is test_hook_eval_gates.py
                             ("embedded-block-extraction-gate", "PreToolUse"), ("gradle-tests-gate", "PreToolUse"),
                             ("mutation-proof-hand-roll-gate", "PreToolUse"), ("silent-zero-gate", "PreToolUse"),
                             ("trailing-echo-exit-gate", "PreToolUse"),
                             # class A, the gates that also read the named file; their table is the same file
                             ("tree-yaml-validate-gate", "PreToolUse"), ("marker-placement-gate", "PreToolUse"),
                             ("rule-vs-convention-gate", "PreToolUse"),
                             # the gate that reads PROJECT_ROOT and nothing else (hooks_eval._ROOT_ENV_GATES)
                             ("session-manifest-write-gate-hook", "PreToolUse"),
                             # the gate that also reads the agent, with a decline for a target outside the root
                             ("bash-path-resolution-hook", "PreToolUse"),
                             # the gate that reads the bound agent's state files, declining an override and a path off the root
                             ("post-recovery-edit-gate", "PreToolUse")}
