"""A bound session whose /start turn ended before its join is held, at most twice ().

WHAT THIS PINS
--------------
The start-unbound hold (g-375-223) covers a /start whose turn ends before the
binding write. The next window: the binding is written, so stop-hook.sh resolves
the agent, but the turn ends before start-join-worker.sh forks the per-Body WM and
writes the manifest. A cross-box worker has no running-session-id, so Gate 0
ALLOWed `gate=no-runner` and nothing held the session again (zc-07 2026-11-06
11:32:35 and 28 more sessions in the week's fleet logs). Gate 0-start BLOCKs that
turn-end when the session is not the runner, has no fork WM and no manifest, is
bound mode autonomous, its Stop input carries `iterations`, and its newest slash
command is a /start for THIS agent within the hour. Twice per session, counted
from the hook's own log.

g-375-270: /start's runner triple-write names THIS sid before the acquire, and only
start-join-worker.sh's CW-pre deletes it, so a turn that ended in between read as
the runner and fell to Gate 1's `gate=not-running` ALLOW (a fleet box, 2026-11-07). A
session the runner file names is held too unless agent-state reads RUNNING.

Each control varies ONE thing from the positive fixture. The mutation proofs drop
the line that hands the helper's answer to the hook, and the binding-mode test
that keeps an observer free.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

from test_stop_hook_start_unbound import (  # noqa: E402
    _assistant, _blocked, _log, _root, _run, _tool_result, _transcript, _user)

SID = "bound-sid-3333-4444-5555"
AGENT = "alpha"
HOLD = "BLOCK gate=start-bound sid=" + SID + " agent=" + AGENT
NO_RUNNER = "ALLOW gate=no-runner sid=" + SID
# The line that hands the helper's answer to the hook; the first mutation proof drops it.
HANDOFF = 'if [ "$_SB_HELD" = "hold $HOOK_AGENT" ]; then'
# The binding-mode test; the second mutation proof drops it.
MODE_TEST = ("if grep -Eq \"^mode: '?autonomous'?[[:space:]]*$\" "
             "\"$HOOK_AGENT_DIR/sessions/$HOOK_SID/binding.yaml\" 2>/dev/null; then")
# The agent-state test for a self-named runner file (); two mutation proofs edit it.
STATE_TEST = ('if [ -z "$_SB_SELF" ] || [ "$(MIND_AGENT="$HOOK_AGENT" bash '
              '"$CORE_ROOT/scripts/session-state-get.sh" 2>/dev/null || true)" != "RUNNING" ]; then')
NOT_RUNNING = "ALLOW gate=not-running sid=" + SID


def _session(root: Path) -> Path:
    path = root / "agents" / AGENT / "sessions" / SID
    path.mkdir(parents=True, exist_ok=True)
    return path


def _bound(tmp_path: Path, mode: str = "autonomous") -> Path:
    """A tmp PROJECT_ROOT where SID is bound to AGENT in `mode`, with no runner file."""
    root = _root(tmp_path)
    (_session(root) / "binding.yaml").write_text(
        f"agent: {AGENT}\nmode: {mode}\nstarted_at: '2026-11-06T11:28:45'\nstarted_by: test\n",
        encoding="utf-8")
    return root


def _payload(transcript, iterations=True) -> dict:
    data = {"session_id": SID, "transcript_path": str(transcript), "stop_reason": "completed"}
    if iterations:
        data["iterations"] = 4
    return data


def _start_turn(tmp_path: Path, first="/start alpha", minutes_ago: float = 1.0) -> Path:
    return _transcript(tmp_path, [_user(first, minutes_ago), _assistant("Binding written."), _tool_result(),
                                  _assistant("Next I will join as a worker.")])


def _assert_not_held(proc, root):
    log = _log(root)
    assert "start-bound" not in log, f"a start-bound hold was logged on a control; log:\n{log}"
    assert "start-bound" not in (proc.stdout or ""), f"held on a control.\nstdout:\n{proc.stdout}"


def _assert_plain_allow(proc, root):
    _assert_not_held(proc, root)
    assert not _blocked(proc), f"blocked on a control.\nstdout:\n{proc.stdout}\nlog:\n{_log(root)}"
    assert NO_RUNNER in _log(root), f"Gate 0's plain no-runner ALLOW was not logged; log:\n{_log(root)}"


# ── held ─────────────────────────────────────────────────────────────────────

def test_a_bound_start_turn_end_with_no_runner_file_is_held_with_a_plain_words_reason(tmp_path):
    root = _bound(tmp_path)
    proc = _run(root, _payload(_start_turn(tmp_path)))
    assert _blocked(proc), f"the bound /start turn-end was ALLOWED.\nlog:\n{_log(root)}"
    assert HOLD + " hold=1" in _log(root)
    assert NO_RUNNER not in _log(root)
    reason = json.loads(proc.stdout)["reason"]
    assert "start-join-worker.sh --agent alpha" in reason and "JOIN_RC=$?" in reason
    # A reason naming a skill CALL makes the serving harness deliver that skill's
    # whole body with the hold; the hold must ask in plain words.
    assert "Skill(" not in reason and "use_skill(" not in reason
    assert "Hold 1 of 2" in reason


def test_a_bound_start_on_a_box_whose_runner_is_another_session_is_held(tmp_path):
    root = _bound(tmp_path)
    (root / "agents" / AGENT / "session" / "running-session-id").write_text("other-runner-sid\n", encoding="utf-8")
    proc = _run(root, _payload(_start_turn(tmp_path)))
    assert _blocked(proc), f"the sid-mismatch exit was not covered.\nlog:\n{_log(root)}"
    assert HOLD + " hold=1" in _log(root)


def test_the_expansion_frame_form_of_start_is_held(tmp_path):
    from test_stop_hook_start_unbound import FRAME
    root = _bound(tmp_path)
    proc = _run(root, _payload(_transcript(tmp_path, [_user(FRAME), _assistant("Bound.")])))
    assert _blocked(proc), f"the framed /start was not held.\nlog:\n{_log(root)}"


def test_the_hold_releases_at_the_third_turn_end(tmp_path):
    root = _bound(tmp_path)
    tr = _start_turn(tmp_path)
    first, second, third = (_run(root, _payload(tr)) for _ in range(3))
    assert _blocked(first) and _blocked(second)
    assert "Hold 2 of 2" in json.loads(second.stdout)["reason"]
    assert not _blocked(third), f"a third hold: the bound did not hold.\nlog:\n{_log(root)}"
    log = _log(root)
    assert log.count(HOLD) == 2 and NO_RUNNER in log


# ── not held: each control varies one thing ──────────────────────────────────

def test_a_stop_input_without_iterations_is_not_held(tmp_path):
    """Claude Code's Stop input has no `iterations`: an interactive terminal keeps the ALLOW."""
    root = _bound(tmp_path)
    _assert_plain_allow(_run(root, _payload(_start_turn(tmp_path), iterations=False)), root)


