"""silent_when: a child whose own launcher would exit 0 in silence is not started (hook_silent.py).

Three layers, each able to fail alone:
  - the engine leaves a child out only when its named check says True, under both readings;
  - the registry names only checks that exist and answer for that entry's command;
  - each REAL launcher runs beside its check in a scratch project. A call the check leaves out must be one the launcher
    answers with exit 0, empty stdout, empty stderr and no python started. A call the check keeps in reaches python at
    least once per launcher: the control that the scratch project can tell the two apart.

To add a check: write it in hook_silent.PREDICATES, declare it on every registry block that runs that launcher, and add
rows to CASES for both answers.
"""
import json
import os
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_dispatch as hd  # noqa: E402
import hook_registry as hr  # noqa: E402
from test_hook_dispatcher import Rig, payload_for  # noqa: E402

REGISTRY = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
import shutil
import subprocess
import sys

import hook_silent as hs
from _runtime_bash import BASH

SEMANTICS = ["parallel", "sequential"]
SCRIPTS = Path(hd.__file__).resolve().parent
SID = "0f8fad5b-d9cb-469f-a165-70867728950e"
BOUNDED = ("no-stop-signal", "no-close-script-named")  # their cheap exit needs a usable timeout on PATH


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "rig")


def _registry(rig, names, silent=()):
    reg = rig.registry([("Bash", list(names))])
    hooks = reg["hooks"]["PreToolUse"][0]["hooks"]
    for index, check in silent:
        hooks[index]["silent_when"] = check
    return reg, hooks


def _dispatch(rig, reg, semantics, launched=None):
    rig.reset()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    raw = json.dumps(payload_for(cwd=str(rig.root))).encode()
    return hd.dispatch("pre", raw, reg, env, semantics, launched)


# --------------------------------------------------------------------------- the engine


@pytest.mark.parametrize("semantics", SEMANTICS)
def test_a_child_whose_check_says_true_is_not_started(rig, semantics, monkeypatch):
    reg, hooks = _registry(rig, ["ok", "see"], silent=[(0, "fake")])
    seen = []

    def check(payload, project_dir, env):
        seen.append((json.loads(payload)["tool_name"], project_dir, env.get("HOOK_DISPATCHER_STDIN_EOF")))
        return True

    monkeypatch.setitem(hs.PREDICATES, "fake", (hooks[0]["command"], check))
    launched = {}
    _dispatch(rig, reg, semantics, launched)
    assert rig.names() == ["see"]
    assert launched["n"] == 1
    assert seen == [("Bash", str(rig.root), "1")]  # the payload, project and environment the child would have been handed


@pytest.mark.parametrize("semantics", SEMANTICS)
@pytest.mark.parametrize("answer", [False, 1])
def test_only_the_answer_true_leaves_a_child_out(rig, semantics, answer, monkeypatch):
    reg, hooks = _registry(rig, ["ok"], silent=[(0, "fake")])
    monkeypatch.setitem(hs.PREDICATES, "fake", (hooks[0]["command"], lambda payload, project_dir, env: answer))
    _dispatch(rig, reg, semantics)
    assert rig.names() == ["ok"]


@pytest.mark.parametrize("semantics", SEMANTICS)
def test_a_check_that_raises_runs_the_child(rig, semantics, monkeypatch):
    reg, hooks = _registry(rig, ["ok"], silent=[(0, "fake")])

    def check(payload, project_dir, env):
        raise RuntimeError("cannot decide")

    monkeypatch.setitem(hs.PREDICATES, "fake", (hooks[0]["command"], check))
    _dispatch(rig, reg, semantics)
    assert rig.names() == ["ok"]


@pytest.mark.parametrize("semantics", SEMANTICS)
def test_a_check_answers_only_for_its_own_command(rig, semantics, monkeypatch):
    reg, hooks = _registry(rig, ["ok", "see"], silent=[(0, "fake"), (1, "no-such-check")])
    monkeypatch.setitem(hs.PREDICATES, "fake", (hooks[1]["command"], lambda payload, project_dir, env: True))
    launched = {}
    _dispatch(rig, reg, semantics, launched)
    # One names a check bound to another command, one names no check at all: both start. Counted by the engine, since two
    # parallel children appending to the rig's one log can lose a line on a loaded Windows box.
    assert launched["n"] == 2


