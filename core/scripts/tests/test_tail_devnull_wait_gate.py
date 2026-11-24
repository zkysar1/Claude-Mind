"""Pin the PreToolUse[Bash] gate against `tail -f /dev/null` waits on Windows (rb-101849; owner go-ahead 2026-11-22).

On Windows a hard kill of the wrapper around a deliberate wait (`timeout 300 tail -f /dev/null` under a Monitor
expiry, TaskStop, a tool timeout or an interrupt) leaves the tail running with no parent, and it never ends:
200 had piled up on the owner desktop by 2026-11-22. An orphaned `sleep N` ends by itself, and
`tail --pid=PID -f /dev/null` ends when PID does (rb-100658), so both stay allowed. Linux boxes are not gated.

Three layers, each driven in the shape production uses:

* the predicate, with the forms the wait is written in, the forms that must pass, and the platform switch;
* the hook entry point (`tail-devnull-wait-gate.sh` reading hook-shaped JSON on stdin);
* the dispatcher that runs it as a registry child, and the live registry entry.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import _tail_devnull_wait_predicate as pred  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

GATE_SH = SCRIPTS / "tail-devnull-wait-gate.sh"
# Hand bash forward-slash paths, as production does (`bash $CLAUDE_PROJECT_DIR/core/scripts/...`). A pure backslash
# Windows path defeats `${BASH_SOURCE[0]%/*}`, so the wrapper cannot find itself and fails open with empty stdout
# (measured on the owner desktop 2026-11-22: the backslash form printed nothing where the forward form denied).
GATE_ARG = GATE_SH.as_posix()
DISPATCHER_ARG = (SCRIPTS / "hook-dispatcher.sh").as_posix()
LIVE_REGISTRY = ROOT / "core" / "config" / "hook-registry.json"
GATE_COMMAND = "bash $CLAUDE_PROJECT_DIR/core/scripts/tail-devnull-wait-gate.sh"
WIN = {pred.PLATFORM_ENV: "windows"}
LINUX = {pred.PLATFORM_ENV: "other"}

# The wait shape as agents wrote it (foxtrot's  cycle registration, the owner desktop's 200 orphans).
THE_WAIT = "timeout 300 tail -f /dev/null"


# --------------------------------------------------------------------------- predicate: refused on Windows

DENIED = [
    ("the_registered_wait", THE_WAIT),
    ("bare_follow", "tail -f /dev/null"),
    ("capital_F", "tail -F /dev/null &"),
    ("long_follow", "tail --follow=name /dev/null"),
    ("clustered_short_options", "tail -qf /dev/null"),
    ("nohup_backgrounded_with_redirects", "nohup tail -f /dev/null >/dev/null 2>&1 &"),
    ("between_other_commands", "echo start; timeout 300 tail -f /dev/null; echo end"),
    ("inside_bash_c", "bash -c 'timeout 300 tail -f /dev/null'"),
    ("behind_setsid", "setsid tail -f /dev/null"),
    ("windows_exe_path", "/usr/bin/tail.exe -f /dev/null"),
    ("after_double_dash", "tail -f -- /dev/null"),
]

ALLOWED = [
    ("pid_bounded_wait", "timeout 300 tail --pid=1234 -f /dev/null"),
    ("pid_bounded_wait_separate_value", "tail --pid 99 -f /dev/null"),
    ("the_recommended_sleep", "timeout 300 sleep 330"),
    ("tail_on_a_real_file", "tail -f log.txt"),
    ("no_follow", "tail -n 5 /dev/null"),
    ("quoted_in_a_grep", "grep 'tail -f /dev/null' notes.md"),
    ("quoted_in_an_echo", 'echo "use tail -f /dev/null"'),
    ("a_comment", "# tail -f /dev/null"),
    ("a_written_heredoc_body", "cat > x.md <<'EOF'\ntimeout 300 tail -f /dev/null\nEOF"),
    ("a_census_of_the_orphans", 'pgrep -fc "tail -f /dev/null"'),
    ("override", 'TAIL_DEVNULL_GATE_OVERRIDE="a keep-alive that must outlive the call" tail -f /dev/null'),
]


@pytest.mark.parametrize("name,command", DENIED, ids=[n for n, _ in DENIED])
def test_the_predicate_refuses_the_wait_on_windows(name, command):
    finding = pred.find_violation(command, WIN)
    assert finding and finding["source"] == "rb-101849", command


@pytest.mark.parametrize("name,command", ALLOWED, ids=[n for n, _ in ALLOWED])
def test_the_predicate_allows_bounded_and_non_running_forms(name, command):
    assert pred.find_violation(command, WIN) is None, command


@pytest.mark.parametrize("name,command", DENIED, ids=[n for n, _ in DENIED])
def test_the_predicate_never_fires_off_windows(name, command):
    assert pred.find_violation(command, LINUX) is None, command


def test_an_empty_override_reason_does_not_clear_the_command():
    assert pred.find_violation('TAIL_DEVNULL_GATE_OVERRIDE="" tail -f /dev/null', WIN)


def test_the_platform_follows_this_box_when_not_pinned():
    on_windows = sys.platform in ("win32", "cygwin", "msys")
    assert pred.is_windows({}) is on_windows
    assert bool(pred.find_violation(THE_WAIT, {})) is on_windows


@pytest.mark.parametrize("platform,expected", [("win32", True), ("cygwin", True), ("msys", True),
                                               ("linux", False), ("darwin", False)])
def test_the_unpinned_platform_is_read_from_sys_platform(monkeypatch, platform, expected):
    # The test above can only fail on one kind of box; faking sys.platform proves both branches on any box.
    monkeypatch.delenv(pred.PLATFORM_ENV, raising=False)
    monkeypatch.setattr(pred.sys, "platform", platform)
    assert pred.is_windows() is expected
    assert bool(pred.find_violation(THE_WAIT)) is expected


@pytest.mark.parametrize("bad", [None, "", 7, ["tail", "-f", "/dev/null"], "x" * 300_000, "echo 'unbalanced"],
                         ids=["none", "empty", "int", "list", "oversized", "unbalanced_quote"])
def test_the_predicate_fails_open(bad):
    assert pred.find_violation(bad, WIN) is None


def test_the_deny_text_names_the_bounded_alternatives_and_that_nothing_ran():
    text = pred.deny_text({"command": THE_WAIT})
    for needle in ("rb-101849", "sleep N", "timeout N sleep M", "tail --pid=PID -f /dev/null", "NOTHING in this call ran",
                   "TAIL_DEVNULL_GATE_OVERRIDE", THE_WAIT):
        assert needle in text, needle


# --------------------------------------------------------------------------- the hook entry point, in production shape


def _hook(command, tool="Bash", env_extra=None, drop_env=()):
    payload = {"tool_name": tool, "tool_input": {"command": command}}
    env = dict(os.environ)
    env.update(env_extra or {})
    for key in drop_env:
        env.pop(key, None)
    done = subprocess.run([BASH, GATE_ARG], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0, done.stderr  # hook contract: never non-zero
    return done.stdout.strip(), done.stderr


def _decision(stdout):
    return json.loads(stdout)["hookSpecificOutput"]["permissionDecision"]


def test_the_hook_denies_the_wait_on_windows():
    out, err = _hook(THE_WAIT, env_extra=WIN)
    assert _decision(out) == "deny"
    assert "rb-101849" in json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert err == ""


def test_the_hook_denies_with_no_agent_binding_in_the_environment():
    out, _ = _hook(THE_WAIT, env_extra=WIN, drop_env=("MIND_AGENT", "MIND_SID", "MIND_WORLD", "MIND_META"))
    assert _decision(out) == "deny"


@pytest.mark.skipif(sys.platform != "win32", reason="the unpinned deny needs a Windows box")
def test_the_hook_denies_on_this_windows_box_without_the_pin():
    out, _ = _hook(THE_WAIT, drop_env=(pred.PLATFORM_ENV,))
    assert _decision(out) == "deny"


def test_the_hook_approves_the_wait_off_windows_with_empty_stdout():
    out, _ = _hook(THE_WAIT, env_extra=LINUX)
    assert out == ""


def test_the_hook_approves_a_sleep_with_empty_stdout():
    out, _ = _hook("timeout 300 sleep 330", env_extra=WIN)
    assert out == ""


def test_the_hook_ignores_a_tool_that_is_not_bash():
    out, _ = _hook(THE_WAIT, tool="Write", env_extra=WIN)
    assert out == ""


@pytest.mark.parametrize("stdin", ["", "not json", "[]", '{"tool_name": "Bash"}', '{"tool_name": "Bash", "tool_input": 5}',
                                   '{"tool_name": "Bash", "tool_input": {"command": 7}}'])
def test_the_hook_fails_open_on_malformed_input(stdin):
    env = dict(os.environ)
    env.update(WIN)
    done = subprocess.run([BASH, GATE_ARG], input=stdin, capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == ""


def test_the_hook_touches_its_fire_sentinel():
    _hook("echo hi")
    assert (ROOT / "core" / "logs" / "hook-fires" / "tail-devnull-wait-gate").exists()


# --------------------------------------------------------------------------- registration: the dispatcher form


def _project(tmp_path):
    """A project dir of the dispatcher's own, so its sentinel, anomaly log and launch ledger stay out of the real
    tree (g-115-13874). The registry command keeps its $CLAUDE_PROJECT_DIR form and lands on a shim that runs this
    checkout's gate."""
    project = tmp_path / "project"
    (project / "core" / "logs").mkdir(parents=True)
    (project / "core" / "scripts").mkdir()
    (project / "core" / "scripts" / "tail-devnull-wait-gate.sh").write_bytes(('exec bash "%s"\n' % GATE_SH.as_posix()).encode())
    return project


