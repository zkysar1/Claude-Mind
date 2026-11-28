"""Tests for claimless-advisory-gate.{sh,py} (): a worker Body that has held no unit for a while
after its own close or release is pointed at worker-loop Phase 1.

The positive control is the measured case: a worker Body whose progress stamp reads a close (or a release) from
more than AFTER_S ago makes a call that is not a selection -> the advisory names Phase 1. Everything else pins
what must stay quiet: a Body that holds a unit, a fresh close, a parked Body, a non-worker session, an unarmed
box, a second call inside the repeat window, and a call made soon after a selection.

PRODUCTION SHAPE THROUGHOUT (guard-1742). The real .sh wrapper runs from PROJECT_ROOT with MIND_AGENT scrubbed,
as the harness runs a hook, and finds the session from the payload's session_id under a throwaway agent dir. The
default payload is the vessel's: tool_input BEFORE session_id and a 32-hex id with no dashes.

Run: py -3 -m pytest core/scripts/tests/test_claimless_advisory_gate.py -v
"""
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = TESTS_DIR.parent            # core/scripts
PROJECT_ROOT = SCRIPT_DIR.parent.parent   # repo root
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _bash_helpers import BASH  # noqa: E402

AGENT = "_claimless_gate_test_agent_"
SID32 = "c1a17e55" * 4
SID_UUID = "c1a17e55-0000-4000-8000-c1a17e55c1a1"
PLAIN = {"command": "cat notes.txt"}


def _stamp(sdir, kind, age_s):
    """The progress stamp as body_progress.py writes it, with its mtime set to the act's time."""
    p = sdir / "body-progress"
    t = time.time() - age_s
    p.write_text(time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + " " + kind + "\n",
                 encoding="utf-8", newline="")
    os.utime(p, (t, t))


@contextmanager
def _body(kind="close", age_s=1200, role="worker", state="active", trial=True, sid=SID32, manifest=True):
    agent_dir = PROJECT_ROOT / "agents" / AGENT
    sdir = agent_dir / "sessions" / sid
    try:
        sdir.mkdir(parents=True, exist_ok=True)
        (agent_dir / "session").mkdir(parents=True, exist_ok=True)
        (sdir / "binding.yaml").write_text(
            f"session_id: {sid}\nagent: {AGENT}\nmode: autonomous\n"
            "started_at: '2026-01-01T00:00:00'\nstarted_by: test\n", encoding="utf-8", newline="")
        if manifest:
            (sdir / "body-manifest.yaml").write_text(
                f"role: '{role}'\nbody_state: '{state}'\n", encoding="utf-8", newline="")
        _stamp(sdir, kind, age_s)
        if trial:
            (agent_dir / "session" / "claimless-advisory-trial").write_text("", encoding="utf-8")
        env = dict(os.environ)
        env.pop("MIND_AGENT", None)
        yield sdir, env
    finally:
        if agent_dir.name == AGENT and agent_dir.is_dir():
            shutil.rmtree(agent_dir, ignore_errors=True)


def _vessel(tool, tool_input, sid=SID32, agent_id=""):
    """The vessel's field order (HookPayload): tool_name, tool_input, then session_id."""
    doc = {"tool_name": tool, "tool_input": tool_input, "session_id": sid, "cwd": str(PROJECT_ROOT)}
    if agent_id:
        doc["agent_id"] = agent_id
        doc["agent_type"] = "general-purpose"
    doc["hook_event_name"] = "PreToolUse"
    return json.dumps(doc)


def _hook(env, payload):
    return subprocess.run([BASH, "core/scripts/claimless-advisory-gate.sh"], input=payload,
                          capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=60)


def _advice(result):
    assert result.returncode == 0, result.stderr
    out = result.stdout.strip()
    if not out:
        return None
    doc = json.loads(out)
    assert doc["hookSpecificOutput"]["permissionDecision"] == "allow"
    return doc["hookSpecificOutput"]["additionalContext"]


def test_a_worker_quiet_after_a_close_is_pointed_at_phase_1():
    with _body("close", 1200) as (_sdir, env):
        text = _advice(_hook(env, _vessel("Bash", PLAIN)))
        assert text and text.startswith("[claimless advisory] This Body has held no unit for 20 min")
        assert "its last act on one was a close at" in text and "That unit is closed" in text
        assert "py -3 core/scripts/worker_execute.py claim-top --top 10" in text
        assert "selection" not in text


def test_a_release_reads_back_in_the_pool():
    with _body("release", 1200) as (_sdir, env):
        text = _advice(_hook(env, _vessel("Read", {"file_path": "/opt/x.txt"})))
        assert text and "was a release at" in text and "back in the pool" in text


@pytest.mark.parametrize("kind", ["claim", "resume"])
def test_a_body_that_holds_a_unit_or_resumed_hears_nothing(kind):
    with _body(kind, 7200) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None


