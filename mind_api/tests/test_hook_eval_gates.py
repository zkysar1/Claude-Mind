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
]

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
