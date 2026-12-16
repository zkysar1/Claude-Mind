"""Tests for helper-wall-gate (the advisory to a helper sub-agent that has run long while its Body waits).

Every test drives the REAL wrapper and the REAL python body, copied into a throwaway tree whose agents directory and
logs are the test's own (the body resolves both from its own location), so no test reads or writes a live marker.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
import hook_registry as hr  # noqa: E402

COPIED = ("helper-wall-gate.sh", "helper-wall-gate.py", "hook_helpers.py", "_stdio.py", "_paths.py", "_hook_bash_cheap.sh")
HELPER = "agent-7f3a"


@pytest.fixture
def tree(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in COPIED:
        shutil.copy(SCRIPTS / name, scripts / name)
    (tmp_path / "agents" / "a1" / "session").mkdir(parents=True)
    return tmp_path


def marker(tree):
    (tree / "agents" / "a1" / "session" / "helper-wall-trial").write_text("", encoding="utf-8")


def log_of(tree, agent_id=HELPER):
    return tree / "core" / "logs" / "hook-fires" / "helper-wall" / (agent_id + ".log")


def seed(tree, lines, agent_id=HELPER):
    p = log_of(tree, agent_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(x + "\n" for x in lines), encoding="utf-8")


def call(tree, agent_id=HELPER, tool="Bash", raw=None, transcript=None):
    doc = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": "ls"}, "session_id": "s-1"}
    if agent_id is not None:
        doc.update(agent_id=agent_id, agent_type="general-purpose")
    if transcript is not None:
        doc["transcript_path"] = str(transcript)
    # as_posix: the wrapper finds its siblings from its own path, split on "/", as the registry's command spells it
    proc = subprocess.run([BASH, (tree / "core" / "scripts" / "helper-wall-gate.sh").as_posix()],
                          input=raw if raw is not None else json.dumps(doc), capture_output=True, text=True,
                          timeout=60, env={**os.environ, "PROJECT_ROOT": str(tree)})
    assert proc.returncode == 0, "a hook must never exit non-zero"
    out = proc.stdout.strip()
    return json.loads(out)["hookSpecificOutput"] if out else None


def ago(minutes):
    return "c %.3f" % (time.time() - minutes * 60)


def transcript(tree, minutes_ago, pad=36000):
    """A helper transcript as the harness writes it: the first row is the handed task, its message BEFORE its
    timestamp, stamped `minutes_ago`; the second row is stamped long ago, so reading any line but the first shows."""
    p = tree / "helper.jsonl"
    stamp = datetime.datetime.fromtimestamp(time.time() - minutes_ago * 60, datetime.timezone.utc)
    first = {"type": "user", "message": {"role": "user", "content": "t" * pad},
             "timestamp": stamp.isoformat().replace("+00:00", "Z")}
    p.write_text(json.dumps(first) + "\n" + json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z"})
                 + "\n", encoding="utf-8")
    return p


def kinds(tree, agent_id=HELPER):
    return [x.split()[0] for x in log_of(tree, agent_id).read_text(encoding="utf-8").splitlines()]


def test_quiet_before_the_wall_and_the_call_is_logged(tree):
    marker(tree)
    assert call(tree) is None
    assert call(tree) is None
    assert [x.split()[0] for x in log_of(tree).read_text(encoding="utf-8").splitlines()] == ["c", "c"]


def test_a_note_past_forty_minutes_says_how_long_the_body_has_waited_and_never_blocks(tree):
    marker(tree)
    seed(tree, [ago(41)])
    hs = call(tree)
    assert hs is not None
    assert hs["permissionDecision"] == "allow" and "updatedInput" not in hs
    text = hs["additionalContext"]
    assert text.startswith("[helper wall]") and "waiting about 41 min" in text
    assert "what is still unchecked" in text and "The Body decides" in text
    assert "update_plan with an empty task list (tasks: [])" in text and "plain text with no tool call" in text


def test_no_note_without_the_trial_marker(tree):
    seed(tree, [ago(90)] + [ago(1)] * 80)
    assert call(tree) is None


def test_a_helper_already_running_when_the_gate_starts_is_timed_from_its_transcript(tree):
    marker(tree)
    hs = call(tree, transcript=transcript(tree, 50))
    assert hs is not None and "waiting about 50 min" in hs["additionalContext"]
    assert kinds(tree) == ["s", "c", "n"]


def test_the_transcript_is_read_once_per_helper(tree):
    marker(tree)
    path = transcript(tree, 10)
    assert call(tree, transcript=path) is None
    transcript(tree, 50)  # the same file now claims an older start; a helper's start must not move
    assert call(tree, transcript=path) is None
    assert kinds(tree) == ["s", "c", "c"]


def test_a_start_later_than_the_first_logged_call_never_shortens_the_wait(tree):
    marker(tree)
    seed(tree, ["s %.3f" % (time.time() - 5 * 60), ago(50)])
    hs = call(tree)
    assert hs is not None and "waiting about 50 min" in hs["additionalContext"]


@pytest.mark.parametrize("case", ["absent", "empty-path", "not-json", "json-list", "no-stamp", "future", "older-than-a-day",
                                  "first-line-past-the-read-bound"])
def test_an_unusable_transcript_falls_back_to_the_first_call(tree, case):
    marker(tree)
    path = tree / "helper.jsonl"
    if case == "absent":
        pass
    elif case == "empty-path":
        path = ""
    elif case == "not-json":
        path.write_text("not json\n", encoding="utf-8")
    elif case == "json-list":
        path.write_text('["a", "list"]\n', encoding="utf-8")
    elif case == "no-stamp":
        path.write_text('{"type": "user"}\n', encoding="utf-8")
    elif case == "future":
        transcript(tree, -10)
    elif case == "older-than-a-day":
        transcript(tree, 25 * 60)
    else:  # a valid 50-minute-old row whose stamp sits past the 4 MiB read bound must not be read
        transcript(tree, 50, pad=4 * 1024 * 1024)
    assert call(tree, transcript=path) is None
    assert kinds(tree) == ["c"]


def test_a_body_call_without_agent_id_gets_nothing(tree):
    marker(tree)
    seed(tree, [ago(90)])
    seed(tree, [ago(90)], agent_id="")  # the log an empty id would map to, so letting "" through would note here
    assert call(tree, agent_id=None) is None
    assert call(tree, agent_id="") is None


def test_the_sixtieth_call_carries_the_note_then_every_fifteenth(tree):
    marker(tree)
    seed(tree, [ago(1)] * 59)
    noted = [n for n in range(60, 91) if call(tree) is not None]
    assert noted == [60, 75, 90]


def test_after_a_time_wall_note_the_next_comes_fifteen_calls_later(tree):
    marker(tree)
    seed(tree, [ago(45)])
    noted = [n for n in range(2, 33) if call(tree) is not None]
    assert noted == [2, 17, 32]


def test_each_helper_keeps_its_own_count(tree):
    marker(tree)
    seed(tree, [ago(50)], agent_id="agent-old")
    assert call(tree, agent_id="agent-new") is None
    assert call(tree, agent_id="agent-old") is not None


def test_a_torn_line_does_not_silence_the_helper(tree):
    marker(tree)
    seed(tree, [ago(50), "c x", "n 1 x", "", "garbage"])  # the first three raise when parsed; the last is only skipped
    assert call(tree) is not None


def test_a_new_helper_sweeps_logs_untouched_for_a_day(tree):
    marker(tree)
    seed(tree, [ago(1)], agent_id="agent-stale")
    seed(tree, [ago(1)], agent_id="agent-recent")
    old = time.time() - 25 * 3600
    os.utime(log_of(tree, "agent-stale"), (old, old))
    call(tree, agent_id="agent-fresh")
    assert not log_of(tree, "agent-stale").exists()
    assert log_of(tree, "agent-recent").exists() and log_of(tree, "agent-fresh").exists()


def test_garbage_stdin_fails_open(tree):
    marker(tree)
    assert call(tree, raw="not json at all") is None
    assert call(tree, raw="") is None


def test_the_wrapper_leaves_before_python_on_a_body_call(tree):
    """The wrapper must not start python for a payload without agent_id, and must start it for one with it."""
    marker(tree)
    stub = tree / "core" / "scripts" / "helper-wall-gate.py"
    stub.write_text("import os\nopen(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'RAN'), 'w').close()\n",
                    encoding="utf-8")
    ran = tree / "core" / "scripts" / "RAN"
    call(tree, agent_id=None)
    assert not ran.exists()
    call(tree)
    assert ran.exists()


def test_the_registry_starts_it_on_a_helper_shell_call_and_never_on_a_body_call():
    reg = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
    rows = [(b["matcher"], h) for b in reg["hooks"]["PreToolUse"] for h in b["hooks"] if h["command"].endswith("/helper-wall-gate.sh")]
    assert rows == [("Bash", {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/core/scripts/helper-wall-gate.sh",
                              "timeout": 10, "needles": ['"agent_id"']})]
    spec = [c for c in hr.select_children(reg, "PreToolUse", "Bash", aliases=True) if c["command"].endswith("/helper-wall-gate.sh")]
    assert len(spec) == 1
    body = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}, "session_id": "s-1"}).encode()
    helper = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}, "session_id": "s-1", "agent_id": "a-1"}).encode()
    assert not hr.can_fire(spec[0], body) and hr.can_fire(spec[0], helper)