@pytest.mark.parametrize("mode", ["reader", "assistant"])
def test_an_observer_binding_is_not_held(tmp_path, mode):
    root = _bound(tmp_path, mode=mode)
    _assert_plain_allow(_run(root, _payload(_start_turn(tmp_path, f"/start alpha --mode {mode}"))), root)


def test_a_legacy_binding_with_no_binding_yaml_is_not_held(tmp_path):
    root = _root(tmp_path)
    (root / f".active-agent-{SID}").write_text(AGENT + "\n", encoding="utf-8")
    proc = _run(root, _payload(_start_turn(tmp_path)))
    _assert_plain_allow(proc, root)


def test_a_session_with_a_manifest_is_not_held(tmp_path):
    root = _bound(tmp_path)
    (_session(root) / "body-manifest.yaml").write_text("role: worker\nbody_state: active\n", encoding="utf-8")
    _assert_plain_allow(_run(root, _payload(_start_turn(tmp_path))), root)


def test_a_forked_session_takes_the_worker_branch_not_this_hold(tmp_path):
    root = _bound(tmp_path)
    (_session(root) / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    proc = _run(root, _payload(_start_turn(tmp_path)))
    _assert_not_held(proc, root)
    assert "gate=worker-net" in _log(root), f"the per-Body branch did not take it; log:\n{_log(root)}"


def _self_named(tmp_path: Path, state: str) -> Path:
    """The  shape: bound autonomous, the runner file names THIS sid, agent-state `state`."""
    root = _bound(tmp_path)
    sdir = root / "agents" / AGENT / "session"
    (sdir / "running-session-id").write_text(SID + "\n", encoding="utf-8")
    (sdir / "agent-state").write_text(state + "\n", encoding="utf-8")
    return root


def test_the_running_runner_session_is_not_held(tmp_path):
    root = _self_named(tmp_path, "RUNNING")
    _assert_not_held(_run(root, _payload(_start_turn(tmp_path))), root)


def test_a_bound_start_whose_runner_file_names_it_before_its_join_is_held(tmp_path):
    """: the triple-write named this sid and the turn ended before CW-pre; state IDLE."""
    root = _self_named(tmp_path, "IDLE")
    proc = _run(root, _payload(_start_turn(tmp_path)))
    assert _blocked(proc), f"the self-named runner file before the join was ALLOWED.\nlog:\n{_log(root)}"
    log = _log(root)
    assert HOLD + " hold=1" in log and NOT_RUNNING not in log
    assert "not a RUNNING reducer" in json.loads(proc.stdout)["reason"]


def test_a_newer_slash_command_releases_the_hold(tmp_path):
    root = _bound(tmp_path)
    tr = _transcript(tmp_path, [_user("/start alpha", 5), _assistant("x"), _user("/stop alpha", 1)])
    _assert_plain_allow(_run(root, _payload(tr)), root)


def test_a_start_older_than_an_hour_is_not_held(tmp_path):
    root = _bound(tmp_path)
    _assert_plain_allow(_run(root, _payload(_start_turn(tmp_path, minutes_ago=90))), root)


def test_a_start_for_another_agent_is_not_held(tmp_path):
    root = _bound(tmp_path)
    _assert_plain_allow(_run(root, _payload(_start_turn(tmp_path, "/start bravo"))), root)


# ── mutation proofs ──────────────────────────────────────────────────────────

def test_mutation_proof_the_hold_needs_the_handoff_line(tmp_path):
    """Make the handoff never match: the positive fixture falls through to the plain ALLOW."""
    root = _bound(tmp_path)
    _assert_plain_allow(_run(root, _payload(_start_turn(tmp_path)), edit=(HANDOFF, "if false; then")), root)


def test_mutation_proof_the_self_named_runner_file_needs_the_state_test(tmp_path):
    """Never admit a self-named runner file (the pre- behaviour): the  shape
    falls to Gate 1's not-running ALLOW, so the positive test measures the new branch."""
    root = _self_named(tmp_path, "IDLE")
    proc = _run(root, _payload(_start_turn(tmp_path)), edit=(STATE_TEST, 'if [ -z "$_SB_SELF" ]; then'))
    _assert_not_held(proc, root)
    assert not _blocked(proc) and NOT_RUNNING in _log(root), f"log:\n{_log(root)}"


def test_mutation_proof_the_state_test_is_what_frees_the_running_runner(tmp_path):
    """Drop the state test: the RUNNING runner is held, so that control measures the test."""
    root = _self_named(tmp_path, "RUNNING")
    proc = _run(root, _payload(_start_turn(tmp_path)), edit=(STATE_TEST, "if true; then"))
    assert _blocked(proc), f"the mutant did not hold the runner: the control is vacuous.\nlog:\n{_log(root)}"


def test_mutation_proof_the_binding_mode_test_is_what_frees_an_observer(tmp_path):
    """Drop the mode test: the reader-binding control is held, so that control measures the test."""
    root = _bound(tmp_path, mode="reader")
    proc = _run(root, _payload(_start_turn(tmp_path, "/start alpha --mode reader")),
                edit=(MODE_TEST, "if true; then"))
    assert _blocked(proc), f"the mutant did not hold the observer: the control is vacuous.\nlog:\n{_log(root)}"
