"""The presence-tick answerer held against its REAL launcher, in the same scenes (, ).

hook_inprocess.py's presence-tick answerer (``_presence_tick_fast.tick``) answers a PreToolUse call on which presence-tick.sh starts
nothing, and declines every other call. Each scene is staged twice: presence-tick.sh runs over one copy with its daemon hop off,
and the answerer over the other in a ``python -S`` process, as the dispatcher runs it. Compared is what a tick leaves: its line in the
tick log, the throttle stamps it moves, and what the detached start was given. Stubs stand in for heartbeat-tick.sh and
seat-claim-renew.py.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_inprocess as hi  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  guard-580: never a bare "bash" argv

SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
AGENT = "alpha"

# The scripts the two runs need, staged into a scratch project so both run against it, not the real repo.
STAGED = (
    "presence-tick.sh", "presence-tick.py", "_paths.sh", "_paths.py", "_platform.sh", "_hook_eval.sh",
    "_hook_payload.sh", "_fileops.py", "_shared_tick.py", "_session_binding.py", "_executing_goal.py",
    "_runtime_bash.py", "_stdio.py", "_bash_inject_fast.py", "_path_helpers.py", "storage_backend.py",
    "_write_queue.py", "_history_store.py", "owner_pii_store_gate.py", "outbound_data_class.py",
    "_presence_tick_fast.py", "hook_inprocess.py",
)

# What a detached start leaves for the test: its arguments and the identity it was given.
HEARTBEAT_STUB = rb"""#!/usr/bin/env bash
printf 'heartbeat-tick %s|%s|%s\n' "$*" "$MIND_AGENT" "$MIND_SID" >> "$(dirname "$0")/stub-calls.txt"
"""
SEAT_STUB = rb"""import os, sys
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "stub-calls.txt"), "a", encoding="utf-8") as fh:
    fh.write("seat-claim-renew %s|%s|%s\n" % (" ".join(map(os.path.basename, sys.argv[1:])), os.environ.get("MIND_AGENT"), os.environ.get("MIND_SID")))
"""

# The served path as the dispatcher takes it (Ask, then take() where the answer is used), for a python -S process.
DRIVER = """
import os, sys
sys.path.insert(0, sys.argv[1])
import hook_inprocess as hi
hi.DEADLINE_S = 60.0  # a loaded box can be slower than the dispatcher waits
notes, name = [], "presence-tick"
spec = {"command": hi.ANSWERERS[name][0], "in_process": name, "answers_on": list(hi.BOX_KINDS)}
with open(sys.argv[2], "rb") as fh:
    ask = hi.Ask(spec, fh.read(), sys.argv[3], dict(os.environ, HOOK_PATHS_FROM_FILES="1"), "parallel", notes)
