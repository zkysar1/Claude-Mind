"""tree-sync-check on the daemon fast path, with the paths a Windows harness sends ().

On Windows the PostToolUse payload carries a drive-letter file_path (C:\\... or C:/...). The record script reads it with forward slashes
and the drive as /c and logs the path relative to the project root; the endpoint declined every such payload, and the shell hop never ran
under Git Bash, so each Write/Edit/MultiEdit waited for the whole script body. These cases drive the REAL script chain through Git Bash
and the endpoint over one staged project and compare the log byte for byte, then run the real launcher with the hop on, as the hook
dispatcher runs it. test_hook_eval_tree_sync_check.py holds the POSIX table and is skipped here.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from mind_api.src.endpoints import hooks_eval as he

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="drive-letter payload paths and Git Bash are Windows")

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import BASH  # noqa: E402

AGENT = "alpha"
SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
HOOK = ("tree-sync-check", "PostToolUse")
WRAPPER_FILES = ("tree-sync-check.sh", "uncommitted-edits-record.sh", "_executing_goal.py", "_team_state.py", "_yaml_load.py", "_hook_eval.sh",
                 "_paths.sh", "_platform.sh", "_python_launcher.sh", "_hook_stdin.sh")
LOG = Path("agents") / AGENT / "session" / "uncommitted-edits.jsonl"
TS = re.compile(rb'"edit_ts":"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d"')
FRACTIONAL_MTIME = 1_700_000_000.9
_LAYER_A = 'import os, sys\nwith open(os.environ["LAYER_A_LOG"], "a") as f:\n    f.write(" ".join(sys.argv[1:]) + "\\n")\n'


@pytest.fixture
def tmp_path():
    """Outside %TEMP%, which Git Bash mounts as /tmp: a script rooted there would not match a drive-letter payload, and a repo never lives there."""
    d = Path(tempfile.mkdtemp(prefix="tsc-win-test-", dir=os.environ.get("LOCALAPPDATA") or str(Path.home())))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def world(running_daemon, tmp_path, monkeypatch):
    """The daemon's project root with the real script chain staged in it, one agent, one bound session that is the one the agent's
    loop runs in, and the loop's goal in flight: the goal both name for that session (g-378-18813)."""
    root, port = running_daemon
    monkeypatch.delenv("RUNTIME_DIR", raising=False)
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in WRAPPER_FILES:
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    (scripts / "tree-front-matter-sync.py").write_text(_LAYER_A, encoding="utf-8")     # running_daemon has written daemon.port
    bound = root / "agents" / AGENT / "sessions" / SID
    bound.mkdir(parents=True, exist_ok=True)
    (bound / "binding.yaml").write_text(f"session_id: {SID}\nagent: {AGENT}\nmode: autonomous\n", encoding="utf-8")
    (root / "world" / "team-state.yaml").write_text(
        "agent_status:\n  %s:\n    last_active: '2026-10-31T10:00:00'\n    in_flight:\n      goal_id: g-12-3\n" % AGENT, encoding="utf-8")
    (root / "agents" / AGENT / "session").mkdir(parents=True, exist_ok=True)
    (root / "agents" / AGENT / "session" / "running-session-id").write_text(SID + "\n", encoding="utf-8")
    he._goal_ids.clear()
    outside = tmp_path / "outside"
    outside.mkdir()
    return types.SimpleNamespace(root=root, port=port, layer_a_log=tmp_path / "layer-a.log", outside=outside)


def _put(w, rel: str, content: str = "x = 1\n") -> Path:
    p = w.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    os.utime(p, (FRACTIONAL_MTIME, FRACTIONAL_MTIME))          # truncating and rounding the mtime are told apart
    return p


def _spell(p: Path, how: str) -> str:
    s = str(p)                                                # C:\...\core\z.py
    return {"backslash": s, "slash": s.replace("\\", "/"), "lower-drive": s[0].lower() + s[1:]}[how]


