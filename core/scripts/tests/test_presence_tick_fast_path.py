"""The presence-tick answerer held against its REAL launcher, in the same scenes ().

hook_inprocess.py's presence-tick answerer (``_presence_tick_fast.tick``) says what the PostToolUse presence tick would
leave on disk, for the calls where that can be shown. These tests drive the REAL ``presence-tick.sh`` and the answerer over
the same staged project and scene, and hold the answerer's answer against what the launcher left:

  - a PostToolUse call of a plain session id, one flat binding, no agent in the environment: the answerer ANSWERS, and what
    its commit leaves (the record line and the seq file) is what the launcher leaves;
  - a PreToolUse call: the answerer DECLINES (the child ticks a liveness carrier, which the answerer does not reproduce) and
    the call is left to the child;
  - a PostToolUse call with an empty tool_name, or an event that is not a plain string: the answerer DECLINES, as the child
    leaves the call on those;
  - a payload with no session id, or one that is not a plain uuid: the answerer DECLINES;
  - two bindings for one session: the answerer DECLINES (the resolver picks and logs the shadow, which the answerer will not).

The launcher is run with HOOKS_DAEMON_ENABLED=0 so its daemon fast path is off and the body below it writes the record the
answerer is held against; the launcher's own body is the authority. The record the two leave is compared field by field,
with ``ts`` and the seq number excluded (the answerer's record carries the goal_id and phase the child would resolve, both
empty in a scene with no in-flight goal and no diary tail -- the divergence this unit records, not hides).
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import _presence_tick_fast as fast  # noqa: E402
import hook_inprocess as hi  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  guard-580: never a bare "bash" argv
from _runtime_bash import BASH as RUNTIME_BASH  # noqa: E402

SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
AGENT = "alpha"

# The scripts the launcher's body needs, staged into the scratch project so the launcher runs against it, not the real repo.
STAGED = (
    "presence-tick.sh", "presence-tick.py", "_paths.sh", "_paths.py", "_platform.sh", "_hook_eval.sh",
    "_hook_payload.sh", "_fileops.py", "_shared_tick.py", "_session_binding.py", "_executing_goal.py",
    "_runtime_bash.py", "_stdio.py", "_bash_inject_fast.py", "_path_helpers.py", "storage_backend.py",
    "_write_queue.py", "_history_store.py", "owner_pii_store_gate.py", "outbound_data_class.py",
)


def put_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _exe(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Stage:
    """A scratch project root with the presence-tick chain staged, one agent bound to one session, and a world folder."""

    def __init__(self, tmp: Path):
        self.root = (tmp / "repo").resolve()
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        for name in STAGED:
            text = (SCRIPTS / name).read_text(encoding="utf-8")
            put_text(scripts / name, text)
            _exe(scripts / name)
        (self.root / "world").mkdir(exist_ok=True)
        self.agent_conf()
        self.bind(SID, AGENT)
        self.env_base = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", "/"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "TZ": "UTC", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
            "HOOKS_DAEMON_ENABLED": "0",  # the launcher's body is the authority; no daemon hop
        }

    def agent_conf(self, agent: str = AGENT) -> None:
        a = self.root / "agents" / agent
        (a / "session").mkdir(parents=True, exist_ok=True)
        put_text(a / "local-paths.conf",
                 f"WORLD_PATH={self.root.as_posix()}/world\nMETA_PATH={self.root.as_posix()}/meta\n")

    def bind(self, sid: str, agent: str, mode: str = "autonomous") -> Path:
        d = self.root / "agents" / agent / "sessions" / sid
        d.mkdir(parents=True, exist_ok=True)
        # bytes, not text: session-binding-write.py writes LF and _flat_binding splits on LF only, so the CRLF write_text
        # leaves on Windows made the answerer decline every scene here (the decline tests passed for that reason alone).
        (d / "binding.yaml").write_bytes(
            f"session_id: {sid}\nagent: {agent}\nmode: {mode}\nstarted_at: '2026-10-19T10:00:00'\nstarted_by: claude-code\n".encode("utf-8"))

    def env(self, extra: dict | None = None) -> dict:
        e = dict(self.env_base)
        e.update(extra or {})
        return e

    def presence_file(self, agent: str = AGENT) -> Path:
        return self.root / "world" / "presence" / f"{agent}.jsonl"

    def seq_file(self, agent: str = AGENT) -> Path:
        return self.root / "world" / "presence" / f".seq-{agent}"

    def run_launcher(self, payload: dict, extra: dict | None = None) -> subprocess.CompletedProcess:
        raw = json.dumps(payload).encode("utf-8")
        target = self.root / "core" / "scripts" / "presence-tick.sh"
        return subprocess.run([BASH, str(target)], input=raw, env=self.env(extra),
                              cwd=str(self.root), capture_output=True, timeout=120)

    def answer(self, payload: dict, extra: dict | None = None):
        raw = json.dumps(payload).encode("utf-8")
        env = dict(os.environ)
        env.update(self.env(extra or {}))
        env["HOOK_PATHS_FROM_FILES"] = "1"  # the dispatcher sets this when nothing in ITS environment names a path
        env.pop("MIND_AGENT", None)
        return hi.ANSWERERS["presence-tick"][1](raw, str(self.root), env)


def _post(tool: str, sid: str = SID, event: str = "PostToolUse") -> dict:
    return {"session_id": sid, "hook_event_name": event, "tool_name": tool, "cwd": "/tmp"}


def _records(path: Path) -> list:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# --------------------------------------------------------------------------- the answerer answers, and leaves what the launcher leaves


@pytest.fixture
def stage(tmp_path):
    return Stage(tmp_path)


def test_a_post_tool_call_is_answered_and_leaves_what_the_launcher_leaves(stage, tmp_path):
    payload = _post("Edit")
    # The launcher, run alone, leaves one record and a seq file.
    run = stage.run_launcher(payload)
    assert run.returncode == 0, run.stderr.decode(errors="replace")
    child = _records(stage.presence_file())
    assert len(child) == 1
    assert child[0]["agent"] == AGENT and child[0]["tool"] == "Edit" and child[0]["session_id"] == SID
    child_seq = int(stage.seq_file().read_text(encoding="utf-8").strip())

    # A second, identical scene, staged fresh, answered in the dispatcher's own process.
    fresh = Stage(tmp_path / "repo2")
    ans = fresh.answer(payload)
    assert ans is not None, "the answerer declined a call it can show"
    stdout, commit, unlike = ans
    assert stdout == b""
    commit()
    made = _records(fresh.presence_file())
    assert len(made) == 1
    assert made[0]["agent"] == AGENT and made[0]["tool"] == "Edit" and made[0]["session_id"] == SID
    assert int(fresh.seq_file().read_text(encoding="utf-8").strip()) == 1
    # The two records agree on every field the answerer decides, ts and seq excluded (a second apart is not a divergence).
    assert {k: made[0][k] for k in ("agent", "tool", "session_id", "goal_id", "phase")} == \
           {k: child[0][k] for k in ("agent", "tool", "session_id", "goal_id", "phase")}


def test_the_answerer_leaves_nothing_when_it_is_not_used(stage):
    payload = _post("Edit")
    ans = stage.answer(payload)
    assert ans is not None
    # commit NOT called: nothing on disk, the child's job.
    assert not stage.presence_file().exists()
    assert not stage.seq_file().exists()


# --------------------------------------------------------------------------- the answerer declines what it cannot show


@pytest.mark.parametrize("payload", [
    _post("Bash", event="PreToolUse"),          # a liveness carrier the answerer does not reproduce
    {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": ""},   # empty tool_name
    {"session_id": SID, "hook_event_name": "PostToolUse"},                      # no tool_name
    {"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "Read"},  # a tick, not a record
    {"hook_event_name": "PostToolUse", "tool_name": "Read"},                    # no session id
    {"session_id": "not-a-uuid", "hook_event_name": "PostToolUse", "tool_name": "Read"},
])
def test_the_answerer_declines_a_call_it_cannot_show(stage, payload):
    assert stage.answer(payload) is None


def test_two_bindings_for_one_session_are_declined(stage):
    stage.bind(SID, "bravo")  # a second binding for the same session
    assert stage.answer(_post("Edit")) is None


def test_an_agent_named_in_the_environment_is_left_to_the_child(stage):
    # The dispatcher sets HOOK_PATHS_FROM_FILES only when nothing in ITS environment names an agent; an MIND_AGENT is a decline.
    payload = _post("Edit")
    raw = json.dumps(payload).encode("utf-8")
    env = dict(os.environ)
    env.update(stage.env())
    env["HOOK_PATHS_FROM_FILES"] = "1"
    env["MIND_AGENT"] = AGENT
    assert hi.ANSWERERS["presence-tick"][1](raw, str(stage.root), env) is None