out = "answered %r" % ask.take(notes) if ask.answers else "declined"
sys.stdout.write(out + " " + repr(notes))
"""


class Stage:
    """A scratch project root with the presence-tick chain staged and one agent bound to one session."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.root = (tmp / "repo").resolve()
        self.scripts = self.root / "core" / "scripts"
        self.scripts.mkdir(parents=True)
        (self.root / "core" / "logs").mkdir()  # without it the dispatcher keeps no tally and describes no failure
        for name in STAGED:
            shutil.copy(SCRIPTS / name, self.scripts / name)
        (self.scripts / "heartbeat-tick.sh").write_bytes(HEARTBEAT_STUB)
        (self.scripts / "seat-claim-renew.py").write_bytes(SEAT_STUB)
        (self.root / "world").mkdir()
        self.state = self.root / "agents" / AGENT / "session"
        self.state.mkdir(parents=True)
        (self.root / "agents" / AGENT / "local-paths.conf").write_bytes(
            f"WORLD_PATH={self.root.as_posix()}/world\nMETA_PATH={self.root.as_posix()}/meta\n".encode("utf-8"))
        # A clean environment (no agent, no test marker), with what Windows needs to start a process.
        self.env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "TEMP", "TMP", "COMSPEC")
                    if k in os.environ}
        self.env.update(HOME=os.environ.get("HOME", str(tmp)), LANG=os.environ.get("LANG", "C.UTF-8"), TZ="UTC",
                        PYTHONUTF8="1", PYTHONIOENCODING="utf-8", HOOKS_DAEMON_ENABLED="0")
        self.bind()

    def bind(self, agent: str = AGENT, mode: str = "autonomous") -> None:
        d = self.root / "agents" / agent / "sessions" / SID
        d.mkdir(parents=True, exist_ok=True)
        # bytes: session-binding-write.py writes LF and _flat_binding splits on LF only
        (d / "binding.yaml").write_bytes(
            f"session_id: {SID}\nagent: {agent}\nmode: {mode}\nstarted_at: '2026-10-19T10:00:00'\nstarted_by: claude-code\n".encode("utf-8"))

    def carrier(self) -> None:
        (self.state / f"body-heartbeat-{SID}.json").write_bytes(b"{}\n")

    def reducer(self) -> None:
        (self.state / "running-session-id").write_bytes(SID.encode("ascii") + b"\n")

    def landed(self) -> None:
        self.bind(mode="reader")
        (self.root / "agents" / AGENT / "sessions" / SID / "working-memory.yaml").write_bytes(b"{}\n")

    def ticked(self, age: float, loop: bool = False) -> None:
        """A tick stamp written ``age`` seconds ago: the session's own, or the loop's renewal stamp."""
        path = self.state / "claim-renewal-last" if loop else self.root / "core" / "logs" / "heartbeat-hook" / SID
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        when = time.time() - age
        os.utime(path, (when, when))

    def seat_renewed(self) -> None:
        path = self.root / "core" / "logs" / "heartbeat-hook" / f"seat-{SID}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def run_launcher(self, payload: dict) -> subprocess.CompletedProcess:
        return subprocess.run([BASH, (self.scripts / "presence-tick.sh").as_posix()], input=json.dumps(payload).encode("utf-8"),
                              env=self.env, cwd=str(self.root), capture_output=True, timeout=180)

    def run_answerer(self, payload: dict) -> subprocess.CompletedProcess:
        path = self.tmp / "payload.json"
        path.write_bytes(json.dumps(payload).encode("utf-8"))
        return subprocess.run([sys.executable, "-S", "-c", DRIVER, str(self.scripts), str(path), str(self.root)],
                              env=self.env, cwd=str(self.root), capture_output=True, text=True, timeout=180)


def _call(tool: str, event: str = "PreToolUse") -> dict:
    return {"session_id": SID, "hook_event_name": event, "tool_name": tool, "cwd": "/tmp"}


def tick_lines(stage: Stage) -> list:
    log = stage.root / "core" / "logs" / f"heartbeat-hook-{AGENT}.log"
    if not log.exists():
        return []
    return [line.split(" ", 1)[1] for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
            if " tick sid=" in line]


def stamps(stage: Stage) -> dict:
    paths = list((stage.root / "core" / "logs" / "heartbeat-hook").glob("*")) + [stage.state / "claim-renewal-last"]
    return {p.name: p.stat().st_mtime_ns for p in paths if p.exists()}


def calls(stage: Stage, expected: int, timeout: float = 60.0) -> list:
    """The stubs' lines, waiting for a detached start to write the expected ones."""
    path = stage.scripts / "stub-calls.txt"
    deadline = time.monotonic() + timeout
    while True:
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        if len(lines) >= expected or time.monotonic() >= deadline:
            return lines
        time.sleep(0.1)


def left_by(stage: Stage, before: dict, expected_calls: int) -> tuple:
    """(tick log lines, stamps written, stub calls) since ``before``."""
    after = stamps(stage)
    return tick_lines(stage), sorted(k for k in after if after[k] != before.get(k)), calls(stage, expected_calls)


# --------------------------------------------------------------------------- an answered call is one the launcher starts nothing on

NOTHING = ([], [], [])
BODY = ([f"tick sid={SID} body-only via=pre-tool"], [SID], [f"heartbeat-tick --body-only|{AGENT}|{SID}"])
SEAT = ([f"tick sid={SID} seat-claims via=pre-tool"], [f"seat-{SID}"],
        [f"seat-claim-renew --agent {AGENT} --sid {SID} --stamp seat-{SID}|{AGENT}|{SID}"])
SCENES = {  # name: (prepare, tool, what the launcher starts, whether the answerer answers)
    "a worker body, a tick due": (lambda s: s.carrier(), "WebFetch", BODY, False),
    "a worker body, none due": (lambda s: (s.carrier(), s.ticked(age=60)), "WebFetch", NOTHING, True),
    "a landed body": (lambda s: (s.carrier(), s.landed()), "WebFetch", NOTHING, True),
    "the loop session, none due": (lambda s: (s.carrier(), s.reducer(), s.ticked(age=60, loop=True)), "WebFetch", NOTHING, True),
    "the loop session, a renewal due": (lambda s: (s.carrier(), s.reducer()), "WebFetch", NOTHING, False),
    "an assistant seat": (lambda s: s.bind(mode="assistant"), "WebFetch", SEAT, False),
    "a session that is no body": (lambda s: None, "WebFetch", NOTHING, True),
    "a bash start, none due": (lambda s: (s.carrier(), s.ticked(age=60)), "Bash", NOTHING, True),
}