def test_a_module_that_cannot_be_imported_runs_the_child(rig, monkeypatch):
    reg, _ = _registry(rig, ["ok"], silent=[(0, "session-not-parked")])
    monkeypatch.setitem(sys.modules, "hook_silent", None)  # makes the engine's import raise
    _dispatch(rig, reg, "parallel")
    assert rig.names() == ["ok"]


def test_a_child_with_a_check_has_no_window():
    assert hd.throttle_window({"min_interval_s": 60}) == 60.0
    assert hd.throttle_window({"min_interval_s": 60, "silent_when": "no-stop-signal"}) is None


def test_select_children_carries_the_check_name(rig):
    reg, _ = _registry(rig, ["ok", "see"], silent=[(1, "fake")])
    rows = hr.select_children(reg, "PreToolUse", "Bash")
    assert [row.get("silent_when") for row in rows] == [None, "fake"]


def test_passes_in_silence_refuses_what_it_cannot_judge(tmp_path):
    command = hs.PREDICATES["no-push-or-merge"][0]
    spec = {"command": command, "silent_when": "no-push-or-merge"}
    env = {"PATH": os.environ["PATH"], "HOOK_DISPATCHER_STDIN_EOF": "1"}
    assert hs.passes_in_silence(spec, b'{"tool_name": "Bash"}', str(tmp_path), env) is True  # the control: this one it can judge
    for payload in (b"", b'{"a": "\x00"}', b'{"a": "\xff"}', '{"tool_name": "Bash"}', None):
        assert hs.passes_in_silence(spec, payload, str(tmp_path), env) is False
    assert hs.passes_in_silence(dict(spec, command=command + " stamp"), b"{}", str(tmp_path), env) is False
    assert hs.passes_in_silence(dict(spec, silent_when=["no-push-or-merge"]), b"{}", str(tmp_path), env) is False
    assert hs.passes_in_silence(spec, b"{}", "", env) is False
    assert hs.passes_in_silence(spec, b"{}", str(tmp_path), None) is False


def test_a_timeout_in_a_windows_system_folder_does_not_count(tmp_path):
    name = "timeout.exe" if os.name == "nt" else "timeout"
    system, tools = tmp_path / "System32", tmp_path / "tools"
    for folder in (system, tools):
        folder.mkdir()
        (folder / name).write_bytes(b"")
        os.chmod(folder / name, 0o755)
    assert hs._first_timeout_is_usable(os.pathsep.join([str(tools), str(system)])) is True
    assert hs._first_timeout_is_usable(os.pathsep.join([str(system), str(tools)])) is False
    assert hs._first_timeout_is_usable(str(tmp_path)) is False


def test_a_read_that_cannot_be_bounded_keeps_the_child_in(tmp_path):
    (tmp_path / "agents").mkdir()
    spec = {"command": hs.PREDICATES["no-stop-signal"][0], "silent_when": "no-stop-signal"}
    env = {"PATH": os.environ["PATH"], "HOOK_DISPATCHER_STDIN_EOF": "1"}
    if hs._bounded_read_available(env):
        assert hs.passes_in_silence(spec, b"{}", str(tmp_path), env) is True
    assert hs.passes_in_silence(spec, b"{}", str(tmp_path), dict(env, HOOK_DISPATCHER_STDIN_EOF="")) is False
    assert hs.passes_in_silence(spec, b"{}", str(tmp_path), {"HOOK_DISPATCHER_STDIN_EOF": "1"}) is False


# --------------------------------------------------------------------------- the registry


def _declared():
    return [(event, block.get("matcher"), hook) for event, blocks in REGISTRY["hooks"].items()
            for block in blocks for hook in block["hooks"] if "silent_when" in hook]


def test_registry_checks_exist_and_answer_for_the_command_that_names_them():
    declared = _declared()
    assert declared, "the registry declares no silent_when, so this file would pin nothing"
    for event, matcher, hook in declared:
        assert hook["silent_when"] in hs.PREDICATES, (event, matcher)
        assert hook["command"] == hs.PREDICATES[hook["silent_when"]][0], (event, matcher)
        assert "min_interval_s" not in hook, (event, matcher)  # the window is ignored beside a check


