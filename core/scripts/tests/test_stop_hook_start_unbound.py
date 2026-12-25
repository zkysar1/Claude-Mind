"""An unbound session whose /start turn ended early is held, at most twice ().

WHAT THIS PINS
--------------
stop-hook.sh ALLOWs every turn-end of a session it cannot resolve to an agent
(`gate=no-agent`). For a worker Body whose /start turn ends before the binding
write, that ALLOW is final: nothing holds the session again, and the Body stops
after every turn. The hold on that branch BLOCKs the turn-end when
start_unbound_hold.py names the agent of the session's newest /start, and only
when the Stop input carries `iterations` (an interactive Claude Code session
keeps the plain ALLOW). It holds twice per session, counted from the hook's own
log, so a /start that refused on purpose is released at the third turn-end.

Each control varies ONE thing from the positive fixture: the Stop input's shape,
a newer slash command, the /start's age, the agent directory, the transcript.
The mutation proof removes the line that hands the helper's answer to the hook.
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(SCRIPTS))

import start_unbound_hold as suh  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_stop_hook_in_flight_integration import _copy_core  # noqa: E402

SID = "unbound-sid-0000-1111-2222"
AGENT = "alpha"
HOLD = "BLOCK gate=start-unbound sid=" + SID + " agent=" + AGENT
PLAIN_ALLOW = "ALLOW gate=no-agent sid=" + SID
# The line that hands the helper's answer to the hook; the mutation proof drops it.
HANDOFF = '_SU_AGENT="${_SU_AGENT#hold }"'


def _iso(minutes_ago: float = 0.0) -> str:
    ts = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)
    return ts.isoformat().replace("+00:00", "Z")


def _user(content, minutes_ago: float = 1.0) -> dict:
    return {"type": "user", "timestamp": _iso(minutes_ago),
            "message": {"role": "user", "content": content}}


def _assistant(text: str) -> dict:
    return {"type": "assistant", "timestamp": _iso(0.5),
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def _tool_result() -> dict:
    return _user([{"type": "tool_result", "tool_use_id": "t1", "content": "ok", "is_error": False}], 0.7)


FRAME = ("<command-message>start</command-message>\n<command-name>/start</command-name>\n"
         "<command-args>alpha</command-args>\n\n# Start\nbody of the skill")


def _transcript(tmp_path: Path, events) -> Path:
    path = tmp_path / "transcript.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


def _root(tmp_path: Path, agent: str = AGENT) -> Path:
    """A tmp PROJECT_ROOT with one agent directory and NO binding for SID."""
    root = tmp_path / "hookroot"
    root.mkdir()
    _copy_core(root)
    world = tmp_path / "world"
    world.mkdir()
    meta = tmp_path / "meta"
    meta.mkdir()
    adir = root / "agents" / agent
    (adir / "session").mkdir(parents=True)
    (adir / "local-paths.conf").write_text(
        f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n", encoding="utf-8")
    return root


def _payload(transcript, iterations=True) -> dict:
    data = {"session_id": SID, "transcript_path": str(transcript) if transcript else "",
            "stop_reason": "completed"}
    if iterations:
        data["iterations"] = 4
    return data


def _run(root: Path, payload: dict, edit=None) -> subprocess.CompletedProcess:
    hook = root / "core" / "scripts" / "stop-hook.sh"
    if edit is not None:
        src = hook.read_text(encoding="utf-8")
        assert src.count(edit[0]) == 1, f"expected one {edit[0]!r} in the hook; update the proof"
        hook.write_text(src.replace(edit[0], edit[1]), encoding="utf-8")
    env = os.environ.copy()
    # The production shape: a Stop event gives the hook neither var (guard-1742).
    env.pop("MIND_SID", None)
    env.pop("MIND_AGENT", None)
    env["STORAGE_BACKEND"] = "local"
    proc = subprocess.run([BASH, str(hook)], input=json.dumps(payload), capture_output=True,
                          text=True, timeout=120, env=env)
    assert proc.returncode == 0, f"hook must fail-open: {proc.stderr[-2000:]}"
    return proc


def _log(root: Path) -> str:
    path = root / "core" / "logs" / "stop-hook.log"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _blocked(proc) -> bool:
    return '"decision": "block"' in (proc.stdout or "")


def _assert_allowed(proc, root):
    log = _log(root)
    assert not _blocked(proc), f"held when it must not be.\nstdout:\n{proc.stdout}\nlog:\n{log}"
    assert PLAIN_ALLOW in log, f"the plain no-agent ALLOW was not logged; log:\n{log}"
    assert "start-unbound" not in log, f"a hold was logged on a control; log:\n{log}"


# ── the hook, end to end ─────────────────────────────────────────────────────

def test_an_unbound_start_turn_end_is_held_with_a_reason_that_names_no_skill_call(tmp_path):
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user("/start alpha"), _assistant("Planning the steps."), _tool_result(),
                                _assistant("Next I will write the binding.")])
    proc = _run(root, _payload(tr))
    assert _blocked(proc), f"the unbound /start turn-end was ALLOWED.\nlog:\n{_log(root)}"
    assert HOLD + " hold=1" in _log(root)
    reason = json.loads(proc.stdout)["reason"]
    assert "start-join-worker.sh --agent alpha" in reason
    # A reason naming a skill CALL makes the serving harness deliver that skill's
    # whole body with the hold; the hold must ask in plain words.
    assert "Skill(" not in reason and "use_skill(" not in reason
    assert "Hold 1 of 2" in reason


def test_the_expansion_frame_form_of_start_is_held(tmp_path):
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user(FRAME), _assistant("Reading state.")])
    proc = _run(root, _payload(tr))
    assert _blocked(proc), f"the framed /start was not held.\nlog:\n{_log(root)}"


def test_the_hold_releases_at_the_third_turn_end(tmp_path):
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user("/start alpha"), _assistant("Stopping.")])
    first, second, third = (_run(root, _payload(tr)) for _ in range(3))
    assert _blocked(first) and _blocked(second)
    assert "Hold 2 of 2" in json.loads(second.stdout)["reason"]
    assert not _blocked(third), f"a third hold: the bound did not hold.\nlog:\n{_log(root)}"
    log = _log(root)
    assert log.count(HOLD) == 2 and PLAIN_ALLOW in log


def test_a_stop_input_without_iterations_is_not_held(tmp_path):
    """Claude Code's Stop input has no `iterations`: an interactive terminal keeps the ALLOW."""
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user("/start alpha"), _assistant("Refused: the agent runs elsewhere.")])
    _assert_allowed(_run(root, _payload(tr, iterations=False)), root)