@pytest.mark.parametrize("scene", sorted(SCENES))
def test_before_a_call_an_answer_is_given_only_where_the_launcher_starts_nothing(scene, tmp_path):
    prepare, tool, child, answers = SCENES[scene]
    assert not answers or child == NOTHING
    launched, answered = Stage(tmp_path / "launcher"), Stage(tmp_path / "answerer")
    prepare(launched)
    prepare(answered)
    before_launched, before_answered = stamps(launched), stamps(answered)
    run = launched.run_launcher(_call(tool))
    assert run.returncode == 0 and run.stdout == b"", run.stderr.decode(errors="replace")
    served = answered.run_answerer(_call(tool))
    assert served.stdout == ("answered b'' []" if answers else "declined []"), served.stdout + served.stderr
    assert left_by(launched, before_launched, len(child[2])) == child
    assert left_by(answered, before_answered, 0) == NOTHING  # answered or declined, the answerer starts nothing


# --------------------------------------------------------------------------- what the answerer declines, and what is compared


@pytest.fixture
def stage(tmp_path):
    return Stage(tmp_path)


def _answer(stage: Stage, payload: dict, **extra):
    env = dict(stage.env, HOOK_PATHS_FROM_FILES="1", **extra)
    return hi.ANSWERERS["presence-tick"][1](json.dumps(payload).encode("utf-8"), str(stage.root), env)


def test_a_match_is_a_call_on_which_no_tick_was_started(stage):
    stage.carrier()
    stage.ticked(age=60)
    said = _answer(stage, _call("WebFetch"))
    assert said is not None and said[0] == b"" and said[1] is None  # nothing to write when used
    unlike = said[2]
    assert unlike(None) == ""
    stage.ticked(age=0)  # a tick 60 s after the last, when none was due
    assert unlike(None) == "tick"
    stage.ticked(age=-545)  # one a whole interval after the last fell due while the child ran
    assert unlike(None) == ""


def test_a_stamp_that_appears_where_there_was_none_is_a_mismatch(stage):
    said = _answer(stage, _call("WebFetch"))
    assert said[2](None) == ""
    stage.ticked(age=0)
    assert said[2](None) == "tick"


def test_a_due_check_that_wrongly_said_no_is_a_mismatch(stage, monkeypatch):
    import _bash_inject_fast
    stage.carrier()
    stage.ticked(age=700)
    since = os.stat(stage.root / "core" / "logs" / "heartbeat-hook" / SID).st_mtime
    monkeypatch.setattr(_bash_inject_fast, "_tick_due", lambda *args: (False, since))
    said = _answer(stage, _call("WebFetch"))
    assert said[2](None) == ""  # nothing moved yet
    stage.ticked(age=0)  # the child ticked a stamp that was due when the answer was asked
    assert said[2](None) == "tick"


def test_a_seat_renewal_on_an_answered_call_is_a_mismatch(stage):
    said = _answer(stage, _call("WebFetch"))
    assert said[2](None) == ""
    stage.seat_renewed()
    assert said[2](None) == "tick"


@pytest.mark.parametrize("payload", [
    _call("Edit", event="PostToolUse"),  # after a call the child also writes the record
    _call("Edit", event="Stop"),
    _call(""),
    {"session_id": SID, "hook_event_name": "PreToolUse"},
    {"hook_event_name": "PreToolUse", "tool_name": "WebFetch"},
    {"session_id": "not-a-uuid", "hook_event_name": "PreToolUse", "tool_name": "WebFetch"},
])
def test_the_answerer_declines_a_call_it_cannot_show(stage, payload):
    assert _answer(stage, _call("WebFetch")) is not None, "the scene itself must be answerable, or the decline proves nothing"
    assert _answer(stage, payload) is None


def test_two_bindings_for_one_session_are_declined(stage):
    assert _answer(stage, _call("WebFetch")) is not None
    stage.bind("bravo")
    assert _answer(stage, _call("WebFetch")) is None


def test_a_dispatcher_that_names_an_agent_or_a_path_leaves_the_call_to_the_child(stage):
    assert _answer(stage, _call("WebFetch"), MIND_AGENT=AGENT) is None
    env = dict(stage.env)  # HOOK_PATHS_FROM_FILES absent: the dispatcher's environment named a path
    assert hi.ANSWERERS["presence-tick"][1](json.dumps(_call("WebFetch")).encode("utf-8"), str(stage.root), env) is None
