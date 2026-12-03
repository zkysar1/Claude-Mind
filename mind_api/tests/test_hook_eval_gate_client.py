"""A gate wrapper decides the same with the daemon in front of it as without (, outcome 2).

Each served gate's real .sh runs twice on one payload: with GATES_DAEMON_ENABLED=0, which is the local path, and
with the in-thread daemon's port. Exit code and both streams must match. The hop's own counters show that the
daemon was asked, so an equal pair cannot come from a hop that never happened.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mind_api.src.endpoints import hooks_eval as he
from mind_api.tests.test_hook_eval_client import _closed_port, _hanging_server
from mind_api.tests.test_hook_eval_gates import BAD_GRADLE, CASES, REPO, SID, _bash, bash_cmd

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the hop is off on a Windows shell by design (_hook_eval.sh)")


def _token_configured() -> bool:
    env_file = REPO / ".env.local"
    return bool(os.environ.get("MIND_API_TOKEN")) or (
        env_file.is_file() and "MIND_API_TOKEN" in env_file.read_text(encoding="utf-8", errors="replace"))


@pytest.fixture
def hop(tmp_path):
    """A runtime dir of this test's own: the port file, the skip marker and the counters all live in it."""
    if _token_configured():
        pytest.skip("a configured daemon token turns the hop off")
    state = tmp_path / "state"
    state.mkdir()

    def point_at(port: int) -> Path:
        (state / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
        return state

    return point_at


def _wrapper(gate: str, payload: dict, tmp_path: Path, state: Path | None, **extra):
    body = json.dumps(dict(payload, hook_event_name="PreToolUse", session_id=SID))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RT_", "HOOK", "MIND_API_", "GATES_"))}
    env.update(MIND_AGENT="alpha", PROJECT_ROOT=str(REPO), TMPDIR=str(tmp_path))
    if state is None:
        env["GATES_DAEMON_ENABLED"] = "0"
    else:
        env["RT_PORT_FILE"] = str(state / "daemon.port")
    env.update(extra)
    proc = subprocess.run(bash_cmd(str(REPO / "core" / "scripts" / f"{gate}.sh")), input=body,
                          capture_output=True, text=True, cwd=str(REPO), env=env, timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def _counts(state: Path) -> dict:
    return {p.name.rsplit(".", 1)[1]: p.stat().st_size for p in state.glob("hook-eval-count.*")}


@pytest.mark.parametrize("gate, expected, payload", CASES)
def test_the_daemon_path_decides_as_the_local_path_does(running_daemon, hop, tmp_path, gate, expected, payload):
    state = hop(running_daemon[1])
    local = _wrapper(gate, payload, tmp_path, None)
    assert _counts(state) == {}, "the local path must not call the daemon"
    assert bool(local[1] or local[2]) == (expected != "silent"), local
    assert _wrapper(gate, payload, tmp_path, state) == local
    if expected == "silent":
        assert _counts(state) in ({}, {"served": 1})     # {} = the wrapper left early, before any hop
    else:
        assert _counts(state) == {"body": 1}             # asked, answered, and the local script still decided


def test_a_silent_pass_is_taken_from_the_daemon(running_daemon, hop, tmp_path, monkeypatch):
    """The control for the equality above: the daemon's pass really does end the hook."""
    state = hop(running_daemon[1])
    monkeypatch.setitem(he._gate_evaluators, "gradle-tests-gate", lambda payload, env: he.PASS)
    assert _wrapper("gradle-tests-gate", _bash(BAD_GRADLE), tmp_path, state) == (0, "", "")
    assert _counts(state) == {"served": 1}


def test_a_call_the_daemon_declines_is_decided_locally(running_daemon, hop, tmp_path, monkeypatch):
    state = hop(running_daemon[1])
    local = _wrapper("gradle-tests-gate", _bash(BAD_GRADLE), tmp_path, None)
    monkeypatch.setitem(he._gate_evaluators, "gradle-tests-gate", lambda payload, env: None)
    assert _wrapper("gradle-tests-gate", _bash(BAD_GRADLE), tmp_path, state) == local
    assert local[1], "the control: this call is refused"
    assert _counts(state) == {"declined": 1}


def test_a_dead_daemon_leaves_the_refusal_in_place(hop, tmp_path):
    state = hop(_closed_port())
    local = _wrapper("gradle-tests-gate", _bash(BAD_GRADLE), tmp_path, None)
    assert local[1]
    assert _wrapper("gradle-tests-gate", _bash(BAD_GRADLE), tmp_path, state) == local
    assert _counts(state) == {"refused": 1}


def test_a_daemon_that_never_answers_is_given_five_seconds(hop, tmp_path):
    local = _wrapper("gradle-tests-gate", _bash(BAD_GRADLE), tmp_path, None)
    with _hanging_server() as port:
        state = hop(port)
        t0 = time.perf_counter()
        assert _wrapper("gradle-tests-gate", _bash(BAD_GRADLE), tmp_path, state) == local
        elapsed = time.perf_counter() - t0
    assert _counts(state) == {"timeout": 1}
    assert 4.5 <= elapsed < 20, elapsed


def test_every_served_gate_has_a_launcher_that_asks_under_its_own_name():
    for gate in he._GATE_HOOKS:
        text = (REPO / "core" / "scripts" / f"{gate}.sh").read_text(encoding="utf-8")
        assert f"HOOK_EVAL_MAX_TIME_S=5 hook_eval_try {gate} PreToolUse && exit 0" in text, gate
        assert 'if [ "${GATES_DAEMON_ENABLED:-1}" != 0 ]; then' in text, gate
