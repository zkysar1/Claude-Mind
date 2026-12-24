#!/usr/bin/env python3
"""Tests for the chained-claim-top guard ( outcome 3).

Covers the predicate (decide) and the gate end-to-end (chained-claim-top-gate.py) with planted
payloads on stdin, the way the piped-wrapper gate's tests do. Run:
    STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_chained_claim_top_gate.py -q
"""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))

from _chained_claim_top_predicate import decide, OVERRIDE_TOKEN  # noqa: E402

GATE = SCRIPTS / "chained-claim-top-gate.py"


def _payload(command, tool="Bash"):
    return json.dumps({"tool_name": tool, "tool_input": {"command": command}})


# --------------------------------------------------------------------------- predicate unit tests


def test_alone_is_silent():
    assert decide("py -3 core/scripts/worker_execute.py claim-top --top 10") is None


def test_alone_after_assignment_is_silent():
    assert decide("SC=/tmp/x; py -3 core/scripts/worker_execute.py claim-top --top 10") is None


def test_chained_before_warns():
    r = decide("bash core/scripts/world-cat.sh program.md && "
               "py -3 core/scripts/worker_execute.py claim-top --top 10")
    assert r is not None and "ALONE" in r


def test_chained_after_warns():
    r = decide("py -3 core/scripts/worker_execute.py claim-top --top 10; echo done")
    assert r is not None and "ALONE" in r


def test_pipelined_warns():
    r = decide("py -3 core/scripts/worker_execute.py claim-top --top 10 | tail -5")
    assert r is not None and "ALONE" in r


def test_newline_chain_warns():
    r = decide("bash core/scripts/world-cat.sh program.md\n"
               "py -3 core/scripts/worker_execute.py claim-top --top 10")
    assert r is not None and "ALONE" in r


def test_claim_top_only_in_string_is_silent():
    assert decide('echo "run worker_execute.py claim-top alone"') is None


def test_claim_top_only_in_comment_is_silent():
    assert decide("# worker_execute.py claim-top --top 10") is None


def test_no_claim_top_is_silent():
    assert decide("echo hello") is None


def test_override_token_silences():
    assert decide("py -3 core/scripts/worker_execute.py claim-top " + OVERRIDE_TOKEN + "; echo x") is None


def test_decide_never_raises_on_junk():
    for junk in ("", None, "\x00\x01", "a" * 300_000, "((((", "&&&", "'\"`"):
        # decide must return None or a str, never raise
        assert decide(junk) is None or isinstance(decide(junk), str)


# --------------------------------------------------------------------------- gate end-to-end tests


def _run_gate(command, tool="Bash"):
    proc = subprocess.run([sys.executable, str(GATE)], input=_payload(command, tool),
                          capture_output=True, text=True, timeout=15)
    return proc


def test_gate_advisories_on_chained_call():
    proc = _run_gate("bash core/scripts/world-cat.sh program.md && "
                     "py -3 core/scripts/worker_execute.py claim-top --top 10")
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "ALONE" in out["systemMessage"]


def test_gate_approves_alone_call():
    proc = _run_gate("py -3 core/scripts/worker_execute.py claim-top --top 10")
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""  # approve_no_mutation = empty stdout


def test_gate_approves_non_bash_tool():
    proc = _run_gate("py -3 core/scripts/worker_execute.py claim-top --top 10; echo x", tool="Read")
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""


def test_gate_fail_open_on_malformed_stdin():
    proc = subprocess.run([sys.executable, str(GATE)], input="not json", capture_output=True,
                          text=True, timeout=15)
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""


# --------------------------------------------------------------------------- the four gaps the
# 2026-12-13 code read found: a quoted path, ${F#./}, a single & and a harmless cd


def test_a_quoted_worker_execute_path_is_still_seen():
    r = decide('cat program.md; py -3 "$PWD/core/scripts/worker_execute.py" claim-top --top 10')
    assert r is not None and "WARNING" in r
    assert decide('py -3 "$PWD/core/scripts/worker_execute.py" claim-top --top 10') is None


def test_a_hash_inside_a_parameter_expansion_is_not_a_comment():
    r = decide("cat program.md; py -3 ${F#./}core/scripts/worker_execute.py claim-top --top 10")
    assert r is not None and "WARNING" in r


def test_a_single_ampersand_chains():
    r = decide("cat program.md & py -3 core/scripts/worker_execute.py claim-top --top 10")
    assert r is not None and "WARNING" in r
    # a redirection is not a chain
    assert decide("py -3 core/scripts/worker_execute.py claim-top --top 10 2>&1") is None
    assert decide("py -3 core/scripts/worker_execute.py claim-top --top 10 &>/tmp/out") is None


def test_a_cd_before_claim_top_prints_nothing_and_is_silent():
    assert decide("cd /x && py -3 core/scripts/worker_execute.py claim-top --top 10") is None
    r = decide("cd /x && cat program.md && py -3 core/scripts/worker_execute.py claim-top --top 10")
    assert r is not None and "WARNING" in r