def test_a_newer_slash_command_releases_the_hold(tmp_path):
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user("/start alpha", 5), _assistant("x"), _user("/stop alpha", 1)])
    _assert_allowed(_run(root, _payload(tr)), root)


def test_a_start_older_than_an_hour_is_not_held(tmp_path):
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user("/start alpha", 90), _assistant("x")])
    _assert_allowed(_run(root, _payload(tr)), root)


def test_a_start_for_an_agent_with_no_directory_is_not_held(tmp_path):
    root = _root(tmp_path, agent="bravo")
    tr = _transcript(tmp_path, [_user("/start alpha"), _assistant("x")])
    _assert_allowed(_run(root, _payload(tr)), root)


@pytest.mark.parametrize("transcript", ["", "missing.jsonl"])
def test_no_readable_transcript_is_not_held(tmp_path, transcript):
    root = _root(tmp_path)
    path = (tmp_path / transcript) if transcript else ""
    _assert_allowed(_run(root, _payload(path)), root)


def test_mutation_proof_the_hold_needs_the_handoff_line(tmp_path):
    """Drop the line that hands the helper's answer to the hook: the positive fixture ALLOWs."""
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user("/start alpha"), _assistant("x")])
    _assert_allowed(_run(root, _payload(tr), edit=(HANDOFF, '_SU_AGENT=""')), root)


@pytest.mark.parametrize("typed,mode", [
    ("/start alpha", "autonomous"), ("/start alpha --mode assistant", "assistant")])
def test_the_hold_names_the_mode_that_was_asked_for(tmp_path, typed, mode):
    root = _root(tmp_path)
    tr = _transcript(tmp_path, [_user(typed), _assistant("x")])
    reason = json.loads(_run(root, _payload(tr)).stdout)["reason"]
    assert f"The mode it asked for is {mode}," in reason


# ── the helper ───────────────────────────────────────────────────────────────

def _held(tmp_path, events, **over) -> str:
    payload = _payload(_transcript(tmp_path, events))
    payload.update(over)
    return suh.held_agent(payload)


def test_helper_reads_the_agent_past_its_flags(tmp_path):
    assert _held(tmp_path, [_user("/start alpha --mode reader")]) == "alpha"


@pytest.mark.parametrize("content", ["/start", "/start --mode reader", "/start Alpha_1"])
def test_helper_needs_an_agent_shaped_first_argument(tmp_path, content):
    assert _held(tmp_path, [_user(content)]) == ""


def test_helper_skips_prose_tool_results_and_broken_lines(tmp_path):
    path = _transcript(tmp_path, [_user("/start alpha"), _user("please continue"), _tool_result()])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("{not json\n")
    assert suh.held_agent(_payload(path)) == "alpha"


@pytest.mark.parametrize("text", ["/opt/ayoai-mind is a path", "  /etc/x", "start alpha", ""])
def test_helper_a_pasted_path_or_prose_is_not_a_command(text):
    assert suh._slash_command(text) is None


@pytest.mark.parametrize("iterations", [None, "4", -1, True])
def test_helper_needs_an_integer_iteration_count(tmp_path, iterations):
    assert _held(tmp_path, [_user("/start alpha")], iterations=iterations) == ""


@pytest.mark.parametrize("typed,agent,mode", [
    ("/start alpha", "alpha", "autonomous"),
    ("/start", "alpha", "autonomous"),
    ("/start alpha --mode reader", "alpha", "reader"),
    ("/start --mode=assistant", "alpha", "assistant"),
    ("/start bravo", "alpha", ""),
    ("/start alpha --mode nonsense", "alpha", ""),
    ("/stop alpha", "alpha", ""),
])
def test_helper_asked_mode(tmp_path, typed, agent, mode):
    assert suh.asked_mode(str(_transcript(tmp_path, [_user(typed)])), agent) == mode


def test_helper_asked_mode_is_the_newest_starts(tmp_path):
    events = [_user("/start alpha", 9), _user("/start alpha --mode reader", 5), _user("/prime", 1),
              _tool_result(), _user("start it as assistant")]
    assert suh.asked_mode(str(_transcript(tmp_path, events))) == "reader"


def test_helper_main_prints_nothing_on_garbage(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("not json"))
    suh.main()
    assert capsys.readouterr().out == ""