def test_a_fresh_close_is_quiet():
    with _body("close", 300) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None


@pytest.mark.parametrize("role,state", [("worker", "parked"), ("reducer", "active")])
def test_only_an_active_worker_hears_it(role, state):
    with _body("close", 1200, role=role, state=state) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None


def test_a_session_with_no_body_manifest_is_quiet():
    with _body("close", 1200, manifest=False) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None


def test_an_unarmed_box_says_nothing():
    with _body("close", 1200, trial=False) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None


def test_one_reminder_per_window_and_a_new_act_starts_over():
    with _body("close", 1200) as (sdir, env):
        assert _advice(_hook(env, _vessel("Bash", PLAIN)))
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None
        _stamp(sdir, "release", 1000)
        assert "was a release at" in _advice(_hook(env, _vessel("Bash", PLAIN)))


@pytest.mark.parametrize("command", [
    "py -3 core/scripts/worker_execute.py claim-top --top 10",
    "python3 core/scripts/worker_execute.py select-walk --json",
    "bash core/scripts/worker-cycle-preamble.sh 2>&1 | tail -60",
    "cd /opt/ayoai-mind && bash core/scripts/aspirations-claim.sh g-1-2 --source world",
])
def test_a_selection_call_restarts_the_wait(command):
    with _body("close", 1200) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Bash", {"command": command}))) is None
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None


def test_the_worker_loop_skill_counts_as_a_selection():
    with _body("close", 1200) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Skill", {"skill": "worker-loop"}))) is None
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None


def test_a_selection_long_ago_no_longer_holds_it_back():
    with _body("close", 3600) as (sdir, env):
        since = os.stat(sdir / "body-progress").st_mtime
        (sdir / "claimless-advisory.json").write_text(
            json.dumps({"since": since, "selection": time.time() - 1200}), encoding="utf-8")
        text = _advice(_hook(env, _vessel("Bash", PLAIN)))
        assert text and "for 60 min" in text and "its last selection call ran 20 min ago" in text


@pytest.mark.parametrize("command", [
    "sed -n 1,40p core/scripts/worker-cycle-preamble.sh",
    'find /opt/ayoai-mind -name "aspirations-claim.sh"',
    "grep -n claim-top core/scripts/worker_execute.py",
])
def test_reading_a_selection_script_is_not_a_selection(command):
    with _body("close", 1200) as (_sdir, env):
        assert _advice(_hook(env, _vessel("Bash", {"command": command})))


def test_a_subagent_gets_its_own_wording():
    with _body("close", 1200) as (_sdir, env):
        text = _advice(_hook(env, _vessel("Bash", PLAIN, agent_id="a1b2c3")))
        assert text and text.startswith("[claimless advisory] The Body you work for has held no unit")
        assert "Claim nothing from here" in text and "claim-top --top 10" not in text


def test_the_claude_code_shape_with_a_dashed_id_first():
    with _body("close", 1200, sid=SID_UUID) as (_sdir, env):
        payload = json.dumps({"session_id": SID_UUID, "transcript_path": "/t", "cwd": str(PROJECT_ROOT),
                              "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": PLAIN})
        assert _advice(_hook(env, payload))


def test_an_id_quoted_inside_the_tool_input_is_not_the_callers():
    # The command quotes another session's key and id; JSON escapes those quotes, so only the top-level key matches.
    with _body("close", 1200) as (_sdir, env):
        command = "grep '\"session_id\": \"%s\"' notes.txt" % ("f" * 32)
        assert _advice(_hook(env, _vessel("Bash", {"command": command})))


@pytest.mark.parametrize("payload", ["", "not json", '{"tool_name": "Bash"}', '{"session_id": "' + SID32 + '"'])
def test_malformed_payloads_fail_open(payload):
    with _body("close", 1200) as (_sdir, env):
        r = _hook(env, payload)
        assert r.returncode == 0 and r.stdout == ""


@pytest.mark.skipif(os.name == "nt", reason="the Windows python3 shim on PATH would shadow the counting stub")
def test_a_body_that_holds_a_unit_never_starts_python(tmp_path):
    # The fast path: a claim stamp leaves in bash. The close beside it is the positive control: the same stub sees a start.
    real = shutil.which("python3")
    marker = tmp_path / "python-starts"
    stub = tmp_path / "python3"
    stub.write_text(f'#!/bin/sh\necho start >> "{marker}"\nexec "{real}" "$@"\n', encoding="utf-8", newline="")
    stub.chmod(0o755)
    with _body("claim", 7200) as (sdir, env):
        env["PATH"] = f"{tmp_path}{os.pathsep}{env.get('PATH', '')}"
        assert _advice(_hook(env, _vessel("Bash", PLAIN))) is None
        assert not marker.exists(), "a Body holding a unit started Python"
        _stamp(sdir, "close", 1200)
        assert _advice(_hook(env, _vessel("Bash", PLAIN)))
        assert marker.is_file()