def _doc(file_path: str, tool: str = "Edit") -> dict:
    return {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": {"file_path": file_path},
            "tool_response": {"filePath": file_path}}


def _bytes(doc: dict) -> bytes:
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _post(port: int, doc: dict):
    env = {"v": 1, "agent": AGENT, "sid": SID, "cwd": "/c/x", "event": "PostToolUse", "hook_id": "tree-sync-check", "payload": doc}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/hooks/eval", data=json.dumps(env).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _run_script(w, doc: dict, *, hop: bool = False, extra: dict | None = None):
    """The real script in a hook's environment: no MIND_*, the settings' TZ and UTF-8 variables. The path is spelled as the
    dispatcher spells it, a drive-letter project directory followed by forward slashes."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "RT_", "HOOK", "MIND_API_")) and k not in ("PROJECT_ROOT", "CLAUDE_PROJECT_DIR", "MSYS_NO_PATHCONV")}
    env.update(TZ="UTC", PYTHONUTF8="1", PYTHONIOENCODING="utf-8", RT_NO_AUTOSPAWN="1", LAYER_A_LOG=str(w.layer_a_log))
    if not hop:
        env["HOOKS_DAEMON_ENABLED"] = "0"
    env.update(extra or {})
    return subprocess.run([BASH, str(w.root) + "/core/scripts/tree-sync-check.sh"], input=_bytes(doc), env=env, cwd=str(w.root),
                          capture_output=True, timeout=600)


def _log(w) -> bytes:
    p = w.root / LOG
    return p.read_bytes() if p.is_file() else b""


def _clear_log(w) -> None:
    (w.root / LOG).unlink(missing_ok=True)


def _masked(raw: bytes) -> bytes:
    return TS.sub(b'"edit_ts":"T"', raw)


def _script_rows(w, doc: dict) -> bytes:
    _clear_log(w)
    cp = _run_script(w, doc)
    assert cp.returncode == 0, cp.stderr
    return _masked(_log(w))


def _served_rows(w, doc: dict) -> bytes:
    _clear_log(w)
    status, body = _post(w.port, doc)
    assert status == 200 and b'"decision": "pass"' in body, (status, body)
    return _masked(_log(w))


@pytest.mark.parametrize("how", ["backslash", "slash", "lower-drive"])
def test_a_drive_letter_path_gets_the_row_the_script_writes(world, how):
    z = _put(world, "core/scripts/z.py")
    doc = _doc(_spell(z, how))
    script = _script_rows(world, doc)
    mtime = int(z.stat().st_mtime)
    assert script == ('{"file":"core/scripts/z.py","mtime":%d,"edit_ts":"T","goal_id":"g-12-3","sid":"%s","rec":2}\n' % (mtime, SID)).encode()
    assert _served_rows(world, doc) == script


@pytest.mark.parametrize("rel,rows", [
    ("core/it's $HOME a.py", 1),
    ("core/é中.py", 1),
    (".claude/rules/r.md", 1),
    (f"agents/{AGENT}/session/x.txt", 0),
    ("world/notes/x.md", 0),
], ids=["space-quote-dollar", "non-ascii", "rule-file", "own-agent-file", "world-file"])
def test_a_drive_letter_path_is_recorded_or_skipped_as_the_script_does(world, rel, rows):
    doc = _doc(str(_put(world, rel)), tool="Write")
    script = _script_rows(world, doc)
    assert script.count(b"\n") == rows, script
    assert _served_rows(world, doc) == script


@pytest.mark.parametrize("make", [lambda w: str(w.outside / "x.txt"), lambda w: str(w.root / "core" / "never-made.py")],
                         ids=["outside-the-root", "no-such-file"])
def test_a_drive_letter_path_with_nothing_to_record_is_a_silent_pass(world, make):
    (world.outside / "x.txt").write_text("x", encoding="utf-8")
    doc = _doc(make(world))
    assert _script_rows(world, doc) == b""
    assert _served_rows(world, doc) == b""


def test_a_tree_node_in_windows_spelling_is_declined_and_the_script_does_both_halves(world):
    node = _put(world, "docs/knowledge/tree/t/node.md", "---\ntopic: t\n---\nbody\n")
    (world.root / "world" / "knowledge" / "tree").mkdir(parents=True, exist_ok=True)
    (world.root / "world" / "knowledge" / "tree" / ("_tree" + ".yaml")).write_text(
        "nodes:\n  - file: world/knowledge/tree/t/node.md\n", encoding="utf-8")
    doc = _doc(str(node))
    _clear_log(world)
    status, body = _post(world.port, doc)
    assert status == 409 and json.loads(body)["error"] == "needs_local_body" and _log(world) == b"", (status, body)
    assert _script_rows(world, doc).count(b"\n") == 1
    assert world.layer_a_log.read_text().strip().startswith("--file ")


def test_a_root_spelled_in_another_case_is_left_to_the_script(world):
    """Windows opens the file either way, so the endpoint must not answer 'outside' for it; the script compares the text."""
    _put(world, "core/z.py")
    doc = _doc(str(world.root).upper() + "\\core\\z.py")
    _clear_log(world)
    status, body = _post(world.port, doc)
    assert status == 409 and _log(world) == b"", (status, body)
    assert _script_rows(world, doc) == b""


@pytest.mark.parametrize("file_path", ["C:z.py", "\\\\server\\share\\x.py", "\\work\\z.py", "C:\\work\\a\tb.py"],
                         ids=["drive-relative", "unc", "rooted-no-drive", "control-character"])
def test_a_path_the_endpoint_cannot_read_as_the_script_does_is_declined(world, file_path):
    _clear_log(world)
    status, body = _post(world.port, _doc(file_path))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body" and _log(world) == b"", (status, body)


class _Spy:
    def __init__(self, monkeypatch):
        self.calls: list = []
        original = he.HOOKS[HOOK]

        def handler(ctx, env):
            self.calls.append(env["payload"]["tool_input"]["file_path"])
            return original(ctx, env)

        monkeypatch.setitem(he.HOOKS, HOOK, handler)


@pytest.mark.parametrize("extra,served", [
    ({"HOOK_DISPATCHER_STDIN_EOF": "1"}, True),
    ({"HOOK_DISPATCHER_STDIN_EOF": "1", "MSYS_NO_PATHCONV": "1"}, True),
    ({}, False),
], ids=["dispatched", "dispatched-no-pathconv", "not-dispatched"])
def test_the_launcher_hops_from_git_bash_only_under_the_dispatcher(world, monkeypatch, extra, served):
    spy = _Spy(monkeypatch)
    z = _put(world, "core/scripts/z.py")
    doc = _doc(str(z))
    _clear_log(world)
    cp = _run_script(world, doc, hop=True, extra=extra)
    assert (cp.returncode, cp.stdout) == (0, b""), cp.stderr
    assert spy.calls == ([str(z)] if served else []), (spy.calls, cp.stderr)
    assert _log(world).count(b"\n") == 1, "one row: the daemon's, or the body's, never both"
    assert json.loads(_log(world))["file"] == "core/scripts/z.py"


def test_rows_appended_at_once_are_all_whole_and_end_in_a_single_newline(tmp_path):
    log = tmp_path / "log.jsonl"

    def go(k: int) -> None:
        for i in range(250):
            he._append_row(log, ('{"w":%d,"i":%d,"pad":"%s"}\n' % (k, i, "x" * 120)).encode())

    threads = [threading.Thread(target=go, args=(k,)) for k in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    raw = log.read_bytes()
    assert b"\r" not in raw and raw.count(b"\n") == 2000
    assert sorted((r["w"], r["i"]) for r in map(json.loads, raw.splitlines())) == [(k, i) for k in range(8) for i in range(250)]
