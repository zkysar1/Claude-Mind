"""Pin: every spawn the loop driver asks for is a distinct task batch, per goal and per attempt.

The driver writes each step's prompt to a FILE and asks the parent to spawn sub-agents that read it.
The file changes per goal, but the prompt text did not, so goal 2's batch was byte-identical to goal 1's.
Zak Code (ADR-0382) answers an identical task batch in the same turn with a pointer to the earlier
result instead of running it, and the driver's Stop-hook block keeps the turn, so goal 2 onward and
every redo were silently skipped. Each prompt now names its goal and attempt.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "aspirations-driver.py"


def _load():
    spec = importlib.util.spec_from_file_location("aspirations_driver", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DRIVER = _load()


def _step(capsys) -> list[str]:
    """Run one Stop-hook step; return the spawn prompts the block reason asks the parent to send."""
    assert DRIVER.main() == 0
    reason = json.loads(capsys.readouterr().out)["reason"]
    return re.findall(r"`(Read the file [^`]*)`", reason)


def _setup(tmp_path, monkeypatch) -> Path:
    agent_dir = tmp_path / "agents" / "a1"
    session = agent_dir / "session"
    session.mkdir(parents=True)
    state = {"goals": [{"id": "g-1", "topic": "first topic"}, {"id": "g-2", "topic": "second topic"}], "n": 3}
    (session / "driver-state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setenv("HOOK_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("HOOK_AGENT", "a1")
    return tmp_path  # the workspace root (agent_dir.parent.parent)


def _facts(ws: Path) -> None:
    (ws / "findings.json").write_text(json.dumps({"facts": ["one", "two", "three"]}), encoding="utf-8")


def test_each_goal_and_attempt_spawns_a_distinct_batch(tmp_path, monkeypatch, capsys):
    ws = _setup(tmp_path, monkeypatch)
    batches = []

    batches.append(_step(capsys))  # g-1 execute, attempt 1
    batches.append(_step(capsys))  # g-1 synthesize
    _facts(ws)
    batches.append(_step(capsys))  # g-1 verify
    (ws / "verdict.json").write_text(json.dumps({"score": 2}), encoding="utf-8")
    batches.append(_step(capsys))  # judge failed -> g-1 execute, attempt 2 (redo)
    batches.append(_step(capsys))  # g-1 synthesize, attempt 2
    _facts(ws)
    batches.append(_step(capsys))  # g-1 verify, attempt 2
    (ws / "verdict.json").write_text(json.dumps({"score": 5}), encoding="utf-8")
    batches.append(_step(capsys))  # encoded -> g-2 execute, attempt 1

    assert [len(b) for b in batches] == [3, 1, 1, 3, 1, 1, 3]
    keys = [tuple(b) for b in batches]
    assert len(set(keys)) == len(keys), "two spawn steps asked for the same task batch"
    assert all("(goal g-1, attempt 1)" in p for p in batches[0])
    assert all("(goal g-1, attempt 2)" in p for p in batches[3])
    assert all("(goal g-2, attempt 1)" in p for p in batches[6])
