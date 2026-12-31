"""test_person_ask_hook.py — the line a model call carries while a person's message waits ().

The runtime's PreLLMCall hook runs core/scripts/person-ask-hook.sh before every model call of an embedded Mind, with the
lifecycle payload on stdin, and neither a session id nor an agent name in it or in the environment. It puts what the
hook prints in front of that call. The hook is declared in the tracked .zakcode/settings.json, which Claude Code never
reads.

Subprocess tests run the real wrapper and module in a throwaway workspace laid out as a vessel lays it, in the
environment the harness gives a hook (guard-1742): no MIND_AGENT, the payload on stdin.

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_person_ask_hook.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
HOOK = CORE_SCRIPTS / "person-ask-hook.sh"
SETTINGS = PROJECT_ROOT / ".zakcode" / "settings.json"

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))
from _bash_helpers import BASH  # noqa: E402
import body_manners as bm  # noqa: E402

PAYLOAD = json.dumps({"event": "PreLLMCall", "user_text": "/aspirations loop", "cwd": ".", "iteration": 3,
                      "message_count": 12})
HEARD = json.dumps({"type": "user", "message": {"role": "user", "content": [
    {"type": "text", "text": "[user message \u2014 arrived mid-task]\nwhat did you see today?"}]}})
LOOKED = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
    {"type": "tool_use", "id": "t1", "name": "Bash",
     "input": {"command": "bash core/scripts/retrieve.sh --category today --depth shallow"}}]}})


def _workspace(base: Path, rows, body=True):
    root = base / "mind"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("body_manners.py", "_paths.py", "_path_helpers.py", "_python_launcher.sh", "person-ask-hook.sh"):
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    if body:
        (base / "bin").mkdir()
        (base / "bin" / "body.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    session = root / "agents" / "zed" / "session"
    session.mkdir(parents=True)
    (session / "running-session-id").write_text("s-1\n", encoding="utf-8")
    home = root / ".zakcode" / "transcripts"
    home.mkdir(parents=True)
    (home / "s-1.jsonl").write_text("".join(row + "\n" for row in rows), encoding="utf-8")
    return root


def _call(root: Path, payload=PAYLOAD):
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_AGENT", "MIND_AGENT_DIR", "MIND_AGENT", "MIND_SID", "ZAKCODE_HOME", "PYTHONPATH")}
    env.update(CLAUDE_PROJECT_DIR=str(root), HOME=str(root.parent), STORAGE_BACKEND="local")
    return subprocess.run([BASH, str(root / "core" / "scripts" / "person-ask-hook.sh")], input=payload, cwd=str(root),
                          env=env, capture_output=True, text=True, timeout=60)


def test_a_waiting_message_prints_the_ask(tmp_path):
    proc = _call(_workspace(tmp_path, [HEARD]))
    assert (proc.returncode, proc.stdout) == (0, bm.PERSON_ASK + "\n"), proc.stderr


def test_a_lookup_since_the_message_prints_nothing(tmp_path):
    proc = _call(_workspace(tmp_path, [HEARD, LOOKED]))
    assert (proc.returncode, proc.stdout) == (0, ""), proc.stderr


def test_without_a_body_it_prints_nothing(tmp_path):
    proc = _call(_workspace(tmp_path, [HEARD], body=False))
    assert (proc.returncode, proc.stdout) == (0, ""), proc.stderr


def test_the_agent_whose_session_started_last_is_the_mind(tmp_path):
    root = _workspace(tmp_path, [HEARD])
    stale = root / "agents" / "old" / "session" / "running-session-id"
    stale.parent.mkdir(parents=True)
    stale.write_text("s-0\n", encoding="utf-8")
    os.utime(stale, (1, 1))
    proc = _call(root)
    assert proc.stdout == bm.PERSON_ASK + "\n", proc.stderr


def test_a_broken_install_costs_the_call_nothing(tmp_path):
    root = _workspace(tmp_path, [HEARD])
    (root / "core" / "scripts" / "body_manners.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    proc = _call(root, payload="not json")
    assert (proc.returncode, proc.stdout) == (0, ""), proc.stderr


def test_the_tracked_settings_declare_this_hook():
    # The runtime reads .zakcode/settings.json; Claude Code never does, so a Claude Code session is unchanged.
    hooks = json.loads(SETTINGS.read_text(encoding="utf-8"))["hooks"]
    commands = [h["command"] for entry in hooks["PreLLMCall"] for h in entry["hooks"]]
    assert commands == ['bash "$CLAUDE_PROJECT_DIR"/core/scripts/person-ask-hook.sh']
    assert HOOK.is_file() and os.access(HOOK, os.X_OK)
