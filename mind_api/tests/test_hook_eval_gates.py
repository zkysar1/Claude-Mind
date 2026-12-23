"""The daemon answers each served gate as the gate's own script does ().

hooks_eval serves the PreToolUse gates in _GATE_HOOKS, whose verdict is a function of the call alone. For each,
one payload goes to the script (python3 <gate>.py, the payload on stdin) and to POST /v1/hooks/eval, and the exit
code and both streams must match byte for byte. Refusals and advisories are asserted non-empty, so two empty
answers cannot match by accident. core/scripts/tests/test_hook_gate_evaluate_equivalence.py pins each script
against its .sh wrapper, which is the path a hook takes today.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CORE_SCRIPTS = REPO / "core" / "scripts"
for _p in (CORE_SCRIPTS, CORE_SCRIPTS / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never bare "bash")
from mind_api.src.endpoints import hooks_eval as he  # noqa: E402
from test_embedded_block_predicate import BRAVO  # noqa: E402
from test_hook_gate_evaluate_equivalence import MARK, RULE, SCRIPT, SKILL, TERM, _file_call  # noqa: E402
from test_silent_zero_gate import FOUNDING, SHAPE_FOUNDING  # noqa: E402

AGENT = "alpha"
SID = "sid-hook-eval-gates-0001"

PROOF = ("cp core/scripts/x.py /tmp/x.py && python3 -m pytest core/scripts/tests "
         "&& cp /tmp/x.py core/scripts/x.py")
BAD_GRADLE = "./gradlew test --tests 'MyPackage.MyTest'"
MASKED = 'make build > log 2>&1; echo "EXIT=$?"'


def _bash(command, **tool_input):
    return {"tool_name": "Bash", "tool_input": dict(command=command, **tool_input)}


# (gate, what the script answers, PreToolUse payload)
CASES = [
    pytest.param("silent-zero-gate", "deny", _bash(FOUNDING), id="zero-coerced"),
    pytest.param("silent-zero-gate", "deny", _bash(SHAPE_FOUNDING), id="zero-shape-filter"),
    pytest.param("silent-zero-gate", "silent", _bash("ls"), id="zero-plain"),
    pytest.param("gradle-tests-gate", "deny", _bash(BAD_GRADLE), id="gradle-uppercase-package"),
    pytest.param("gradle-tests-gate", "silent", _bash("./gradlew test --tests 'MyTest'"), id="gradle-simple-name"),
    pytest.param("embedded-block-extraction-gate", "advise", _bash(BRAVO), id="block-hand-roll"),
    pytest.param("embedded-block-extraction-gate", "silent", _bash("sed -n '1,9p' notes.txt"), id="block-plain-read"),
    pytest.param("mutation-proof-hand-roll-gate", "advise", _bash(PROOF), id="proof-copy-pair"),
    pytest.param("mutation-proof-hand-roll-gate", "silent", _bash("cp a.conf a.conf.bak"), id="proof-backup-only"),
    pytest.param("trailing-echo-exit-gate", "advise", _bash(MASKED, run_in_background=True), id="echo-masked"),
    pytest.param("trailing-echo-exit-gate", "silent", _bash(MASKED), id="echo-foreground"),
    # the gates that also read the file the call names (class A, plan section 64); paths are absolute
    pytest.param("rule-vs-convention-gate", "deny", _file_call("Write", RULE, f"Restart the {TERM} first.\n")(None),
                 id="rule-term"),
    pytest.param("rule-vs-convention-gate", "silent", _file_call("Write", RULE, "Restart the service first.\n")(None),
                 id="rule-clean"),
    pytest.param("marker-placement-gate", "deny", _file_call("Write", SKILL, MARK + "text\n")(None),
                 id="marker-skill"),
    pytest.param("marker-placement-gate", "silent", _file_call("Write", SCRIPT, "x = 1\n")(None), id="marker-none"),
]

TREE_INDEX = "{}/knowledge/tree/_tree.yaml"


def _tree_write(tmp_path, text):
    return {"tool_name": "Write", "tool_input": {"file_path": TREE_INDEX.format(tmp_path.as_posix()), "content": text}}

ODD_PAYLOADS = {
    "other-tool": {"tool_name": "Read", "tool_input": {"file_path": "/x"}},
    "no-input": {"tool_name": "Bash", "tool_input": None},
    "int-command": {"tool_name": "Bash", "tool_input": {"command": 5}},
    "empty-command": {"tool_name": "Bash", "tool_input": {"command": ""}},
}


def _post(port: int, hook_id: str, payload: dict, event: str = "PreToolUse"):
    env = {"v": 1, "agent": AGENT, "sid": SID, "cwd": "/work/repo", "event": event, "hook_id": hook_id,
           "payload": dict(payload, hook_event_name=event, session_id=SID)}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/hooks/eval",
                                 data=json.dumps(env).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _script(gate: str, payload: dict):
    body = json.dumps(dict(payload, hook_event_name="PreToolUse", session_id=SID))
    proc = subprocess.run([sys.executable, str(CORE_SCRIPTS / f"{gate}.py")], input=body, capture_output=True,
                          text=True, cwd=str(REPO), env=dict(os.environ, PROJECT_ROOT=str(REPO)), timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def _verdict(stdout: str) -> str:
    if not stdout:
        return "silent"
    decision = json.loads(stdout)["hookSpecificOutput"]["permissionDecision"]
    return "deny" if decision == "deny" else "advise"


@pytest.mark.parametrize("gate, expected, payload", CASES)
def test_the_daemon_answers_as_the_script_does(running_daemon, gate, expected, payload):
    _, port = running_daemon
    code, out, err = _script(gate, payload)
    assert _verdict(out) == expected, (out + err)[:400]
    status, doc = _post(port, gate, payload)
    assert status == 200, doc
    assert (doc["exit_code"], doc["stdout"], doc["stderr"]) == (code, out, err)
    assert doc["decision"] == ("deny" if expected == "deny" else "pass")


@pytest.mark.parametrize("text, expected", [("nodes:\n  a: [\n", "deny"), ("nodes: {}\n", "silent")],
                         ids=["unparseable-index", "clean-index"])
def test_the_tree_index_gate_answers_as_the_script_does(running_daemon, tmp_path, text, expected):
    _, port = running_daemon
    payload = _tree_write(tmp_path, text)
    code, out, err = _script("tree-yaml-validate-gate", payload)
    assert _verdict(out) == expected, (out + err)[:400]
    status, doc = _post(port, "tree-yaml-validate-gate", payload)
    assert status == 200, doc
    assert (doc["exit_code"], doc["stdout"], doc["stderr"]) == (code, out, err)


@pytest.mark.parametrize("gate", he._FILE_GATES)
@pytest.mark.parametrize("file_path", ["relative/notes.md", "./x.py", 5, ["a"]], ids=["relative", "dot", "int", "list"])
def test_a_file_gate_declines_a_path_that_is_not_absolute(running_daemon, gate, file_path):
    _, port = running_daemon
    status, doc = _post(port, gate, {"tool_name": "Write", "tool_input": {"file_path": file_path, "content": "x"}})
    assert status == 409 and doc["error"] == "needs_local_body", (status, doc)


@pytest.mark.parametrize("gate", he._GATE_HOOKS)
def test_odd_payloads_answer_alike(running_daemon, gate):
    _, port = running_daemon
    for name, payload in ODD_PAYLOADS.items():
        status, doc = _post(port, gate, payload)
        assert status == 200, (name, doc)
        assert (doc["exit_code"], doc["stdout"], doc["stderr"]) == _script(gate, payload), name


@pytest.mark.parametrize("evaluate", [
    lambda payload, env: None,                                  # could not judge
    lambda payload, env: (_ for _ in ()).throw(RuntimeError("boom")),
    lambda payload, env: sys.exit(0),                           # a gate exits when an import fails
    lambda payload, env: (env.get("PATH"), he.PASS)[1],        # reads the caller's environment, then would pass
    lambda payload, env: (env["PATH"], he.PASS)[1],
    lambda payload, env: ("PATH" in env, he.PASS)[1],
    lambda payload, env: (dict(env), he.PASS)[1],
    lambda payload, env: (env or os.environ, he.PASS)[1],
], ids=["none", "raises", "exits", "env-get", "env-index", "env-contains", "env-copy", "env-truth"])
def test_a_call_the_daemon_cannot_judge_goes_back_to_the_script(running_daemon, monkeypatch, evaluate):
    _, port = running_daemon
    payload = _bash(BAD_GRADLE)
    status, doc = _post(port, "gradle-tests-gate", payload)
    assert status == 200 and doc["decision"] == "deny", "control: the real gate is served"
    monkeypatch.setitem(he._gate_evaluators, "gradle-tests-gate", evaluate)
    status, doc = _post(port, "gradle-tests-gate", payload)
    assert status == 409 and doc["error"] == "needs_local_body", doc


def test_a_gate_whose_module_does_not_load_is_declined():
    assert he._gate_pre_tool("no-such-gate")(None, {"payload": _bash("ls")}) is None


@pytest.mark.parametrize("gate", he._GATE_HOOKS)
def test_a_served_gate_is_served_for_pre_tool_use_only(running_daemon, gate):
    _, port = running_daemon
    assert (gate, "PreToolUse") in he.HOOKS and (gate, "PostToolUse") not in he.HOOKS
    status, doc = _post(port, gate, _bash("ls"), event="PostToolUse")
    assert status == 404 and doc["error"] == "hook_not_served", doc


def test_the_restart_list_names_every_file_a_served_gate_is_loaded_from():
    """The import-surface pin cannot see a by-path load, so this does: a commit that touches one of these files
    must recycle the daemon (mind-api-code-changed.sh)."""
    proc = subprocess.run(bash_cmd(str(CORE_SCRIPTS / "mind-api-code-changed.sh"), "--print-pathspec"),
                          capture_output=True, text=True, cwd=str(REPO), timeout=60)
    assert proc.returncode == 0, proc.stderr
    listed = set(proc.stdout.split())
    wanted = {f"core/scripts/{name}.py" for name in he._GATE_HOOKS + ("hook_helpers",)}
    assert wanted <= listed, sorted(wanted - listed)


# the gate that reads PROJECT_ROOT from its environment and nothing else (hooks_eval._ROOT_ENV_GATES): the daemon hands it its own
# project root for a file under that root, so a call about a file under agents/<agent>/session/ is judged on the same manifest and
# agent-mode file the script reads
SESSIONW = "session-manifest-write-gate-hook"


def _write(file_path):
    return {"tool_name": "Write", "tool_input": {"file_path": file_path, "content": "x"}}


@pytest.mark.parametrize("rel", ["core/scripts/zz-not-a-session-file.py", "agents/alpha/session/zz-unregistered-file.txt",
                                 "agents/alpha/session/agent-state"],
                         ids=["out-of-scope", "unregistered-session-file", "registered-session-file"])
def test_the_manifest_gate_answers_as_the_script_does(running_daemon, rel):
    root, port = running_daemon
    payload = _write(str(root / rel))
    code, out, err = _script(SESSIONW, payload)
    status, doc = _post(port, SESSIONW, payload)
    assert status == 200, doc
    assert (doc["exit_code"], doc["stdout"], doc["stderr"]) == (code, out, err)


@pytest.mark.parametrize("file_path", ["/elsewhere-checkout/agents/alpha/session/zz.txt", "/elsewhere-checkout/x.py"],
                         ids=["session-file", "plain"])
def test_the_manifest_gate_declines_a_file_outside_the_daemons_project_root(running_daemon, file_path):
    _, port = running_daemon
    status, doc = _post(port, SESSIONW, _write(file_path))
    assert status == 409 and doc["error"] == "needs_local_body", (status, doc)


def test_the_root_env_answers_project_root_and_nothing_else():
    env = he._ProjectRootEnv("/r")
    assert env.get("PROJECT_ROOT", "") == "/r" and env["PROJECT_ROOT"] == "/r"
    for read in (lambda: env.get("MIND_AGENT"), lambda: env["PATH"], lambda: "PATH" in env, lambda: dict(env)):
        with pytest.raises(he._NeedsCallerEnv):
            read()


# the gate that also reads MIND_AGENT (hooks_eval._BASH_PATH_GATES): a write target outside the daemon's root is declined,
# because its verdict reads the temp dir of the process that runs the hook
BASHPATH = "bash-path-resolution-hook"


@pytest.mark.parametrize("command", ["ls -la", "echo hi", "mkdir -p notes/today", "cp a.txt b.txt", "sed -n '1,3p' a.txt",
                                     "cp a.txt $HOME/zz", "rm old.txt", "mv a.txt b.txt", "git mv a.txt b.txt"],
                         ids=["no-verb", "echo", "relative-mkdir", "relative-cp", "sed-read", "variable-target-unseen",
                              "rm-source", "mv-source", "git-mv-source"])
def test_the_bash_path_gate_answers_as_the_script_does(running_daemon, command):
    _, port = running_daemon
    payload = _bash(command)
    code, out, err = _script(BASHPATH, payload)
    status, doc = _post(port, BASHPATH, payload)
    assert status == 200, doc
    assert (doc["exit_code"], doc["stdout"], doc["stderr"]) == (code, out, err)


@pytest.mark.parametrize("command", [
    "mkdir -p /elsewhere/x", "touch /tmp/zz-bash-path-gate", "echo hi > /var/tmp/zz", "touch ~/zz",
    "tee /elsewhere/log < a.txt"],
    ids=["absolute-outside", "tmp", "redirect-var-tmp", "tilde", "tee-outside"])
def test_the_bash_path_gate_declines_a_target_that_leaves_the_root(running_daemon, command):
    _, port = running_daemon
    status, doc = _post(port, BASHPATH, _bash(command))
    assert status == 409 and doc["error"] == "needs_local_body", (status, doc)


def test_the_bash_path_gate_judges_a_target_under_the_root_here(running_daemon):
    root, port = running_daemon
    status, doc = _post(port, BASHPATH, _bash(f"touch {root}/zz-under-root.txt"))
    assert status == 200, doc


# the gate that reads the bound agent's state files (hooks_eval._STATE_GATES): a call whose file is relative or not under the
# daemon's project root, or whose content carries the override token, goes back to the script
RECOVERY_GATE = "post-recovery-edit-gate"


@pytest.mark.parametrize("payload", [_bash("ls"), {"tool_name": "Read", "tool_input": {"file_path": "/x"}},
                                     {"tool_name": "Write", "tool_input": {"file_path": "/zz-not-in-scope/notes.md", "content": "x"}}],
                         ids=["bash", "read", "not-a-framework-path"])
def test_the_recovery_gate_answers_as_the_script_does(running_daemon, payload):
    root, port = running_daemon
    if payload["tool_name"] == "Write":
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(root / "zz-not-in-scope" / "notes.md"), "content": "x"}}
    code, out, err = _script(RECOVERY_GATE, payload)
    status, doc = _post(port, RECOVERY_GATE, payload)
    assert status == 200, doc
    assert (doc["exit_code"], doc["stdout"], doc["stderr"]) == (code, out, err)


@pytest.mark.parametrize("tool_input", [
    {"file_path": "core/scripts/x.py", "content": "x"}, {"file_path": "/elsewhere-checkout/core/scripts/x.py", "content": "x"},
    {"file_path": "{root}/core/scripts/x.py", "content": 'x POST_RECOVERY_EDIT_OVERRIDE="why"'},
    {"file_path": "{root}/core/scripts/x.py", "new_string": 'POST_RECOVERY_EDIT_OVERRIDE="why"'}],
    ids=["relative", "outside-root", "override-in-content", "override-in-edit"])
def test_the_recovery_gate_declines_what_only_the_script_may_judge(running_daemon, tool_input):
    root, port = running_daemon
    tool_input = {k: (v.replace("{root}", str(root)) if isinstance(v, str) else v) for k, v in tool_input.items()}
    status, doc = _post(port, RECOVERY_GATE, {"tool_name": "Write", "tool_input": tool_input})
    assert status == 409 and doc["error"] == "needs_local_body", (status, doc)
