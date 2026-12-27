""": worker Body lands its code commits on origin/main inside the close.

The mutation-proven test: a wiring test that extracts the gate block from
iteration-close.sh and runs it against a stub gate script. Before the change
the block does not exist, so the stub is never called and the test FAILS;
after the change the block exists and the stub records the call, so the test
PASSES.

The test also pins the functional contract: the gate is called only for a
worker, a completed, deep-outcome, non-drained close; rc 1 from the gate is a
verdict refusal that appends the reason to the goal and refuses the close;
any other non-zero rc is a gate fault and fails open with a WARN.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _bash_script import run_bash_text  # noqa: E402
from _runtime_bash import BASH, bash_cmd  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "iteration-close.sh"
GATE_SCRIPT = Path(__file__).resolve().parents[1] / "worker-code-landing-gate.py"


def _extract_gate_block() -> str:
    """Extract the worker code-landing gate block from iteration-close.sh.

    The block is delimited by the comment header and the closing `fi`. This
    returns the bash text that can be sourced into a harness.
    """
    src = SCRIPT.read_text(encoding="utf-8").splitlines()
    # Find the start: the comment line mentioning worker-code-landing-gate.py
    start = None
    for i, ln in enumerate(src):
        if "worker-code-landing-gate.py" in ln and ln.strip().startswith("#"):
            # Walk back to the comment block start (the ── line)
            j = i
            while j > 0 and src[j - 1].strip().startswith("#"):
                j -= 1
            start = j
            break
    assert start is not None, "gate block comment not found in iteration-close.sh"

    # Find the end: the `fi` that closes the `if` block
    # The block starts with `if [[ "${BODY_ROLE:-}" == "worker"`
    if_start = None
    for i in range(start, len(src)):
        if src[i].strip().startswith('if [[ "${BODY_ROLE:-}" == "worker"'):
            if_start = i
            break
    assert if_start is not None, "gate if-statement not found"

    # Find the matching `fi` by counting nesting
    depth = 0
    end = None
    for i in range(if_start, len(src)):
        ln = src[i].strip()
        if ln.startswith("if ") or ln.startswith("if [["):
            depth += 1
        elif ln == "fi":
            depth -= 1
            if depth == 0:
                end = i
                break
    assert end is not None, "gate block fi not found"

    return "\n".join(src[start:end + 1])


def _run_gate_harness(tmp_path: Path, *, body_role: str = "worker",
                      goal_status: str = "completed", outcome: str = "deep",
                      drain: str = "", gate_rc: int = 0,
                      gate_output: str = '{"verdict": "LANDED"}'):
    """Run the extracted gate block with stubs for all external dependencies.

    Returns the CompletedProcess from running the harness.
    """
    # Create a stub gate script that records its invocation and returns the given rc/output
    # The block reads the reason from the stderr log, so for rc=1 we write it there
    stderr_log_path = (tmp_path / "core" / "logs" / "iteration-close-stderr.log").as_posix()
    stub_gate = tmp_path / "worker-code-landing-gate.py"
    stub_gate.write_text(f"""#!/usr/bin/env python3