def test_registry_declares_every_check_and_each_launcher_exists():
    assert {hook["silent_when"] for _, _, hook in _declared()} == set(hs.PREDICATES)
    for command, _ in hs.PREDICATES.values():
        assert command.startswith("bash $CLAUDE_PROJECT_DIR/core/scripts/")
        assert (SCRIPTS / command.rsplit("/", 1)[1]).is_file(), command


def test_registry_declares_a_check_on_every_block_that_runs_its_launcher():
    """A block left without the key still pays the start on every call, and nothing else would say so."""
    by_command = {command: name for name, (command, _) in hs.PREDICATES.items()}
    for event, blocks in REGISTRY["hooks"].items():
        for block in blocks:
            for hook in block["hooks"]:
                if hook["command"] in by_command:
                    assert hook.get("silent_when") == by_command[hook["command"]], (event, block.get("matcher"))


# --------------------------------------------------------------------------- the launchers


class Project:
    """A scratch project: the real launchers, the real helpers they read before deciding, and stand-ins for what a launcher
    reaches only after it has decided to work (the path helpers, and a python that records that it was started)."""

    def __init__(self, root):
        self.root = Path(root)
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        (self.root / "core" / "logs").mkdir()
        (self.root / "agents").mkdir()
        for command, _ in hs.PREDICATES.values():
            name = command.rsplit("/", 1)[1]
            shutil.copyfile(SCRIPTS / name, scripts / name)
            (scripts / (name[:-3] + ".py")).write_bytes(b"")
        for name in ("_hook_stdin.sh", "_hook_bash_cheap.sh", "_hook_payload.sh"):
            shutil.copyfile(SCRIPTS / name, scripts / name)
        (scripts / "_fetch_provenance_extract.py").write_bytes(b"")
        here = self.root.as_posix()
        (scripts / "_paths.sh").write_bytes(
            ('PROJECT_ROOT="%s"\nCORE_ROOT="%s/core"\nWORLD_PATH=""\nWORLD_DIR=""\nAGENTS_PARENT_DIR="agents"\n' % (here, here)).encode())
        (scripts / "_platform.sh").write_bytes(b":\n")
        self.marker = self.root / "python-started"
        tools = self.root / "bin"
        tools.mkdir()
        for name in ("python3", "python", "py"):
            (tools / name).write_bytes(b'#!/usr/bin/env bash\n: > "$PYTHON_STARTED"\necho started\n')
            os.chmod(tools / name, 0o755)
        self.env = dict(os.environ)
        # MIND_AGENT is injected into a Bash call only, never into a hook's environment (guard-1742): run without it.
        for key in ("MIND_AGENT", "MIND_WORLD", "BASH_ENV", "SEALED_SURFACES_CACHE", "SEALED_SURFACES_CONFIG",
                    "SEALED_SURFACE_GATE_PY", "STOP_SIGNAL_RELAY_STDIN_TIMEOUT_S", "ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S"):
            self.env.pop(key, None)
        self.env.update(CLAUDE_PROJECT_DIR=str(self.root), HOOK_DISPATCHER_STDIN_EOF="1", PYTHON_STARTED=str(self.marker),
                        PATH=str(tools) + os.pathsep + os.environ["PATH"])

    def session(self, agent, sid=SID, binding=True, manifest=None, progress=None):
        base = self.root / "agents" / agent / "sessions" / sid
        base.mkdir(parents=True, exist_ok=True)
        if binding:
            (base / "binding.yaml").write_bytes(("session_id: %s\nagent: %s\n" % (sid, agent)).encode())
        if manifest is not None:
            (base / "body-manifest.yaml").write_bytes(manifest)
        if progress is not None:
            (base / "body-progress").write_bytes(progress)

    def state_file(self, agent, name):
        folder = self.root / "agents" / agent / "session"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"")

    def sealed(self, needle, config_exists=True, same_mtime=True):
        config = self.root / "sealed-surfaces.md"
        cache = self.root / "core" / "logs" / "sealed-surface-needles"
        cache.write_bytes(needle.encode() + b"\n" + config.as_posix().encode() + b"\n")
        if config_exists:
            config.write_bytes(b"# surfaces\n")
            os.utime(config, (1700000000, 1700000000))
            os.utime(cache, (1700000000, 1700000000 if same_mtime else 1700000005))

    def run(self, check, payload):
        """(exit code, stdout, stderr, whether python was started) of the real launcher, started as the engine starts it."""
        if self.marker.exists():
            self.marker.unlink()
        argv = hr.command_argv(hs.PREDICATES[check][0], str(self.root))
        done = subprocess.run(argv, input=payload, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        return done.returncode, done.stdout, done.stderr, self.marker.exists()


def _payload(command="echo hi", **extra):
    doc = {"session_id": SID, "cwd": "/tmp", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
    doc.update(extra)
    return json.dumps(doc).encode()


ESCAPED = _payload("echo café")  # json.dumps writes the last letter as a backslash-u escape
SID_SECOND = ('{"cwd": "/tmp", "session_id": "%s", "tool_name": "Bash", "tool_input": {"command": "echo hi"}}' % SID).encode()
ACTIVE = b"role: observer\nbody_state: 'active'\n"
WORKING = b"2026-01-01T00:00:00 select g-001-01\n"
CLOSING = b"2026-01-01T00:00:00 close g-001-01\n"

# (id, check, arrange, payload, the check's answer, whether the launcher reaches python: True, False, or None for either)
CASES = [
    ("parked/one-binding-no-manifest", "session-not-parked", lambda p: p.session("alpha"), _payload(), True, False),
    ("parked/active-manifest", "session-not-parked", lambda p: p.session("alpha", manifest=ACTIVE), _payload(), True, False),
    ("parked/active-unquoted-no-newline", "session-not-parked", lambda p: p.session("alpha", manifest=b"body_state: active"), _payload(), True, False),
    ("parked/parked-manifest", "session-not-parked", lambda p: p.session("alpha", manifest=b"body_state: 'parked'\n"), _payload(), False, True),
    ("parked/no-binding", "session-not-parked", lambda p: None, _payload(), False, True),
    ("parked/binding-under-a-dot-name-only", "session-not-parked", lambda p: p.session(".hidden"), _payload(), False, True),
    ("parked/session-id-not-first", "session-not-parked", lambda p: p.session("alpha"), SID_SECOND, False, True),
    ("parked/manifest-of-65-lines", "session-not-parked", lambda p: p.session("alpha", manifest=b"note: x\n" * 64 + b"body_state: active\n"), _payload(), False, True),
    ("parked/active-manifest-with-crlf-line-ends", "session-not-parked", lambda p: p.session("alpha", manifest=b"role: 'observer'\r\nbody_state: 'active'\r\n"), _payload(), True, False),
    ("parked/parked-manifest-with-crlf-line-ends", "session-not-parked", lambda p: p.session("alpha", manifest=b"body_state: 'parked'\r\n"), _payload(), False, True),
    ("parked/two-carriage-returns", "session-not-parked", lambda p: p.session("alpha", manifest=b"body_state: 'active'\r\r\n"), _payload(), False, True),
    ("closing/no-progress-file", "body-not-closing", lambda p: p.session("alpha"), _payload(), True, False),
    ("closing/progress-names-other-work", "body-not-closing", lambda p: p.session("alpha", manifest=ACTIVE, progress=WORKING), _payload(), True, False),
    ("closing/close-without-a-manifest", "body-not-closing", lambda p: p.session("alpha", progress=CLOSING), _payload(), True, False),
    ("closing/closing", "body-not-closing", lambda p: p.session("alpha", manifest=ACTIVE, progress=CLOSING), _payload(), False, True),
    ("closing/release-no-newline", "body-not-closing", lambda p: p.session("alpha", manifest=ACTIVE, progress=b"t release"), _payload(), False, True),
    ("closing/the-word-in-a-later-field", "body-not-closing", lambda p: p.session("alpha", manifest=ACTIVE, progress=b"t select close\n"), _payload(), False, False),
    ("sealed/payload-names-no-surface", "no-sealed-surface-named", lambda p: p.sealed("pgrep|kept-surface"), _payload(), True, False),
    ("sealed/config-gone-cache-kept", "no-sealed-surface-named", lambda p: p.sealed("pgrep|kept-surface", config_exists=False), _payload(), True, False),
    ("sealed/payload-names-a-surface", "no-sealed-surface-named", lambda p: p.sealed("pgrep|kept-surface"), _payload("pgrep bash"), False, True),
    ("sealed/cache-older-than-config", "no-sealed-surface-named", lambda p: p.sealed("pgrep", same_mtime=False), _payload(), False, True),
    ("sealed/no-cache", "no-sealed-surface-named", lambda p: None, _payload(), False, True),
    ("sealed/escaped-payload", "no-sealed-surface-named", lambda p: p.sealed("pgrep"), ESCAPED, False, True),
    ("sealed/world-names-another-config", "no-sealed-surface-named", lambda p: (p.sealed("pgrep"), p.env.update(MIND_WORLD="/elsewhere")), _payload(), False, True),
    ("stop/nothing-pending", "no-stop-signal", lambda p: p.state_file("alpha", "agent-mode"), _payload(), True, False),
    ("stop/stop-requested", "no-stop-signal", lambda p: p.state_file("alpha", "stop-requested"), _payload(), False, True),
    ("stop/stall-notice-under-a-dot-name", "no-stop-signal", lambda p: p.state_file(".hidden", "loop-stall-notice"), _payload(), False, True),
    ("close/other-command", "no-close-script-named", lambda p: None, _payload(), True, False),
    ("close/names-the-close-script", "no-close-script-named", lambda p: None, _payload("bash core/scripts/iteration-close.sh --phase verify"), False, True),
    ("close/escaped-payload", "no-close-script-named", lambda p: None, ESCAPED, False, True),
    ("deploy/other-command", "no-push-or-merge", lambda p: None, _payload(), True, False),
    ("deploy/push", "no-push-or-merge", lambda p: None, _payload("git push origin main"), False, True),
    ("fetch/other-command", "no-fetch-command", lambda p: None, _payload(), True, False),
    ("fetch/show-before-git", "no-fetch-command", lambda p: None, _payload("echo show; git status"), True, False),
    ("fetch/git-show", "no-fetch-command", lambda p: None, _payload("git log -1; git show HEAD"), False, True),
    ("fetch/url", "no-fetch-command", lambda p: None, _payload("curl http://localhost:1/x"), False, True),
]


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_a_call_the_check_leaves_out_is_one_the_launcher_passes_in_silence(tmp_path, case):
    _, check, arrange, payload, expected, reaches_python = case
    project = Project(tmp_path / "p")
    arrange(project)
    if expected and check in BOUNDED and not hs._bounded_read_available(project.env):
        pytest.skip("no usable timeout on PATH: this launcher's cheap exit is not available on this box")
    spec = {"command": hs.PREDICATES[check][0], "silent_when": check, "timeout": 10}
    answer = hs.passes_in_silence(spec, payload, str(project.root), project.env)
    assert answer is expected
    code, out, err, started = project.run(check, payload)
    if answer:
        assert (code, out, err, started) == (0, b"", b"", False)
    elif reaches_python is not None:
        assert started is reaches_python


def test_the_table_holds_both_answers_and_a_control_for_every_check():
    for check in hs.PREDICATES:
        rows = [case for case in CASES if case[1] == check]
        assert any(case[4] is True for case in rows), check
        assert any(case[4] is False and case[5] is True for case in rows), check  # proves python is reachable in the scratch project


@pytest.mark.parametrize("semantics", SEMANTICS)
def test_dispatch_starts_nothing_for_a_real_launcher_left_out(tmp_path, semantics):
    project = Project(tmp_path / "p")
    hook = {"type": "command", "command": hs.PREDICATES["no-push-or-merge"][0], "timeout": 30, "silent_when": "no-push-or-merge"}
    reg = {"schema": 1, "hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}
    for command, starts in (("echo hi", 0), ("git push origin main", 1)):
        launched = {}
        code, _, _, anomalies = hd.dispatch("post", _payload(command, hook_event_name="PostToolUse"), reg, project.env, semantics, launched)
        assert (code, anomalies, launched["n"]) == (0, [], starts)
