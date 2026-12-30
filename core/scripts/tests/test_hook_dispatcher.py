"""Tests for the hook dispatcher: hook_dispatch.py (the engine), hook_registry.py (matching and the
builder) and hook-dispatcher.sh (the wrapper a settings.json names).

What is pinned here, and against what:

* matching and selection -- tables, and the Zak-Code harness's own HookSpec.matches when its
  checkout is present;
* the sequential fold -- the REAL Zak-Code HookManager runs the same scripted children once as
  separate settings.json slots and once behind the dispatcher; the folded results must agree;
* the parallel fold -- Claude Code's fold, written from the installed CLI's own merge (deny > ask >
  allow, extra context kept in order, last rewrite wins, exit 2 a block). No Claude Code process
  runs here; that arm is the pilot's.
* the builder -- the dispatcher-shaped settings.json passes the structural anchor and loses no hook.

Design and known gaps: core/config/conventions/hook-dispatcher.md
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import hook_dispatch as hd  # noqa: E402
import hook_registry as hr  # noqa: E402
from _runtime_bash import BASH  # noqa: E402
sys.path.insert(0, str(REPO))
from mind_api.src.lifecycle import is_pid_alive  # noqa: E402  (the shared console-independent liveness probe)

CHILD = TESTS / "hook_dispatch_child.py"
DRIVER = TESTS / "hook_dispatch_zak_driver.py"
ZAK_ROOT = Path(os.environ.get("ZAKCODE_CHECKOUT", "/opt/zak-code"))
ZAK_PY = ZAK_ROOT / ".venv" / "bin" / "python"
needs_zakcode = pytest.mark.skipif(not ZAK_PY.exists(), reason="no Zak-Code checkout with a virtualenv on this box")

DENY = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                               "permissionDecisionReason": "no way"}}
ADVISORY = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "permissionDecisionReason": "heads up", "additionalContext": "ctx-A"},
            "systemMessage": "heads up"}
BEHAVIORS = {
    "ok": {}, "ok2": {}, "deny": {"stdout": DENY},
    "exit2": {"code": 2, "stderr": "stop right there"},
    "exit2empty": {"code": 2},
    "exit2msg": {"code": 2, "stdout": {"message": "stdout reason"}, "stderr": "stderr reason"},
    "adv": {"stdout": ADVISORY, "stderr": "heads up"},
    "ctx": {"stdout": {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "ctx-B"}}},
    "inject": {"prepend_command": "export INJECTED=1; "},
    "see": {"context_of_input": True},
    "setpath": {"set_input": {"file_path": "rel/other.txt"}},
    "crash": {"code": 1, "stderr": "boom"},
    "crashmsg": {"code": 3, "stdout": {"message": "soft fail note"}},
    "plain": {"stdout": "plain words"},
    "badjson": {"stdout": "{not json"},
    "listjson": {"stdout": "[1, 2]"},
    "slow": {"sleep": 4},
    "grand": {"sleep": 30, "grandchild": True},
    "ignores": {"drain": False},
    "marker": {"env_of": "HOOK_DISPATCHER_STDIN_EOF"},
    "baddecision": {"stdout": {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "block",
                                                       "permissionDecisionReason": "r-bad", "additionalContext": "ctx-Y"},
                               "systemMessage": "sm-bad"}},
    "unknownkey": {"stdout": {"foo": 1, "systemMessage": "sm-unknown"}},
    "deferred": {"stdout": {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "defer",
                                                    "permissionDecisionReason": "lab defer"}}},
}


class Rig:
    """A directory of scripted children: spec.json, the call log, and registry builders."""

    child = CHILD  # the Claude Code lab swaps in a child that also records what the harness handed it
    behaviors = BEHAVIORS

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.spec = self.root / "spec.json"
        self.spec.write_text(json.dumps(self.behaviors), encoding="utf-8")
        self.log = self.root / "calls.jsonl"

    def hook(self, entry):
        name, timeout = (entry, None) if isinstance(entry, str) else entry
        if name.startswith("/"):  # a command that does not exist
            h = {"type": "command", "command": name}
        else:
            h = {"type": "command", "command": "%s %s %s %s" % (
                shlex.quote(sys.executable), shlex.quote(str(self.child)), name, shlex.quote(str(self.spec)))}
        if timeout is not None:
            h["timeout"] = timeout
        return h

    def blocks(self, blocks):
        return [{"matcher": m, "hooks": [self.hook(e) for e in entries]} for m, entries in blocks]

    def registry(self, blocks, event="PreToolUse"):
        return {"schema": 1, "hooks": {event: self.blocks(blocks)}}

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def names(self):
        return [c["name"] for c in self.calls()]

    def reset(self):
        self.log.write_text("", encoding="utf-8")


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "rig")


def payload_for(tool="Bash", tool_input=None, event="PreToolUse", cwd="/tmp", **extra):
    doc = {"session_id": "s-1", "cwd": cwd, "hook_event_name": event, "tool_name": tool,
           "tool_input": tool_input if tool_input is not None else {"command": "echo hi"}, "tool_use_id": "t-1"}
    doc.update(extra)
    return doc


def run(rig, blocks, semantics, tool="Bash", tool_input=None, event="PreToolUse", **extra):
    rig.reset()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    key = "pre" if event == "PreToolUse" else "post"
    raw = json.dumps(payload_for(tool, tool_input, event, cwd=str(rig.root), **extra)).encode()
    code, out, err, anomalies = hd.dispatch(key, raw, rig.registry(blocks, event), env, semantics)
    return code, (json.loads(out) if out else None), err, anomalies


# --------------------------------------------------------------------------- matching


@pytest.mark.parametrize("matcher,names,expected", [
    ("*", ("Bash",), True), ("", ("Bash",), True), (None, ("Bash",), True),
    ("Bash", ("Bash",), True), ("Bash", ("bash",), False), ("Bash", ("MultiEdit",), False),
    ("Edit|Write", ("Write",), True), ("Edit, Write", ("Write",), True), ("Edit,Write", ("Edit",), True),
    ("Edit", ("MultiEdit",), False), ("Edit", ("MultiEdit", "Edit"), True),
    ("Notebook.*", ("NotebookEdit",), True), ("mcp__.*", ("mcp__srv__tool",), True),
    ("Ba.", ("Bash",), True), ("Bas", ("Bash",), False), ("(", ("Bash",), False),
])
def test_matcher_matches_table(matcher, names, expected):
    assert hr.matcher_matches(matcher, names) is expected


def test_select_children_keeps_order_and_runs_a_command_once(rig):
    reg = rig.registry([("*", ["ok"]), ("Bash", ["ok", "see"]), ("Read", ["deny"]), ("Bash", ["see", "ok2"])])
    got = hr.select_children(reg, "PreToolUse", "Bash")
    assert [shlex.split(c["command"])[2] for c in got] == ["ok", "see", "ok2"]


def test_select_children_alias_classes(rig):
    reg = rig.registry([("Edit", ["ok"]), ("MultiEdit", ["ok", "see"]), ("Agent", ["ok2"]), ("Task", ["deny"]), ("task", ["see"])])
    names = lambda tool, aliases: [shlex.split(c["command"])[2] for c in hr.select_children(reg, "PreToolUse", tool, aliases)]  # noqa: E731
    assert names("Edit", False) == ["ok"]
    assert names("Edit", True) == ["ok", "see"]
    assert names("Task", False) == ["deny"]
    assert names("Task", True) == ["ok2", "deny", "see"]


def test_a_bare_bash_child_gets_the_resolved_bash_on_windows():
    """Every registry command starts with a bare "bash", and the engine spawns it with Popen. On
    Windows that lets CreateProcess search System32 before PATH and start the WSL launcher, which
    hung the first tool call of a served session (guard-580). Elsewhere PATH resolves it."""
    argv = hr.command_argv("bash $CLAUDE_PROJECT_DIR/core/scripts/x.sh", "C:/p")
    assert argv[1] == "C:/p/core/scripts/x.sh"
    if os.name == "nt":
        assert argv[0] == BASH and Path(BASH).is_absolute()
        assert "system32" not in BASH.lower()
    else:
        assert argv[0] == "bash"


def test_detect_semantics():
    assert hd.detect_semantics({"CLAUDECODE": "1"}) == "parallel"
    assert hd.detect_semantics({"ZAKCODE_SESSION": "abc"}) == "sequential"
    assert hd.detect_semantics({"CLAUDECODE": "1", "ZAKCODE_SESSION": "abc"}) == "parallel"
    assert hd.detect_semantics({}) == "sequential"
    assert hd.detect_semantics({"CLAUDECODE": "1", "HOOK_DISPATCHER_SEMANTICS": "sequential"}) == "sequential"
    assert hd.detect_semantics({}, override="claude-code") == "parallel"


# --------------------------------------------------------------------------- output reading


@pytest.mark.parametrize("stdout,expected", [
    (b"", ("", None, False, "")),
    (b"  plain words\n", ("plain words", None, False, "")),
    (b"[1, 2]", ("[1, 2]", None, False, "")),
    (b'{"message": "m", "arguments": {"a": 1}}', ("m", {"a": 1}, False, "")),
    (json.dumps(DENY).encode(), ("no way", None, True, "")),
    (json.dumps(ADVISORY).encode(), ("heads up", None, False, "ctx-A")),
    (b'{"hookSpecificOutput": {"updatedInput": {"command": "x"}, "additionalContext": 5}}', ("", {"command": "x"}, False, "")),
    (b'{"message": 7}', ("", None, False, "")),
])
def test_parse_stdout_reads_the_documented_shapes(stdout, expected):
    assert hd.parse_stdout(stdout) == expected


def test_merge_parallel_strongest_decision_wins_and_keeps_its_reasons():
    def part(decision=None, reason=None, updated=None, extras=()):
        return {"decision": decision, "reason": reason, "updated": updated, "extras": list(extras),
                "system": None, "block": None, "stop": None, "unknown": []}
    merged = hd.merge_parallel("PreToolUse", [
        part("allow", "fine", {"command": "a"}, ["c1"]), part("deny", "first no", None, ["c2"]),
        part("ask", "hmm"), part("deny", "second no", {"command": "b"})])
    assert merged["decision"] == "deny"
    assert merged["reasons"] == ["first no", "second no"]
    assert merged["updated"] == {"command": "b"}
    assert merged["extras"] == ["c1", "c2"]


def test_merge_parallel_ranks_deny_over_defer_over_ask_over_allow_like_claude_code():
    def part(decision):
        return {"decision": decision, "reason": decision, "updated": None, "extras": [], "system": None,
                "block": None, "stop": None, "unknown": []}
    for decisions, want in ((["allow", "defer"], "defer"), (["ask", "defer"], "defer"), (["defer", "deny"], "deny"),
                            (["allow", "ask"], "ask"), (["ask", "defer", "allow"], "defer")):
        assert hd.merge_parallel("PreToolUse", [part(d) for d in decisions])["decision"] == want, decisions


def test_the_answer_check_follows_what_claude_code_refuses_and_accepts():
    pre = "PreToolUse"
    good = {"hookSpecificOutput": {"hookEventName": pre, "permissionDecision": "deny", "permissionDecisionReason": "x"}}
    assert hd.answer_error(good, pre) is None
    # refused whole -- each of these was measured against Claude Code 2.1.287 in the lab
    assert hd.answer_error({"hookSpecificOutput": {"additionalContext": "x"}}, pre) == \
        'hookSpecificOutput is missing required field "hookEventName"'
    assert hd.answer_error({"hookSpecificOutput": {"hookEventName": "PostToolUse"}}, pre) == \
        "Hook returned incorrect event name: expected 'PreToolUse' but got 'PostToolUse'"
    assert hd.answer_error({"hookSpecificOutput": {"hookEventName": pre, "permissionDecision": "block"}}, pre).startswith(
        "hookSpecificOutput.permissionDecision: Invalid option")
    assert hd.answer_error({"hookSpecificOutput": {"hookEventName": pre, "additionalContext": 5}}, pre) == \
        "hookSpecificOutput.additionalContext: expected string, received number"
    assert hd.answer_error({"systemMessage": 5}, pre) == "systemMessage: expected string, received number"
    assert hd.answer_error({"continue": "no"}, pre) == "continue: expected boolean, received string"
    assert hd.answer_error({"decision": "deny"}, pre).startswith("decision: Invalid option")
    assert hd.answer_error({"systemMessage": None}, pre) == "systemMessage: expected string, received null"
    # accepted by Claude Code, so accepted here
    assert hd.answer_error({"foo": 1, "systemMessage": "s"}, pre) is None
    assert hd.answer_error({"decision": "block", "reason": "r"}, "PostToolUse") is None
    assert hd.answer_error({"decision": "block", "reason": "r"}, pre) is None
    assert hd.answer_error({"hookSpecificOutput": {"hookEventName": pre, "permissionDecision": "defer"}}, pre) is None


# --------------------------------------------------------------------------- running children


def test_sequential_first_deny_stops_the_chain_and_parallel_runs_every_child(rig):
    blocks = [("Bash", ["ok", "deny", "see"])]
    _, doc, _, _ = run(rig, blocks, "sequential")
    assert rig.names() == ["ok", "deny"]
    assert doc["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert doc["hookSpecificOutput"]["permissionDecisionReason"] == "no way"
    _, doc, _, _ = run(rig, blocks, "parallel")
    assert sorted(rig.names()) == ["deny", "ok", "see"]
    assert doc["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "saw:" in doc["hookSpecificOutput"]["additionalContext"]


def test_sequential_threads_a_rewrite_forward_and_parallel_hands_every_child_the_original(rig):
    blocks = [("Bash", ["inject", "see"])]
    _, doc, _, _ = run(rig, blocks, "sequential")
    assert doc["hookSpecificOutput"]["updatedInput"] == {"command": "export INJECTED=1; echo hi"}
    assert doc["hookSpecificOutput"]["additionalContext"] == 'saw:{"command": "export INJECTED=1; echo hi"}'
    _, doc, _, _ = run(rig, blocks, "parallel")
    assert doc["hookSpecificOutput"]["updatedInput"] == {"command": "export INJECTED=1; echo hi"}
    assert doc["hookSpecificOutput"]["additionalContext"] == 'saw:{"command": "echo hi"}'


def test_exit_2_blocks_in_both_harness_readings(rig):
    blocks = [("Bash", ["ok", "exit2", "see"])]
    _, doc, _, _ = run(rig, blocks, "sequential")
    assert rig.names() == ["ok", "exit2"]
    assert doc["hookSpecificOutput"]["permissionDecisionReason"] == "stop right there"
    _, doc, _, _ = run(rig, blocks, "parallel")
    assert doc["hookSpecificOutput"]["permissionDecision"] == "deny"
    # Claude Code words a blocking exit as "[<command as written>]: <stderr>" (measured in the Claude Code lab)
    assert doc["hookSpecificOutput"]["permissionDecisionReason"] == "[%s]: stop right there" % rig.hook("exit2")["command"]


def test_a_blocking_exit_with_no_stderr_says_so_the_way_claude_code_does(rig):
    _, doc, _, _ = run(rig, [("Bash", ["exit2empty"])], "parallel")
    assert doc["hookSpecificOutput"]["permissionDecisionReason"] == "[%s]: No stderr output" % rig.hook("exit2empty")["command"]


def test_an_answer_naming_the_wrong_event_is_refused_with_a_notice_like_claude_code_does(rig):
    # a Post-shaped answer from a Pre hook (and the reverse): Claude Code drops the whole answer and tells the user
    code, doc, _, anomalies = run(rig, [("Bash", ["ctx", "ok"])], "parallel")
    assert code == 0 and "hookSpecificOutput" not in doc
    assert doc["systemMessage"] == "hook hook_dispatch_child.py failed to run: Hook returned incorrect event name: " \
                                   "expected 'PreToolUse' but got 'PostToolUse'"
    assert [a["kind"] for a in anomalies] == ["invalid-answer"]
    _, doc, _, anomalies = run(rig, [("Bash", ["deny", "ctx"])], "parallel", event="PostToolUse", tool_response={"stdout": "x"})
    assert doc["hookSpecificOutput"]["additionalContext"] == "ctx-B"  # the well-formed sibling is still heard
    assert "incorrect event name: expected 'PostToolUse' but got 'PreToolUse'" in doc["systemMessage"]
    assert [a["kind"] for a in anomalies] == ["invalid-answer"]


def test_an_answer_that_breaks_the_schema_is_dropped_whole_and_its_siblings_are_still_heard(rig):
    code, doc, _, anomalies = run(rig, [("Bash", ["baddecision", "adv"])], "parallel")
    hso = doc["hookSpecificOutput"]
    assert hso["permissionDecision"] == "allow" and hso["additionalContext"] == "ctx-A"  # nothing of "block" or ctx-Y
    assert doc["systemMessage"].splitlines() == [
        'hook hook_dispatch_child.py failed to run: hookSpecificOutput.permissionDecision: Invalid option: '
        'expected one of "allow"|"deny"|"ask"|"defer"', "heads up"]
    assert [a["kind"] for a in anomalies] == ["invalid-answer"]
    # an unknown extra key is accepted by Claude Code, and so is its message
    _, doc, _, anomalies = run(rig, [("Bash", ["unknownkey"])], "parallel")
    assert doc == {"systemMessage": "sm-unknown"} and [a["kind"] for a in anomalies] == ["unmodelled-keys"]


def test_a_failed_exit_that_wrote_nothing_to_stderr_is_silent_to_the_user_but_logged(rig):
    code, doc, _, anomalies = run(rig, [("Bash", ["crashmsg", "ok"])], "parallel")  # exit 3, a stdout message, no stderr
    assert code == 0 and doc is None  # Claude Code says nothing about it either (measured)
    assert [a["kind"] for a in anomalies] == ["exit"]


def test_a_child_that_fails_otherwise_is_a_warning_never_a_block(rig):
    blocks = [("Bash", ["crash", "ok2"])]
    _, doc, _, anomalies = run(rig, blocks, "sequential")
    assert doc == {"message": "hook exited with code 1"}
    assert [a["kind"] for a in anomalies] == ["exit"]
    code, doc, err, anomalies = run(rig, blocks, "parallel")
    assert code == 0
    assert doc == {"systemMessage": "hook hook_dispatch_child.py exited with code 1: boom"}  # the user's notice, no decision
    assert b"boom" in err
    assert [a["kind"] for a in anomalies] == ["exit"]
    assert sorted(rig.names()) == ["crash", "ok2"]


def test_parallel_failures_reach_the_user_as_a_notice_and_never_block(rig):
    code, doc, _, anomalies = run(rig, [("Bash", [("slow", 1), "/nonexistent/hook-binary", "ok"])], "parallel")
    assert code == 0 and "hookSpecificOutput" not in doc
    notice = doc["systemMessage"].splitlines()
    assert notice[0] == "hook hook_dispatch_child.py timed out after 1.0s"
    assert notice[1].startswith("hook /nonexistent/hook-binary failed to start:")
    assert sorted(a["kind"] for a in anomalies) == ["spawn", "timeout"]
    assert sorted(rig.names()) == ["ok", "slow"]


def test_a_child_that_cannot_start_is_a_warning_and_is_recorded(rig):
    blocks = [("Bash", ["/nonexistent/hook-binary", "ok"])]
    _, doc, _, anomalies = run(rig, blocks, "sequential")
    assert doc["message"].startswith("hook failed to start:")
    assert rig.names() == ["ok"]
    assert [a["kind"] for a in anomalies] == ["spawn"]


def test_timeout_kills_the_child_and_its_own_child_and_the_chain_goes_on(rig):
    started = time.monotonic()
    _, doc, _, anomalies = run(rig, [("Bash", [("grand", 1), "ok"])], "sequential")
    assert time.monotonic() - started < 6
    assert doc == {"message": "hook timed out after 1.0s"}
    assert [a["kind"] for a in anomalies] == ["timeout"]
    assert rig.names() == ["grand", "ok"]
    pid = int((rig.root / "grandchild.pid").read_text())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and is_pid_alive(pid):  # not os.kill(pid, 0): on Windows signal 0 is CTRL_C_EVENT
        time.sleep(0.05)
    assert not is_pid_alive(pid), "the timed-out hook's own child survived it"


def test_every_parallel_child_gets_the_payload_bytes_unchanged(rig):
    rig.reset()
    raw = json.dumps(payload_for(cwd=str(rig.root))).encode()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    hd.dispatch("pre", raw, rig.registry([("Bash", ["ok", "see", "ok2"])]), env, "parallel")
    import hashlib
    assert {c["stdin_md5"] for c in rig.calls()} == {hashlib.md5(raw).hexdigest()}
    assert len(rig.calls()) == 3


def test_writers_at_the_same_moment_leave_every_call_record_whole(rig):
    """The children of a parallel batch write the call log at the same moment. Six writers are held until all are ready,
    then each appends 60 records of differing length: every record must be there once and whole. Without the lock the
    Windows append takes, a record was lost or cut down to a blank line (the red this was written for: JSONDecodeError
    on '' in test_every_parallel_child_gets_the_payload_bytes_unchanged, on a loaded box)."""
    rig.reset()
    code = ("import os, sys, time\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import hook_dispatch_child as child\n"
            "log, name = sys.argv[2], sys.argv[3]\n"
            "open(log + '.ready.' + name, 'w').close()\n"
            "while not os.path.exists(log + '.go'):\n"
            "    time.sleep(0.002)\n"
            "for i in range(60):\n"
            "    child.append_record(log, {'name': name, 'i': i, 'pad': 'x' * (i % 9)})\n")
    names = ["w%d" % n for n in range(6)]
    procs = [subprocess.Popen([sys.executable, "-c", code, str(TESTS), str(rig.log), name]) for name in names]
    try:
        give_up = time.time() + 60
        while not all(os.path.exists("%s.ready.%s" % (rig.log, name)) for name in names):
            assert time.time() < give_up, "the writers never started"
            time.sleep(0.01)
        Path("%s.go" % rig.log).write_text("", encoding="utf-8")
        assert [proc.wait(timeout=120) for proc in procs] == [0] * 6
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
    assert sorted((c["name"], c["i"]) for c in rig.calls()) == sorted((name, i) for name in names for i in range(60))


@pytest.mark.skipif(os.name != "nt", reason="a POSIX append is one write that lands whole, and takes no lock")
def test_a_writer_waits_for_the_call_log_lock(rig):
    """What the test above cannot show on every run: with the lock held here, a record does not arrive. The writer says it
    is ready on the line before it appends, so the wait that follows is spent at the lock and not on starting up."""
    import msvcrt
    import hook_dispatch_child as child
    rig.reset()
    ready = Path("%s.ready" % rig.log)
    code = ("import sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import hook_dispatch_child as child\n"
            "open(sys.argv[3], 'w').close()\n"
            "child.append_record(sys.argv[2], {'name': 'held'})\n")
    fd = os.open(str(rig.log), os.O_WRONLY | os.O_APPEND)
    proc = None
    try:
        os.lseek(fd, child.LOCK_AT, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        proc = subprocess.Popen([sys.executable, "-c", code, str(TESTS), str(rig.log), str(ready)])
        give_up = time.time() + 60
        while not ready.exists():
            assert time.time() < give_up and proc.poll() is None, "the writer never got as far as the append"
            time.sleep(0.01)
        with pytest.raises(subprocess.TimeoutExpired):
            proc.wait(timeout=2)
        assert rig.log.read_text(encoding="utf-8") == ""
        os.lseek(fd, child.LOCK_AT, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        assert proc.wait(timeout=60) == 0
    finally:
        os.close(fd)
        if proc is not None and proc.poll() is None:
            proc.kill()
    assert rig.names() == ["held"]


def test_a_child_that_never_reads_its_payload_does_not_break_the_dispatcher(rig):
    big = {"command": "x" * 1_000_000}
    for semantics in ("sequential", "parallel"):
        code, doc, _, anomalies = run(rig, [("Bash", ["ignores", "ok"])], semantics, tool_input=big)
        assert code == 0 and doc is None and anomalies == []


def test_every_child_is_told_its_stdin_ends_after_the_payload(rig):
    # stop-signal-relay.sh and iteration-close-reminder.sh read this to drain stdin on Windows ()
    for semantics in ("sequential", "parallel"):
        _, doc, _, _ = run(rig, [("*", ["marker"])], semantics, event="PostToolUse", tool_response={"stdout": "x"})
        assert doc["hookSpecificOutput"]["additionalContext"] == "env:1", semantics


def test_post_event_exit_2_is_feedback_in_both_readings(rig):
    blocks = [("Bash", ["ok", "exit2"])]
    _, doc, _, _ = run(rig, blocks, "sequential", event="PostToolUse", tool_response={"stdout": "x"})
    assert doc == {"message": "stop right there"}
    _, doc, _, _ = run(rig, blocks, "parallel", event="PostToolUse", tool_response={"stdout": "x"})
    assert doc == {"decision": "block", "reason": "[%s]: stop right there" % rig.hook("exit2")["command"]}


def test_nothing_selected_or_nothing_readable_is_silent(rig):
    assert run(rig, [("Read", ["deny"])], "sequential")[1:3] == (None, b"")
    env = {"CLAUDE_PROJECT_DIR": str(rig.root)}
    code, out, err, anomalies = hd.dispatch("pre", b"not json", rig.registry([("Bash", ["deny"])]), env, "sequential")
    assert (code, out, err) == (0, b"", b"") and anomalies[0]["kind"] == "payload-not-json"


def _anomaly_rows(rig):
    log = rig.root / "core" / "logs" / "hook-dispatcher.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_every_anomaly_row_carries_the_pid_of_the_process_that_wrote_it(rig):
    (rig.root / "core" / "logs").mkdir(parents=True)
    hd._note({"CLAUDE_PROJECT_DIR": str(rig.root), "MIND_SID": "s-1"}, "pre", [{"kind": "spawn"}, {"kind": "timeout"}])
    rows = _anomaly_rows(rig)
    assert [r["kind"] for r in rows] == ["spawn", "timeout"]
    assert [r["pid"] for r in rows] == [os.getpid()] * 2


# --------------------------------------------------------------------------- the launch ledger ()


def _ledger(rig):
    """{<day>/<file name>: size} of core/logs/hook-launches. The size of a file is its call count."""
    base = rig.root / "core" / "logs" / "hook-launches"
    if not base.exists():
        return {}
    return {"%s/%s" % (day.name, f.name): f.stat().st_size for day in base.iterdir() for f in day.iterdir()}


def _counted_call(rig, blocks, semantics, tool="Bash", event="PreToolUse", tool_input=None):
    """One call through dispatch and _note, the way main runs them: (launched, anomalies)."""
    (rig.root / "core" / "logs").mkdir(parents=True, exist_ok=True)
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    key = "pre" if event == "PreToolUse" else "post"
    raw = json.dumps(payload_for(tool, tool_input, event, cwd=str(rig.root))).encode()
    launched = {}
    _, _, _, anomalies = hd.dispatch(key, raw, rig.registry(blocks, event), env, semantics, launched=launched)
    hd._note(env, key, anomalies, launched)
    return launched, anomalies


def _today():
    return time.strftime("%Y-%m-%d")


def test_a_call_adds_one_byte_to_the_file_named_for_its_event_its_children_started_and_its_tool(rig):
    blocks = [("Bash", ["ok", "see", "ok2"])]
    launched, _ = _counted_call(rig, blocks, "parallel")
    assert launched == {"tool": "Bash", "n": 3}
    assert _ledger(rig) == {"%s/pre.3.Bash" % _today(): 1}
    _counted_call(rig, blocks, "parallel")  # the list of started children belongs to one call, not to the process
    assert _ledger(rig) == {"%s/pre.3.Bash" % _today(): 2}


def test_the_ledger_counts_children_started_and_not_children_selected(rig):
    # a block stops the sequential chain, so the third child is selected and never starts
    blocks = [("Bash", ["ok", "deny", "ok2"])]
    assert _counted_call(rig, blocks, "sequential")[0]["n"] == 2
    assert _counted_call(rig, blocks, "parallel")[0]["n"] == 3
    assert _ledger(rig) == {"%s/pre.2.Bash" % _today(): 1, "%s/pre.3.Bash" % _today(): 1}


def test_a_child_that_cannot_start_is_not_counted_as_started_and_leaves_its_anomaly_row_unchanged(rig):
    launched, anomalies = _counted_call(rig, [("Bash", ["/nonexistent/hook-a", "ok"])], "parallel")
    assert launched["n"] == 1 and [a["kind"] for a in anomalies] == ["spawn"]
    assert _ledger(rig) == {"%s/pre.1.Bash" % _today(): 1}
    rows = _anomaly_rows(rig)  # the ledger is a file of its own: the anomaly log keeps its seven keys
    assert set(rows[0]) == {"command", "kind", "detail", "ts", "event", "sid", "pid"}


def test_a_call_that_selects_no_child_is_still_a_call_that_started_none(rig):
    launched, _ = _counted_call(rig, [("Bash", ["ok"])], "parallel", tool="Read")
    assert launched == {"tool": "Read", "n": 0}
    assert _ledger(rig) == {"%s/pre.0.Read" % _today(): 1}


def test_the_ledger_keeps_the_two_events_apart(rig):
    _counted_call(rig, [("Bash", ["ok", "ok2"])], "parallel")
    _counted_call(rig, [("Bash", ["ok"])], "parallel", event="PostToolUse")
    assert _ledger(rig) == {"%s/pre.2.Bash" % _today(): 1, "%s/post.1.Bash" % _today(): 1}


def test_a_call_with_no_tool_name_is_counted_nowhere(rig):
    (rig.root / "core" / "logs").mkdir(parents=True)
    env = {"CLAUDE_PROJECT_DIR": str(rig.root)}
    for raw in (b"not json", json.dumps({"tool_input": {}}).encode(), b"[]"):
        launched = {}
        _, _, _, anomalies = hd.dispatch("pre", raw, rig.registry([("Bash", ["ok"])]), env, "parallel", launched=launched)
        hd._note(env, "pre", anomalies, launched)
        assert launched == {} and anomalies
    assert _ledger(rig) == {}


@pytest.mark.parametrize("tool,name", [
    ("Bash", "Bash"),
    ("mcp__claude-in-chrome__tabs_context", "mcp__claude-in-chrome__tabs_context"),
    ("../../etc/passwd", "______etc_passwd"),
    ("my tool\nsecond line", "my_tool_second_line"),
    ("outil-é", "outil-_"),
    ("", "_"),
    ("t" * 200, "t" * 80),
])
def test_a_tool_name_becomes_a_file_name_inside_the_day_folder_and_nowhere_else(rig, tool, name):
    _counted_call(rig, [("NoSuchTool", ["ok"])], "parallel", tool=tool)  # no child is selected, so n is 0 for every name
    on_disk = sorted(str(p.relative_to(rig.root / "core" / "logs")).replace(os.sep, "/")
                     for p in (rig.root / "core" / "logs").rglob("*") if p.is_file())
    assert on_disk == ["hook-launches/%s/pre.0.%s" % (_today(), name)]


def test_a_call_with_no_log_folder_writes_no_ledger_and_still_answers(rig):
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    launched = {}
    raw = json.dumps(payload_for(cwd=str(rig.root))).encode()
    code, _, _, anomalies = hd.dispatch("pre", raw, rig.registry([("Bash", ["ok"])]), env, "parallel", launched=launched)
    hd._note(env, "pre", anomalies, launched)
    assert code == 0 and launched["n"] == 1 and not (rig.root / "core").exists()


def test_a_ledger_that_cannot_be_written_never_costs_an_anomaly_row(rig):
    logs = rig.root / "core" / "logs"
    logs.mkdir(parents=True)
    (logs / "hook-launches").write_text("a file where the ledger folder goes", encoding="utf-8")
    hd._note({"CLAUDE_PROJECT_DIR": str(rig.root)}, "pre", [{"command": "x", "kind": "timeout", "detail": "1s"}],
             {"tool": "Bash", "n": 1})
    assert [r["kind"] for r in _anomaly_rows(rig)] == ["timeout"]


def test_a_call_that_ends_in_an_internal_error_counts_no_launch(rig, monkeypatch):
    (rig.root / "core" / "logs").mkdir(parents=True)
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(rig.registry([("Bash", ["ok"])])), encoding="utf-8")
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "HOOK_DISPATCHER_REGISTRY": str(reg)}
    monkeypatch.setattr(hd, "_read_stdin", lambda timeout: json.dumps(payload_for(cwd=str(rig.root))).encode())

    def crash(*args, **kwargs):
        kwargs["launched"].update(tool="Bash", n=0)  # the crash comes after the call had a tool name
        raise RuntimeError("boom")

    monkeypatch.setattr(hd, "dispatch", crash)
    old = signal.getsignal(signal.SIGTERM)  # main installs its own handler and a test must not keep it
    try:
        assert hd.main(["pre"], env) == 1
    finally:
        signal.signal(signal.SIGTERM, old)
    assert [r["kind"] for r in _anomaly_rows(rig)] == ["internal-error"] and _ledger(rig) == {}


# --------------------------------------------------------------------------- the rule reads ()
#
# A Read of .claude/rules/<name>.md is counted twice in the ledger: the tool's own entry, which says only that a Read happened and stays
# as it was, and an entry named for the rule. The post call counts it, so a Read that failed or was denied is not one.


def _read_rule(rig, name, event="PostToolUse"):
    """One Read of <project>/.claude/rules/<name>.md through dispatch and _note: (launched, anomalies)."""
    path = str(rig.root / ".claude" / "rules" / (name + ".md"))
    return _counted_call(rig, [("Read", ["ok"])], "parallel", tool="Read", event=event, tool_input={"file_path": path})


def test_a_post_read_of_a_rule_file_adds_one_byte_to_that_rules_own_file_beside_the_tools_unchanged_entry(rig):
    launched, _ = _read_rule(rig, "verify-before-assuming")
    assert launched == {"tool": "Read", "n": 1, "rule": "verify-before-assuming"}
    assert _ledger(rig) == {"%s/post.1.Read" % _today(): 1, "%s/rule.1.verify-before-assuming" % _today(): 1}


def test_a_read_moves_only_the_counter_of_the_rule_it_opened(rig):
    for name in ("verify-before-assuming", "verify-before-assuming", "no-scratchpad"):
        _read_rule(rig, name)
    day = _today()
    assert _ledger(rig) == {day + "/post.1.Read": 3, day + "/rule.1.verify-before-assuming": 2, day + "/rule.1.no-scratchpad": 1}
    before = _ledger(rig)
    _read_rule(rig, "self")
    after = _ledger(rig)
    assert {k: v for k, v in after.items() if before.get(k) != v} == {day + "/post.1.Read": 4, day + "/rule.1.self": 1}


def test_the_pre_call_of_a_read_counts_no_rule(rig):
    launched, _ = _read_rule(rig, "self", event="PreToolUse")
    assert launched == {"tool": "Read", "n": 1}
    assert _ledger(rig) == {"%s/pre.1.Read" % _today(): 1}


def test_only_a_read_of_a_plain_named_markdown_file_in_the_projects_own_rules_folder_names_a_rule(rig):
    root, rules = rig.root, rig.root / ".claude" / "rules"
    cases = [
        ("Read", {"file_path": str(root / "README.md")}),  # not in the rules folder
        ("Read", {"file_path": str(rules / "sub" / "x.md")}),  # a folder down
        ("Read", {"file_path": str(rules.parent / "x.md")}),  # beside the folder, not in it
        ("Read", {"file_path": str(root.parent / "other" / ".claude" / "rules" / "x.md")}),  # another project's rules
        ("Read", {"file_path": str(rules / "x.txt")}),  # not markdown
        ("Read", {"file_path": str(rules / ".md")}),  # no name
        ("Read", {"file_path": str(rules / "a b.md")}),  # not a plain name: the name becomes a file name
        ("Read", {"file_path": str(rules / ("x" * 81 + ".md"))}),
        ("Read", {"file_path": 7}), ("Read", {"file_path": ""}), ("Read", {}),
        ("Edit", {"file_path": str(rules / "x.md")}), ("Write", {"file_path": str(rules / "x.md")}),
        ("Bash", {"command": "cat .claude/rules/x.md"}),
    ]
    for tool, tool_input in cases:
        launched, _ = _counted_call(rig, [("NoSuchTool", ["ok"])], "parallel", tool=tool, event="PostToolUse", tool_input=tool_input)
        assert "rule" not in launched, (tool, tool_input)
    assert not [name for name in _ledger(rig) if "/rule." in name]


def test_a_relative_path_is_taken_against_the_cwd_of_the_call(rig):
    launched, _ = _counted_call(rig, [("Read", ["ok"])], "parallel", tool="Read", event="PostToolUse",
                                tool_input={"file_path": ".claude/rules/self.md"})  # the payload's cwd is the project
    assert launched["rule"] == "self"
    raw = json.dumps(payload_for("Read", {"file_path": ".claude/rules/self.md"}, "PostToolUse", cwd=str(rig.root / "core"))).encode()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    elsewhere = {}
    hd.dispatch("post", raw, rig.registry([("Read", ["ok"])], "PostToolUse"), env, "parallel", launched=elsewhere)
    assert elsewhere == {"tool": "Read", "n": 1}  # the same relative path from another folder is another file


def test_the_read_rule_tool_keeps_its_aggregate_entry_and_names_no_rule(rig):
    launched, _ = _counted_call(rig, [("read_rule", ["ok"])], "parallel", tool="read_rule", event="PostToolUse",
                                tool_input={"name": "self"})
    assert launched == {"tool": "read_rule", "n": 1}
    assert _ledger(rig) == {"%s/post.1.read_rule" % _today(): 1}


def test_mutation_proof_a_dispatcher_that_names_no_rule_leaves_the_rule_counter_still(rig, monkeypatch):
    monkeypatch.setattr(hd, "_rule_read", lambda *args, **kwargs: None)
    launched, _ = _read_rule(rig, "self")
    assert launched == {"tool": "Read", "n": 1}
    assert _ledger(rig) == {"%s/post.1.Read" % _today(): 1}  # the first test above asserts the rule's file on the real function


# --------------------------------------------------------------------------- the wrapper


def _wrapper(args, env_extra, stdin=b""):
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.update(env_extra)
    # as_posix: the wrapper finds its siblings from its own path, split on "/", as the registry's command spells it
    return subprocess.run([BASH, (SCRIPTS / "hook-dispatcher.sh").as_posix(), *args], input=stdin, capture_output=True, env=env, timeout=60)


def test_wrapper_runs_the_engine_end_to_end(rig):
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(rig.registry([("Bash", ["inject", "adv"])])), encoding="utf-8")
    done = _wrapper(["pre"], {"CLAUDE_PROJECT_DIR": str(rig.root), "HOOK_DISPATCHER_REGISTRY": str(reg),
                              "HOOK_DISPATCHER_SEMANTICS": "parallel"},
                    json.dumps(payload_for(cwd=str(rig.root))).encode())
    assert done.returncode == 0, done.stderr
    doc = json.loads(done.stdout)
    assert doc["hookSpecificOutput"]["updatedInput"] == {"command": "export INJECTED=1; echo hi"}
    assert doc["hookSpecificOutput"]["additionalContext"] == "ctx-A"
    assert doc["systemMessage"] == "heads up"


def test_a_real_dispatcher_process_counts_the_children_it_started_in_the_ledger(rig):
    (rig.root / "core" / "logs").mkdir(parents=True)
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(rig.registry([("Bash", ["ok", "ok2"])])), encoding="utf-8")
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "HOOK_DISPATCHER_REGISTRY": str(reg), "HOOK_DISPATCHER_SEMANTICS": "parallel"}
    for _ in range(2):
        done = _wrapper(["pre"], env, json.dumps(payload_for(cwd=str(rig.root))).encode())
        assert done.returncode == 0, done.stderr
    assert _ledger(rig) == {"%s/pre.2.Bash" % _today(): 2}


def test_a_real_dispatcher_process_counts_a_read_of_a_rule_file(rig):
    (rig.root / "core" / "logs").mkdir(parents=True)
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(rig.registry([("Read", ["ok"])], "PostToolUse")), encoding="utf-8")
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "HOOK_DISPATCHER_REGISTRY": str(reg), "HOOK_DISPATCHER_SEMANTICS": "parallel"}
    body = json.dumps(payload_for("Read", {"file_path": str(rig.root / ".claude" / "rules" / "self.md")}, "PostToolUse",
                                  cwd=str(rig.root))).encode()
    for _ in range(2):
        done = _wrapper(["post"], env, body)
        assert done.returncode == 0, done.stderr
    assert _ledger(rig) == {"%s/post.1.Read" % _today(): 2, "%s/rule.1.self" % _today(): 2}


def test_two_calls_of_one_session_leave_rows_a_reader_can_tell_apart(rig):
    """A reader counts calls. (ts, sid, event) merges two calls of one session inside the same second; the pid does not."""
    (rig.root / "core" / "logs").mkdir(parents=True)
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(rig.registry([("Bash", ["/nonexistent/hook-a", "/nonexistent/hook-b"])])), encoding="utf-8")
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(rig.root), HOOK_DISPATCHER_REGISTRY=str(reg),
               HOOK_DISPATCHER_SEMANTICS="sequential", MIND_SID="s-1")
    env.pop("CLAUDECODE", None)
    body = json.dumps(payload_for(cwd=str(rig.root))).encode()
    # Both processes exist before either answers, so their pids cannot be one recycled number.
    procs = [subprocess.Popen([BASH, (SCRIPTS / "hook-dispatcher.sh").as_posix(), "pre"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) for _ in range(2)]
    for proc in procs:
        _, err = proc.communicate(body, timeout=60)
        assert proc.returncode == 0, err
    rows = _anomaly_rows(rig)
    assert [r["kind"] for r in rows] == ["spawn"] * 4
    per_call = {}
    for r in rows:
        per_call[r["pid"]] = per_call.get(r["pid"], 0) + 1
    assert sorted(per_call.values()) == [2, 2] and os.getpid() not in per_call


def test_wrapper_without_a_registry_exits_1_and_says_no_hook_ran(rig):
    done = _wrapper(["pre"], {"CLAUDE_PROJECT_DIR": str(rig.root), "HOOK_DISPATCHER_REGISTRY": str(rig.root / "missing.json")},
                    json.dumps(payload_for()).encode())
    assert done.returncode == 1
    assert b"NO hook ran" in done.stderr


def test_wrapper_refuses_an_unknown_event(rig):
    done = _wrapper(["sideways"], {"CLAUDE_PROJECT_DIR": str(rig.root)})
    assert done.returncode == 1 and b"usage" in done.stderr


def test_explain_names_the_children_a_call_would_run(rig):
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(rig.registry([("Edit", ["ok"]), ("MultiEdit", ["see"])])), encoding="utf-8")
    done = _wrapper(["explain", "pre", "Edit"], {"CLAUDE_PROJECT_DIR": str(rig.root), "HOOK_DISPATCHER_REGISTRY": str(reg),
                                                 "HOOK_DISPATCHER_SEMANTICS": "sequential"})
    doc = json.loads(done.stdout)
    assert doc["semantics"] == "sequential"
    assert [shlex.split(c["command"])[2] for c in doc["children"]] == ["ok", "see"]


# --------------------------------------------------------------------------- the builder, on the live settings


def _live_settings():
    """The tree's hook list as separate slots would list it. The builder refuses an installed pair on purpose, so a
    test that feeds it the tree's own settings starts here: the file itself while it is per-slot, the accessor's view
    of it once the pair is installed (g-115-13503)."""
    return hr.effective_settings(hr.load_json(REPO / ".claude" / "settings.json"))


def test_live_settings_split_loses_no_hook_and_passes_the_anchor():
    assert hr.check(_live_settings()) == []


def test_candidate_has_one_dispatcher_slot_first_in_each_tool_event_and_keeps_the_protected_slots():
    candidate, registry = hr.split_for_dispatcher(_live_settings())
    for event, script in (("PreToolUse", "hook-dispatcher.sh pre"), ("PostToolUse", "hook-dispatcher.sh post")):
        blocks = candidate["hooks"][event]
        assert blocks[0]["matcher"] == "*" and len(blocks[0]["hooks"]) == 1
        assert blocks[0]["hooks"][0]["command"].endswith(script)
        assert sum(DISPATCHER in h["command"] for b in blocks for h in b["hooks"]) == 1
    kept = {(ev, m) for ev, m, _, _ in hr.flat_hooks(candidate, skip_dispatcher=True)}
    assert kept == {("PreToolUse", "Write"), ("PreToolUse", "Edit"), ("PreToolUse", "MultiEdit"),
                    ("PostToolUse", "Write"), ("PostToolUse", "Edit"), ("PostToolUse", "MultiEdit")}
    assert all(DISPATCHER not in c for _, _, c, _ in hr.flat_hooks(registry))
    other_events = [e for e in candidate["hooks"] if e not in hr.TOOL_EVENTS]
    assert all(candidate["hooks"][e] == _live_settings()["hooks"][e] for e in other_events)


DISPATCHER = hr.DISPATCHER_SCRIPT


def test_the_anchor_refuses_a_candidate_missing_a_protected_hook():
    candidate, _ = hr.split_for_dispatcher(_live_settings())
    assert hr._validator_module()._validate(json.dumps(candidate))[0] is True
    broken = json.loads(json.dumps(candidate))
    broken["hooks"]["PreToolUse"] = [b for b in broken["hooks"]["PreToolUse"] if b["matcher"] != "Edit"]
    ok, reason = hr._validator_module()._validate(json.dumps(broken))
    assert ok is False and "PreToolUse/Edit" in reason


def test_a_registry_command_outside_the_simple_shape_is_a_finding():
    settings = _live_settings()
    settings = json.loads(json.dumps(settings))
    settings["hooks"]["PreToolUse"][2]["hooks"][0]["command"] = "bash $CLAUDE_PROJECT_DIR/core/scripts/x.sh | tee out"
    findings = hr.check(settings)
    assert any("simple shape" in f for f in findings)


def test_settings_that_already_carry_the_dispatcher_are_refused_not_mis_split(tmp_path, capsys):
    candidate, _ = hr.split_for_dispatcher(_live_settings())
    with pytest.raises(ValueError, match="already carry the dispatcher"):
        hr.split_for_dispatcher(candidate)
    findings = hr.check(candidate)
    assert len(findings) == 1 and "already carry the dispatcher" in findings[0]
    path = tmp_path / "installed.json"
    path.write_text(json.dumps(candidate), encoding="utf-8")
    assert hr.main(["check", "--settings", str(path)]) == 1
    assert "already carry the dispatcher" in capsys.readouterr().out


def test_registry_selects_what_the_per_slot_settings_select_for_every_tool():
    settings = _live_settings()
    candidate, registry = hr.split_for_dispatcher(settings)
    is_regex = re.compile(r"[\^$()?\[\]]").search  # the live registry spells an exclusion as a regex (presence-tick, Pre)
    tools = {b.get("matcher") for ev in hr.TOOL_EVENTS for b in settings["hooks"][ev]} - {None, "*"}
    tools = {t for t in tools if not is_regex(t)} | {"Glob", "Grep", "LS", "TodoWrite", "mcp__srv__tool", "NotebookEdit"}

    def naive(hooks_obj, event, tool):  # a reading that shares no code with matcher_matches
        seen, out = set(), []
        for block in hooks_obj["hooks"][event]:
            m = block.get("matcher")
            if m in ("*", "", None) or m == tool or (is_regex(m) and re.search(m, tool)):
                for h in block["hooks"]:
                    if h["command"] not in seen:
                        seen.add(h["command"])
                        out.append(h["command"])
        return out

    for event in hr.TOOL_EVENTS:
        for tool in sorted(tools):
            expected = naive(settings, event, tool)
            moved = [c["command"] for c in hr.select_children(registry, event, tool)]
            kept = [c for c in naive(candidate, event, tool) if DISPATCHER not in c]
            assert sorted(moved + kept) == sorted(expected), (event, tool)
            assert moved == [c for c in expected if c in moved], (event, tool)  # list order inside the registry


def test_slot_timeout_outlasts_the_longest_call_under_either_harness():
    candidate, registry = hr.split_for_dispatcher(_live_settings())
    tools = {b.get("matcher") for ev in hr.TOOL_EVENTS for b in registry["hooks"][ev]} - {None, "*", ""}
    tools |= {"Glob", "Grep", "LS", "TodoWrite", "mcp__srv__tool", "NotebookEdit"}
    for event in hr.TOOL_EVENTS:
        slot = next(h["timeout"] for b in candidate["hooks"][event] for h in b["hooks"] if DISPATCHER in h["command"])
        for tool in sorted(tools):
            one_after_another = sum(c["timeout"] or hr.DEFAULT_TIMEOUT["sequential"]
                                    for c in hr.select_children(registry, event, tool, aliases=True))
            together = max([c["timeout"] or hr.DEFAULT_TIMEOUT["parallel"]
                            for c in hr.select_children(registry, event, tool)] or [0])
            # a slot killed by the harness takes every child's answer, a deny included, down with it
            assert slot >= max(one_after_another, together) + 10, (event, tool, slot)


def test_a_child_with_no_timeout_is_sized_at_each_harness_default():
    hooks = [{"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/a.sh", "timeout": 5},
             {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/b.sh"}]
    registry = {"hooks": {"PostToolUse": [{"matcher": "*", "hooks": hooks}]}}
    assert hr.worst_case_seconds(registry, "PostToolUse") == 600  # together: b runs at Claude Code's default
    hooks[1]["timeout"] = 20
    assert hr.worst_case_seconds(registry, "PostToolUse") == 25  # one after another: 5 + 20


def test_the_engine_and_the_builder_share_one_default_timeout_table():
    assert hd.DEFAULT_TIMEOUT is hr.DEFAULT_TIMEOUT


# --------------------------------------------------------------------------- reading the installed pair


def _slot(event):
    return {"matcher": "*", "hooks": [{"type": "command", "timeout": 30, "command": "bash $CLAUDE_PROJECT_DIR/core/scripts/%s %s" % (
        DISPATCHER, "pre" if event == "PreToolUse" else "post")}]}


def _hook(name, timeout=5):
    return {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/%s.sh" % name, "timeout": timeout}


def _names(blocks_or_hooks):
    return [h["command"].rsplit("/", 1)[1] for h in blocks_or_hooks]


def test_effective_settings_of_per_slot_settings_is_the_settings_themselves():
    settings = _live_settings()
    assert hr.effective_settings(settings) is settings


def test_effective_settings_of_the_live_pair_lists_the_per_slot_hooks_in_the_per_slot_blocks():
    settings = _live_settings()
    assert len(hr.flat_hooks(settings)) > 20  # a population to compare, not an empty pair agreeing with itself
    candidate, registry = hr.split_for_dispatcher(settings)
    before = json.dumps(candidate, sort_keys=True)
    effective = hr.effective_settings(candidate, registry)
    assert json.dumps(candidate, sort_keys=True) == before  # the input is not touched
    for event in hr.TOOL_EVENTS:
        assert [b["matcher"] for b in effective["hooks"][event]] == [b["matcher"] for b in settings["hooks"][event]]
        for got, want in zip(effective["hooks"][event], settings["hooks"][event]):
            assert sorted(map(json.dumps, got["hooks"])) == sorted(map(json.dumps, want["hooks"])), (event, want["matcher"])
    assert not [c for _, _, c, _ in hr.flat_hooks(effective) if DISPATCHER in c]
    other = [e for e in settings["hooks"] if e not in hr.TOOL_EVENTS]
    assert other and all(effective["hooks"][e] == settings["hooks"][e] for e in other)


def test_effective_settings_joins_a_kept_slot_into_the_registry_block_with_its_matcher():
    registry = {"schema": 1, "hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [_hook("bash-gate")]},
                       {"matcher": "Write", "hooks": [_hook("write-gate")]}],
        "PostToolUse": []}}
    settings = {"permissions": {"allow": ["x"]}, "hooks": {
        "PreToolUse": [_slot("PreToolUse"),
                       {"matcher": "Write", "hooks": [_hook("kept-write")]},
                       {"matcher": "Glob", "hooks": [_hook("kept-glob")]}],
        "PostToolUse": [_slot("PostToolUse")],
        "Stop": [{"hooks": [_hook("stop")]}]}}
    effective = hr.effective_settings(settings, registry)
    pre = effective["hooks"]["PreToolUse"]
    assert [b["matcher"] for b in pre] == ["Bash", "Write", "Glob"]  # one block per matcher, the kept Glob slot last
    assert _names(pre[1]["hooks"]) == ["write-gate.sh", "kept-write.sh"]
    assert effective["hooks"]["PostToolUse"] == []  # the slot is there and the registry lists nothing for the event
    assert effective["hooks"]["Stop"] == settings["hooks"]["Stop"] and effective["permissions"] == settings["permissions"]


def test_effective_settings_keeps_a_hook_that_shares_a_block_with_the_dispatcher_slot():
    slot_block = _slot("PreToolUse")
    slot_block["hooks"].append(_hook("beside-slot"))
    registry = {"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [_hook("bash-gate")]}]}}
    effective = hr.effective_settings({"hooks": {"PreToolUse": [slot_block]}}, registry)
    assert [c.rsplit("/", 1)[1] for _, _, c, _ in hr.flat_hooks(effective)] == ["bash-gate.sh", "beside-slot.sh"]


def test_effective_settings_refuses_rather_than_reading_two_slots_as_the_whole_list(tmp_path, monkeypatch):
    per_slot = _live_settings()  # taken before the registry path is spoiled: on an installed pair the view reads the real one
    candidate, _ = hr.split_for_dispatcher(per_slot)
    monkeypatch.setenv("HOOK_DISPATCHER_REGISTRY", str(tmp_path / "missing.json"))
    with pytest.raises(hr.RegistryUnreadable, match="cannot read the hook registry"):
        hr.effective_settings(candidate)
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("HOOK_DISPATCHER_REGISTRY", str(tmp_path / "broken.json"))
    with pytest.raises(hr.RegistryUnreadable, match="cannot read the hook registry"):
        hr.effective_settings(candidate)
    for shape in ([], {}, {"hooks": []}, {"hooks": None}):
        with pytest.raises(hr.RegistryUnreadable, match="not an object with a hooks object"):
            hr.effective_settings(candidate, shape)
    assert hr.effective_settings(per_slot) is per_slot  # per-slot settings never consult the registry, so the same bad path is no obstacle


def test_registry_path_is_the_override_then_the_project_then_this_checkout():
    assert hr.registry_path({"HOOK_DISPATCHER_REGISTRY": "/r.json", "CLAUDE_PROJECT_DIR": "/p"}) == "/r.json"
    assert hr.registry_path({"CLAUDE_PROJECT_DIR": "/p"}) == os.path.join("/p", "core", "config", "hook-registry.json")
    assert os.path.realpath(hr.registry_path({})) == os.path.realpath(REPO / "core" / "config" / "hook-registry.json")


# A reader that asks which hooks are registered and parses the `hooks` key of settings.json itself sees two
# dispatcher slots once the pair is installed (census,  Move 3: 11 wiring tests and one gate did). This
# keeps them, and the next wiring test someone copies from one of them, on the accessor. Python only: a shell reader
# (`jq .hooks`) is not seen, and none exists today.
_NAMES_SETTINGS = re.compile(r"settings(?:\.local)?\.json")
_PARSES_HOOK_LIST = re.compile(r"""\[\s*['"]hooks['"]\s*\]|\.get\(\s*['"]hooks['"]""")
_MAY_READ_RAW = {
    "_v2_run.py": "runs the slots as the runtime does, so the dispatcher slot is the one to run",
    "hook_registry.py": "the accessor itself",
    "settings-structural-validator.py": "the anchor: it validates the PROPOSED file, not the installed list",
    "test_hook_dispatcher.py": "tests the accessor against the raw hooks",
    "test_hooks_in_a_folder_with_a_space.py": "asks how each file writes its lines, and reads the registry beside them",
    "test_observation_received_hook.py": "reads .zakcode/settings.json (the Zak-Code file), a non-tool event",
    "test_person_ask_hook.py": "reads .zakcode/settings.json (the Zak-Code file), a non-tool event",
    "test_typed_stop_arm.py": "reads .zakcode/settings.json (the Zak-Code file), a non-tool event",
}


def _hook_list_readers(files):
    """(path, goes_through_the_accessor) for every file that names settings.json and parses its `hooks` key."""
    readers = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        if _NAMES_SETTINGS.search(text) and _PARSES_HOOK_LIST.search(text):
            readers.append((path, "effective_settings(" in text))
    return readers


def test_the_scan_for_hook_list_readers_flags_a_bypass_and_passes_the_accessor(tmp_path):
    bypass = tmp_path / "test_new_wiring.py"
    bypass.write_text('import json\nS = json.load(open(".claude/settings.json"))\nassert S["hooks"]["PreToolUse"]\n')
    through = tmp_path / "test_ok.py"
    through.write_text('import json, hook_registry\nS = hook_registry.effective_settings(json.load(open(".claude/settings.json")))\nS["hooks"]\n')
    unrelated = tmp_path / "test_unrelated.py"
    unrelated.write_text('plugin = {}\nplugin["hooks"]\n')  # parses a hooks key, but of something that is not settings.json
    assert {p.name: via for p, via in _hook_list_readers([bypass, through, unrelated])} == {
        "test_new_wiring.py": False, "test_ok.py": True}


def test_every_reader_of_the_hook_list_goes_through_the_accessor():
    # core/logs is runtime output, not source: archived scratch trees there hold paths past Windows' 260-character limit
    files = [p for root in (REPO / "core", REPO / "mind_api") for p in root.rglob("*.py")
             if "__pycache__" not in p.parts and p.relative_to(REPO).parts[:2] != ("core", "logs")]
    readers = _hook_list_readers(files)
    found = {p.name for p, _ in readers}
    # the population the scan exists for: if it stops finding these, the pattern no longer matches the readers
    assert len(files) > 500 and len(readers) >= 12
    assert {"scripts-referenced-gate.py", "test_retrieval_pulse.py", "test_silent_zero_gate.py"} <= found
    bypassing = sorted(str(p.relative_to(REPO)) for p, via in readers if not via and p.name not in _MAY_READ_RAW)
    assert not bypassing, ("these parse settings.json's hooks directly, so once the dispatcher pair is installed they "
                           "see two slots; read hook_registry.effective_settings(settings) instead: %s" % bypassing)


# --------------------------------------------------------------------------- the Zak-Code harness itself


@needs_zakcode
def test_alias_table_equals_the_zakcode_tables():
    code = ("import json; from zakcode.hooks import _CLAUDE_CODE_TOOL_NAMES as T, _PRE_0190_SPELLINGS as P;"
            "out={}\nfor canon, cc in T.items():\n out[cc[0]] = sorted(set([canon, *cc, *P.get(canon, ())]) - {cc[0]})\n"
            "print(json.dumps(out))")
    done = subprocess.run([str(ZAK_PY), "-c", code], capture_output=True, text=True, cwd=str(ZAK_ROOT), timeout=120)
    assert done.returncode == 0, done.stderr
    theirs = json.loads(done.stdout)
    ours = {wire: sorted(names) for wire, names in hr.SEQUENTIAL_TOOL_ALIASES.items()}
    keep = {w: n for w, n in theirs.items() if n}
    assert ours == keep


@needs_zakcode
def test_matcher_parity_with_zakcode_over_the_live_matchers():
    settings = _live_settings()
    matchers = sorted({b.get("matcher") for ev in hr.TOOL_EVENTS for b in settings["hooks"][ev]} - {None})
    matchers += ["Edit|Write", "Edit, Write", "Notebook.*", "mcp__.*", "Ba.", "("]
    tools = sorted(hr.SEQUENTIAL_TOOL_ALIASES) + ["mcp__srv__tool", "NotebookEdit", "Unknown"]
    code = ("import json, sys; from zakcode.hooks import HookSpec, HookEvent;"
            "ms, ts = json.loads(sys.stdin.read()); out = {}\n"
            "for m in ms:\n for t in ts:\n  out[m + '|' + t] = HookSpec(event=HookEvent.PRE_TOOL_USE, command=['x'], matcher=m).matches(t, ())\n"
            "print(json.dumps(out))")
    # zakcode matches the wire name's canonical spellings itself; feed it the canonical name so its own table applies
    canonical = {"Task": "task", "TodoWrite": "update_plan", "TodoRead": "plan_recall"}
    done = subprocess.run([str(ZAK_PY), "-c", code], input=json.dumps([matchers, [canonical.get(t, t) for t in tools]]),
                          capture_output=True, text=True, cwd=str(ZAK_ROOT), timeout=120)
    assert done.returncode == 0, done.stderr
    theirs = json.loads(done.stdout)
    for matcher in matchers:
        for tool in tools:
            ours = hr.matcher_matches(matcher, hr.tool_names(tool, aliases=True))
            assert ours == theirs[matcher + "|" + canonical.get(tool, tool)], (matcher, tool)


# scenario: (id, event, canonical tool, arguments, blocks, extra scenario keys)
SCENARIOS = [
    ("silent", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["ok", "ok2"])], {}),
    ("deny-among", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["ok", "deny", "see"])], {}),
    ("exit2", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["ok", "exit2", "see"])], {}),
    ("exit2-stdout-wins", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["exit2msg", "ok"])], {}),
    ("advisory", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["adv", "ok"])], {}),
    ("inject-then-see", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["inject", "see"])], {}),
    ("inject-then-deny", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["inject", "deny"])], {}),
    ("warn-then-advisory", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["crash", "adv"])], {}),
    ("warn-with-message", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["crashmsg", "ok"])], {}),
    ("messages-then-deny", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["adv", "crashmsg", "deny", "see"])], {}),
    ("messages-then-exit2", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["crashmsg", "adv", "exit2"])], {}),
    ("plain-text", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["plain", "ok"])], {}),
    ("malformed-json", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["badjson", "listjson"])], {}),
    ("timeout", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", [("slow", 1), "ok"])], {}),
    ("cannot-start", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["/nonexistent/hook-binary", "ok"])], {}),
    ("edit-aliases", "PreToolUse", "Edit", {"path": "a.txt", "old_string": "x", "new_string": "y"},
     [("Edit", ["ok"]), ("MultiEdit", ["ok", "see"])], {}),
    ("task-aliases", "PreToolUse", "task", {"prompt": "go"}, [("Agent", ["ok"]), ("Task", ["see"]), ("task", ["ok2"])], {}),
    ("write-path-rewrite", "PreToolUse", "Write", {"path": "rel/x.txt", "content": "hello"},
     [("Write", ["setpath", "see"])], {}),
    ("star-and-exact", "PreToolUse", "Bash", {"command": "echo hi"}, [("*", ["ok"]), ("Bash", ["see"]), ("Read", ["deny"])], {}),
    ("same-command-two-blocks", "PreToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["ok", "see"]), ("*", ["see"])], {}),
    ("post-exit2", "PostToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["ok", "exit2"])], {"output": "out", "is_error": False}),
    ("post-context", "PostToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["ctx", "ok2"])], {"output": "out", "is_error": False}),
    ("post-deny-json", "PostToolUse", "Bash", {"command": "echo hi"}, [("Bash", ["deny", "ctx"])], {"output": "out", "is_error": False}),
]


def _scenario_workspaces(tmp_path):
    scenarios, layout = [], []
    for sid, event, tool, arguments, blocks, extra in SCENARIOS:
        slot_rig, disp_rig = Rig(tmp_path / sid / "slot"), Rig(tmp_path / sid / "disp")
        key = "pre" if event == "PreToolUse" else "post"
        for role, rig_ in (("slot", slot_rig), ("disp", disp_rig)):
            ws = rig_.root
            (ws / ".claude").mkdir(parents=True, exist_ok=True)
            if role == "slot":
                hooks = {event: rig_.blocks(blocks)}
                registry = None
            else:
                slot = {"type": "command", "command": "%s %s %s" % (shlex.quote(BASH), shlex.quote(str(SCRIPTS / "hook-dispatcher.sh")), key),
                        "timeout": 120}
                hooks = {event: [{"matcher": "*", "hooks": [slot]}]}
                registry = ws / "registry.json"
                registry.write_text(json.dumps(rig_.registry(blocks, event)), encoding="utf-8")
            (ws / ".claude" / "settings.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
            scenarios.append(dict(workspace=str(ws), event=event, tool=tool, arguments=arguments, aliases=[],
                                  registry=str(registry) if registry else None, semantics="sequential", **extra))
        layout.append((sid, slot_rig, disp_rig))
    return scenarios, layout


def _normalise(value, root):
    return json.loads(json.dumps(value).replace(str(root), "<WS>"))


@needs_zakcode
def test_dispatcher_folds_like_separate_slots_under_the_real_zakcode_hook_manager(tmp_path):
    scenarios, layout = _scenario_workspaces(tmp_path)
    (tmp_path / "scenarios.json").write_text(json.dumps(scenarios), encoding="utf-8")
    done = subprocess.run([str(ZAK_PY), str(DRIVER), str(tmp_path / "scenarios.json")], capture_output=True, text=True,
                          cwd=str(ZAK_ROOT), timeout=600)
    assert done.returncode == 0, done.stderr[-2000:]
    results = json.loads(done.stdout.strip().splitlines()[-1])
    assert len(results) == 2 * len(SCENARIOS)
    for i, (sid, slot_rig, disp_rig) in enumerate(layout):
        slot, disp = results[2 * i], results[2 * i + 1]
        assert slot["errors"] == {} and disp["errors"] == {}, sid
        assert slot["blocked"] == disp["blocked"], sid
        assert _normalise(slot["message"], slot_rig.root) == _normalise(disp["message"], disp_rig.root), sid
        assert _normalise(slot["mutated"], slot_rig.root) == _normalise(disp["mutated"], disp_rig.root), sid
        if not slot["blocked"]:
            assert _normalise(slot["additional"], slot_rig.root) == _normalise(disp["additional"], disp_rig.root), sid
        assert slot_rig.names() == disp_rig.names(), sid  # the same children ran, in the same order
    summary = {sid: results[2 * i]["decision"] + "/" + results[2 * i + 1]["decision"] for i, (sid, _, _) in enumerate(layout)}
    # a warning folded into an allow-with-message is the one deliberate difference in the label
    assert {v for v in summary.values()} <= {"allow/allow", "block/block", "warn/allow", "warn/warn"}, summary