import sys, json, os
# Record the call
with open(os.environ.get("GATE_CALL_LOG", "/dev/null"), "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
# For rc=1, write the reason to the stderr log so the block can extract it
if {gate_rc} == 1:
    with open({stderr_log_path!r}, "a") as f:
        f.write({gate_output!r} + "\\n")
# Print the output to stdout as well
print({gate_output!r})
sys.exit({gate_rc})
""", encoding="utf-8")
    stub_gate.chmod(0o755)

    # Create a stub goal-field-append.sh that records the call and the stdin content
    stub_append = tmp_path / "goal-field-append.sh"
    stub_append.write_text("""#!/usr/bin/env bash
# Record the argv
echo "GOAL_FIELD_APPEND: $*" >> "${GATE_CALL_LOG%.log}-append.log"
# Record the stdin content (the reason message)
stdin_content="$(cat)"
echo "GOAL_FIELD_APPEND_STDIN: $stdin_content" >> "${GATE_CALL_LOG%.log}-append.log"
exit 0
""", encoding="utf-8")
    stub_append.chmod(0o755)

    # Create the core directory structure the block expects
    core_root = tmp_path / "core"
    logs_dir = core_root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    stderr_log = logs_dir / "iteration-close-stderr.log"
    call_log = tmp_path / "gate-calls.log"

    # Extract the gate block
    gate_block = _extract_gate_block()

    # Build the harness: set up all the variables the block expects, then source it
    # The block uses `local` so it must run inside a function
    harness = f"""
set -uo pipefail

# Mock environment
BODY_ROLE="{body_role}"
GOAL_STATUS="{goal_status}"
OUTCOME="{outcome}"
DRAIN="{drain}"
GOAL_ID="g-306-705"
SOURCE="world"
PROJECT_ROOT="{tmp_path.as_posix()}"
SCRIPT_DIR="{tmp_path.as_posix()}"
CORE_ROOT="{core_root.as_posix()}"
MIND_SID="test-session-sid"
AGENT="alpha"
_GATE_REFUSED=""

# Stubs
_winpath() {{ echo "$1"; }}
GATE_CALL_LOG="{call_log.as_posix()}"
export GATE_CALL_LOG

run_gate_block() {{
# Source the gate block (replaces the real python3 call with our stub)
{gate_block}
}}

run_gate_block
_rc=$?
echo "HARNESS_RC=$_rc"
echo "GATE_REFUSED=$_GATE_REFUSED"
exit 0
"""

    # Write the harness to a file and run it
    harness_file = tmp_path / "harness.sh"
    harness_file.write_text(harness, encoding="utf-8")

    env = dict(os.environ, MIND_SID="test-session-sid", STORAGE_BACKEND="local")
    return subprocess.run(bash_cmd(harness_file),
                          capture_output=True, text=True, timeout=60, env=env)


def test_gate_block_exists_in_iteration_close():
    """The gate block is present in iteration-close.sh."""
    src = SCRIPT.read_text(encoding="utf-8")
    assert "worker-code-landing-gate.py" in src, \
        "gate block not found in iteration-close.sh"
    assert "g-306-705" in src, \
        "goal reference g-306-705 not found in iteration-close.sh"


def test_gate_block_fires_for_worker_completed_deep_nondrained(tmp_path):
    """The gate fires only for worker + completed + deep + non-drained."""
    # This test passes after the change because the block exists and runs
    p = _run_gate_harness(tmp_path, body_role="worker", goal_status="completed",
                          outcome="deep", drain="", gate_rc=0)

    assert "HARNESS_RC=0" in p.stdout, p.stdout + p.stderr

    # The gate should have been called
    call_log = tmp_path / "gate-calls.log"
    assert call_log.exists(), "gate was not called"
    calls = [json.loads(ln) for ln in call_log.read_text().strip().splitlines()]
    assert len(calls) == 1, f"expected 1 call, got {len(calls)}"
    assert "--goal" in calls[0]["argv"]
    assert "g-306-705" in calls[0]["argv"]


@pytest.mark.parametrize("kw", [
    {"body_role": "reducer"},
    {"goal_status": "in-progress"},
    {"outcome": "routine"},
    {"drain": "1"},
], ids=["reducer-role", "not-completed", "routine-outcome", "drained"])
def test_gate_does_not_fire_for_non_matching_conditions(tmp_path, kw):
    """The gate does not fire for conditions that don't match."""
    p = _run_gate_harness(tmp_path, **kw)

    assert "HARNESS_RC=0" in p.stdout, p.stdout + p.stderr

    # The gate should NOT have been called
    call_log = tmp_path / "gate-calls.log"
    if call_log.exists():
        pytest.fail(f"gate was called when it should not have fired: {call_log.read_text()}")


def test_gate_rc1_refuses_close_with_reason(tmp_path):
    """rc 1 from the gate is a verdict refusal that refuses the close."""
    p = _run_gate_harness(tmp_path, gate_rc=1,
                          gate_output='{"verdict": "CONFLICT", "reason": "cherry-pick conflict"}')

    # The harness should have set _GATE_REFUSED and returned 1
    assert "GATE_REFUSED=worker-code-landing-gate" in p.stdout, p.stdout + p.stderr
    assert "HARNESS_RC=1" in p.stdout, p.stdout + p.stderr

    # The reason should have been appended to the goal
    append_log = tmp_path / "gate-calls-append.log"
    assert append_log.exists(), "goal-field-append was not called"
    append_text = append_log.read_text()
    assert "g-306-705" in append_text
    assert "cherry-pick conflict" in append_text


def test_gate_other_rc_fails_open_with_warn(tmp_path):
    """Any other non-zero rc from the gate is a fault and fails open."""
    p = _run_gate_harness(tmp_path, gate_rc=3,
                          gate_output='{"verdict": "INCONCLUSIVE", "reason": "probe fault"}')

    # The harness should have continued (not refused)
    assert "HARNESS_RC=0" in p.stdout, p.stdout + p.stderr
    assert "GATE_REFUSED=" in p.stdout
    # The WARN should have been printed to stderr
    assert "WARN worker-code-landing-gate rc=3" in p.stderr, p.stderr


def test_gate_rc1_without_a_verdict_fails_open_with_warn(tmp_path):
    """rc 1 with no verdict on stdout is a crash before main() (import or syntax error), not a refusal ()."""
    p = _run_gate_harness(tmp_path, gate_rc=1,
                          gate_output="ModuleNotFoundError: No module named '_runtime_bash'")

    assert "HARNESS_RC=0" in p.stdout, p.stdout + p.stderr
    assert "GATE_REFUSED=worker-code-landing-gate" not in p.stdout, p.stdout
    assert "WARN worker-code-landing-gate rc=1" in p.stderr, p.stderr
    assert not (tmp_path / "gate-calls-append.log").exists(), "a crash must not append a refusal to the goal"


def test_gate_real_script_syntax():
    """The real worker-code-landing-gate.py has valid Python syntax."""
    # Just import and check it parses
    result = subprocess.run(
        [sys.executable, "-m", "py_compile", str(GATE_SCRIPT)],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, f"gate script has syntax errors: {result.stderr}"


def test_gate_wiring_in_iteration_close_syntax():
    """iteration-close.sh has valid bash syntax after the gate wiring."""
    result = subprocess.run(
        [BASH, "-n", str(SCRIPT)],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, f"iteration-close.sh has syntax errors: {result.stderr}"