def _dispatch(command, registry, project):
    payload = {"session_id": "s-1", "cwd": str(ROOT), "hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": command}, "tool_use_id": "t-1"}
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.update({"CLAUDE_PROJECT_DIR": str(project), "HOOK_DISPATCHER_REGISTRY": str(registry),
                "HOOK_DISPATCHER_SEMANTICS": "parallel", **WIN})
    return subprocess.run([BASH, DISPATCHER_ARG, "pre"], input=json.dumps(payload).encode(),
                          capture_output=True, env=env, timeout=60)


def test_the_dispatcher_runs_the_gate_as_a_registry_child(tmp_path):
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema": 1, "hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": GATE_COMMAND, "timeout": 15,
                                       "needles": ["tail.*/dev/null"]}]}]}}), encoding="utf-8")
    project = _project(tmp_path)
    denied = _dispatch(THE_WAIT, registry, project)
    assert denied.returncode == 0, denied.stderr
    assert _decision(denied.stdout.decode()) == "deny"
    assert "rb-101849" in denied.stdout.decode()
    assert _dispatch("timeout 300 sleep 330", registry, project).stdout.strip() == b""


def test_the_live_registry_registers_the_gate_once_for_bash_with_its_needle():
    registry = json.loads(LIVE_REGISTRY.read_text(encoding="utf-8"))
    found = [(block.get("matcher"), hook) for block in registry["hooks"]["PreToolUse"] for hook in block["hooks"]
             if hook.get("command") == GATE_COMMAND]
    assert len(found) == 1, found
    matcher, hook = found[0]
    assert matcher == "Bash" and hook["type"] == "command"
    assert isinstance(hook.get("timeout"), int) and 0 < hook["timeout"] <= 30
    assert hook.get("needles") == ["tail.*/dev/null"]
    assert "'tail.*/dev/null'" in GATE_SH.read_text(encoding="utf-8")  # the wrapper's cheap exit names the same needle


def test_the_live_dispatcher_lists_the_gate_among_the_children_a_bash_call_runs():
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.update({"CLAUDE_PROJECT_DIR": str(ROOT), "HOOK_DISPATCHER_SEMANTICS": "parallel"})
    env.pop("HOOK_DISPATCHER_REGISTRY", None)
    done = subprocess.run([BASH, DISPATCHER_ARG, "explain", "pre", "Bash"], capture_output=True, env=env, timeout=60)
    assert done.returncode == 0, done.stderr
    commands = [child["command"] for child in json.loads(done.stdout)["children"]]
    assert GATE_COMMAND in commands
