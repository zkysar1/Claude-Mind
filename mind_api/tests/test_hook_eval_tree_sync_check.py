"""tree-sync-check on the daemon fast path: the byte-compat table, the declines, the failures ( u32).

tree-sync-check.sh runs after every Write, Edit and MultiEdit. For every written file it chains uncommitted-edits-record.sh, which appends
one row to the agent's uncommitted-edits.jsonl when the file is a neutral path; for a knowledge-tree node only, it then runs Layer A (the
front-matter sync) and the index advisory. The endpoint serves every call that is not a tree node, by appending the row the script
appends, and declines a tree node before it writes anything. What is left to go wrong is the seam, and that is what this file pins:

  1. The table. Every call runs through the REAL script chain (staged, hop off, in the environment the harness gives a PostToolUse
     hook, reading the team-state row with the staged _executing_goal.py) and through the endpoint over the same project. The log must
     come out byte for byte the same, but for the time stamp, which must be a clock reading of the moment in both.
  2. The declines. A tree node, and every call the handler cannot read the way the script does, is answered 409 with nothing written.
  3. The failures. A log that cannot be written is the script's `|| true`: a silent pass, not an error.
  4. The goal id. Both name the goal of the session that made the edit, by the rule in _executing_goal.py: its own in_flight_bodies
     row, else the loop's in_flight when it is the session the loop runs in (running-session-id), else none (g-378-18813).
  5. The launcher. The REAL tree-sync-check.sh and _hook_eval.sh run in a project root the in-thread daemon serves, with a python3
     shim that logs every launch: a served call starts no interpreter, and every other outcome runs the body once.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import types
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Union

import pytest

from mind_api.src.endpoints import hooks_eval as he

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="drives .sh files and a python shim through bash with a Windows path (guard-1040)")

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _team_state  # noqa: E402
import hook_registry  # noqa: E402

AGENT = "alpha"
SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
HOOK = ("tree-sync-check", "PostToolUse")
SILENT = ('{"ok": true, "hook_id": "tree-sync-check", "event": "PostToolUse", '
          '"decision": "pass", "exit_code": 0, "stdout": "", "stderr": ""}')
WRAPPER_FILES = ("tree-sync-check.sh", "uncommitted-edits-record.sh", "_executing_goal.py", "_team_state.py", "_yaml_load.py", "_hook_eval.sh",
                 "_paths.sh", "_platform.sh", "_python_launcher.sh", "_hook_stdin.sh")
LOG = Path("agents") / AGENT / "session" / "uncommitted-edits.jsonl"
FRACTIONAL_MTIME = 1_700_000_000.9
TS = re.compile(rb'"edit_ts":"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)"')

_SHIM = """#!/bin/sh
case "$1" in
    -c) echo "LAUNCH -c" >> "$SHIM_LOG" ;;
    *) echo "LAUNCH $1 $2" >> "$SHIM_LOG" ;;
esac
exec "$REAL_PYTHON" "$@"
"""

# What stands in for Layer A: it records that the body reached it and prints nothing, as a healthy sync does.
_LAYER_A = """import os, sys
with open(os.environ["LAYER_A_LOG"], "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
"""


# --- the staged world --------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _utc_and_fresh_memo(monkeypatch):
    """The script's `date` runs with TZ=UTC (the harness's env), so this process's clock must read the same; the goal-id memo is the
    process's, and the in-thread daemon is this process."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    he._goal_ids.clear()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def world(running_daemon, tmp_path):
    """The daemon's project root with the real script chain staged in it, one agent, one bound session, a team-state file."""
    root, port = running_daemon
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in WRAPPER_FILES:
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
        (scripts / name).chmod(0o755)
    (scripts / "tree-front-matter-sync.py").write_text(_LAYER_A, encoding="utf-8")
    (root / ".claude").mkdir(exist_ok=True)
    (root / "tmp").mkdir(exist_ok=True)
    state = root / "mind_api" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text(_SHIM)
    (shim / "python3").chmod((shim / "python3").stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    w = types.SimpleNamespace(root=root, port=port, shim=shim, launch_log=tmp_path / "launch.log", layer_a_log=tmp_path / "layer-a.log",
                              outside=tmp_path / "outside")
    w.outside.mkdir()
    _bind(w, SID)
    # _paths.sh writes core/scripts/.platform-memo.sh the first time it is sourced in a root: do it now, outside any measured call
    subprocess.run(["bash", "-c", 'source "$1" 2>/dev/null', "_", str(scripts / "_paths.sh")], env=_env(w),
                   capture_output=True, timeout=60)
    return w


def _bind(w, sid: str) -> None:
    bound = w.root / "agents" / AGENT / "sessions" / sid
    bound.mkdir(parents=True, exist_ok=True)
    (bound / "binding.yaml").write_text(
        f"session_id: {sid}\nagent: {AGENT}\nmode: autonomous\nstarted_at: '2026-10-19T10:00:00'\nstarted_by: claude-code\n",
        encoding="utf-8")


def _env(w, extra: Optional[dict] = None) -> dict:
    """What the harness gives a PostToolUse hook: PATH, HOME, locale, TZ; no MIND_* and no PROJECT_ROOT (guard-1742)."""
    env = {"PATH": f"{w.shim}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"), "LANG": "C.UTF-8", "TZ": "UTC",
           "SHIM_LOG": str(w.launch_log), "LAYER_A_LOG": str(w.layer_a_log), "REAL_PYTHON": sys.executable,
           "TMPDIR": str(w.root / "tmp")}
    env.update(extra or {})
    return env


def _put(w, rel: str, content: Union[str, bytes] = "x = 1\n") -> Path:
    p = w.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


def _loop_session(w, sid: Optional[str]) -> None:
    """The session the agent's loop runs in on this box (agents/<agent>/session/running-session-id), or no loop here (None)."""
    p = w.root / "agents" / AGENT / "session" / "running-session-id"
    if sid is None:
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(sid + "\n", encoding="utf-8")


def _goal(w, goal_id, loop: Optional[str] = SID, bodies: Optional[dict] = None) -> None:
    """The agent's team-state row: the loop's in_flight.goal_id, or no in-flight goal at all (None), and an in_flight_bodies row per
    session in `bodies` (session id -> goal id, None for a row that names none). `loop` is the session the loop runs in: SID, so a
    call from SID is the loop's own unless a test says otherwise. A fresh inode and a fresh mtime each time."""
    doc = "agent_status:\n  %s:\n    last_active: '2026-10-31T10:00:00'\n" % AGENT
    if goal_id is not None:
        doc += "    in_flight:\n      goal_id: %s\n" % json.dumps(goal_id)
    if bodies:
        doc += "    in_flight_bodies:\n"
        for sid, body_goal in bodies.items():
            doc += "      %s:\n        goal_id: %s\n" % (json.dumps(sid), json.dumps(body_goal))
    p = w.root / "world" / "team-state.yaml"
    tmp = p.with_suffix(".new")
    tmp.write_text(doc, encoding="utf-8")
    os.replace(tmp, p)
    _loop_session(w, loop)
    he._goal_ids.clear()


# --- the two ways to make a call ---------------------------------------------------------------------------

def _doc(tool: str = "Write", sid: str = SID, **tool_input) -> dict:
    """The document the harness writes for a PostToolUse[Write|Edit|MultiEdit] call: "session_id" first."""
    return {"session_id": sid, "transcript_path": f"/root/.claude/projects/-opt-x/{sid}.jsonl", "cwd": "/opt/x",
            "permission_mode": "bypassPermissions", "hook_event_name": "PostToolUse", "tool_name": tool,
            "tool_input": tool_input, "tool_response": {"type": "update", "filePath": tool_input.get("file_path")},
            "tool_use_id": "toolu_01ABCDEFGH"}


def _compact(d: dict) -> bytes:
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _envelope(payload: dict, **over) -> dict:
    env = {"v": 1, "agent": AGENT, "sid": payload.get("session_id") or SID, "cwd": "/opt/x", "event": "PostToolUse",
           "hook_id": "tree-sync-check", "payload": payload}
    env.update(over)
    return env


def _post(port: int, env: dict):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/hooks/eval", data=json.dumps(env).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _script(w, root: Optional[Path] = None) -> str:
    return str((root or w.root) / "core" / "scripts" / "tree-sync-check.sh")


def _run_wrapper(w, doc_bytes: bytes, extra: Optional[dict] = None, root: Optional[Path] = None):
    """The REAL script, hop off by default: HOOKS_DAEMON_ENABLED=0 is the one-flag rollback and the arm every comparison needs."""
    w.launch_log.write_text("")
    env = _env(w, {"HOOKS_DAEMON_ENABLED": "0", **(extra or {})})
    return subprocess.run(["bash", _script(w, root)], env=env, cwd=str(w.root), capture_output=True, input=doc_bytes, timeout=120)


def _log(w) -> bytes:
    p = w.root / LOG
    return p.read_bytes() if p.is_file() else b""


def _clear_log(w) -> None:
    (w.root / LOG).unlink(missing_ok=True)


def _stamped(raw: bytes) -> bytes:
    """The log with each time stamp replaced by a fixed word, after checking it is a reading of this moment (UTC, naive)."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    for m in TS.finditer(raw):
        at = datetime.datetime.strptime(m.group(1).decode(), "%Y-%m-%dT%H:%M:%S")
        assert abs((now - at).total_seconds()) < 60, f"edit_ts {at} is not a reading of {now}"
    return TS.sub(b'"edit_ts":"T"', raw)


def _quiet_stderr(raw: bytes) -> bool:
    """Empty, or only the notes _paths.sh makes when no agent is named, which the harness does not do for a hook."""
    return all(ln.startswith(b"[_paths] ") for ln in raw.splitlines())


def _launches(w) -> list:
    return [ln[len("LAUNCH "):] for ln in w.launch_log.read_text().splitlines() if ln.startswith("LAUNCH ")]


# --- 1. the table --------------------------------------------------------------------------------------------

@dataclass
class Scn:
    name: str
    path: Callable            # world -> the file_path the payload carries
    files: dict = field(default_factory=dict)         # path under the root -> text or bytes, made before the call
    rows: int = 1             # the rows the script appends, and the endpoint must append
    goal: Optional[str] = None
    tool: str = "Write"


def _root_path(rel: str) -> Callable:
    return lambda w: str(w.root / rel)


SCENARIOS = [
    Scn("a framework file", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x = 1\n"}),
    Scn("a file at the top level", _root_path("notes.md"), {"notes.md": "n\n"}),
    Scn("a rule file under .claude", _root_path(".claude/rules/r.md"), {".claude/rules/r.md": "r\n"}),
    Scn("a file under a hidden data directory", _root_path(".data-store/world/x.md"), {".data-store/world/x.md": "w\n"}),
    Scn("a name with a space", _root_path("core/a b.py"), {"core/a b.py": "a\n"}),
    Scn("a name with a double quote", _root_path('core/q"q.py'), {'core/q"q.py': "q\n"}),
    Scn("a name with a single quote and a dollar sign", _root_path("core/it's $HOME.py"), {"core/it's $HOME.py": "q\n"}),
    Scn("a non-ASCII name", _root_path("core/\u00e9\u4e2d.py"), {"core/\u00e9\u4e2d.py": "u\n"}),
    Scn("a dot-dot segment kept as typed", lambda w: f"{w.root}/core/../notes2.md", {"notes2.md": "n\n", "core/keep": ""}),
    Scn("a directory", _root_path("core/dir1"), {"core/dir1/f": "d\n"}),
    Scn("a symlink to a file", _root_path("core/link.py"), {"core/target.py": "t\n"}),
    Scn("a broken symlink", _root_path("core/broken.py"), {}, rows=0),
    Scn("a file that does not exist", _root_path("core/never-made.py"), {}, rows=0),
    Scn("a file of the edit tool, MultiEdit", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x = 1\n"}, tool="MultiEdit"),
    Scn("a file of the edit tool, Edit", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x = 1\n"}, tool="Edit"),
    Scn("the agent's own private file", _root_path("agents/alpha/session/x.txt"), {"agents/alpha/session/x.txt": "p\n"}, rows=0),
    Scn("another agent's file", _root_path("agents/bravo/x.md"), {"agents/bravo/x.md": "p\n"}, rows=0),
    Scn("a file under world/", _root_path("world/notes/x.md"), {"world/notes/x.md": "w\n"}, rows=0),
    Scn("a file under meta/", _root_path("meta/x.md"), {"meta/x.md": "m\n"}, rows=0),
    Scn("a file named world, not under world/", _root_path("worldview.md"), {"worldview.md": "w\n"}),
    Scn("a file outside the project root", lambda w: str(w.outside / "x.txt"), {}, rows=0),
    Scn("a double slash after the root", lambda w: f"{w.root}//core/z.py", {"core/z.py": "z\n"}, rows=0),
    Scn("an empty file_path", lambda w: "", {}, rows=0),
    Scn("a goal in flight", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x\n"}, goal="g-12-3"),
    Scn("a goal id with a double quote in it", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x\n"}, goal='g-1"2'),
    Scn("a goal id with a backslash in it", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x\n"}, goal="g-1\\2"),
    Scn("a goal id spelled null", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x\n"}, goal="null"),
    Scn("a non-ASCII goal id", _root_path("core/scripts/z.py"), {"core/scripts/z.py": "x\n"}, goal="g-\u00e9-1"),
]


def _call(w, scn: Scn, sid: str = SID) -> dict:
    return _doc(scn.tool, sid=sid, file_path=scn.path(w), **({"edits": [{"old_string": "a", "new_string": "b"}]}
                                                                if scn.tool == "MultiEdit" else {}))


def _stage(w, scn: Scn) -> None:
    for rel, content in scn.files.items():
        if rel.endswith("/") or content == "" and rel.endswith("keep"):
            (w.root / rel).parent.mkdir(parents=True, exist_ok=True)
            continue
        _put(w, rel, content)
    if scn.name == "a symlink to a file":
        (w.root / "core" / "link.py").symlink_to(w.root / "core" / "target.py")
    if scn.name == "a broken symlink":
        (w.root / "core").mkdir(exist_ok=True)
        (w.root / "core" / "broken.py").symlink_to(w.root / "core" / "gone.py")
    # a modification time that is not a whole second, so that truncating it and rounding it are told apart on every run
    for rel in scn.files:
        p = w.root / rel
        for q in (p, *p.parents):
            if q == w.root:
                break
            if q.exists():
                os.utime(q, (FRACTIONAL_MTIME, FRACTIONAL_MTIME))
    _goal(w, scn.goal)


@pytest.mark.parametrize("scn", SCENARIOS, ids=lambda s: s.name)
def test_a_call_that_is_not_a_tree_node_leaves_the_log_the_script_leaves(world, scn):
    _stage(world, scn)
    doc = _call(world, scn)
    # the script, as the harness runs it
    _clear_log(world)
    cp = _run_wrapper(world, _compact(doc))
    assert cp.returncode == 0 and cp.stdout == b"" and _quiet_stderr(cp.stderr), (cp.stdout, cp.stderr)
    script_rows = _stamped(_log(world))
    assert script_rows.count(b"\n") == scn.rows, script_rows
    # the endpoint, over the same project
    _clear_log(world)
    status, body = _post(world.port, _envelope(doc))
    assert status == 200 and body.decode() == SILENT, (status, body)
    assert _stamped(_log(world)) == script_rows
    # a second call is a second row, as it is for the script
    status, body = _post(world.port, _envelope(doc))
    assert status == 200 and _stamped(_log(world)) == script_rows * 2


def test_the_row_is_the_scripts_for_a_framework_file_and_names_the_session_and_the_goal(world):
    _put(world, "core/scripts/z.py")
    _goal(world, "g-12-3")
    status, _ = _post(world.port, _envelope(_doc(file_path=str(world.root / "core/scripts/z.py"))))
    mtime = int((world.root / "core/scripts/z.py").stat().st_mtime)
    assert status == 200
    assert _stamped(_log(world)) == (
        '{"file":"core/scripts/z.py","mtime":%d,"edit_ts":"T","goal_id":"g-12-3","sid":"%s","rec":2}\n' % (mtime, SID)).encode()


def test_a_session_id_with_a_dot_is_dropped_from_the_row_as_it_is_by_the_script(world):
    dotted = "bbbbbbbb.1111-4111-8111-bbbbbbbbbbbb"
    _bind(world, dotted)
    _put(world, "core/scripts/z.py")
    doc = _doc(sid=dotted, file_path=str(world.root / "core/scripts/z.py"))
    _clear_log(world)
    cp = _run_wrapper(world, _compact(doc))
    assert cp.returncode == 0
    script_rows = _stamped(_log(world))
    assert script_rows.endswith(b'"sid":"","rec":2}\n')
    _clear_log(world)
    status, _ = _post(world.port, _envelope(doc))
    assert status == 200 and _stamped(_log(world)) == script_rows


def test_a_file_whose_modification_time_is_the_epoch_is_not_recorded_by_the_script_or_the_endpoint(world):
    z = _put(world, "core/z.py")
    os.utime(z, (0, 0))
    doc = _doc(file_path=str(z))
    cp = _run_wrapper(world, _compact(doc))
    assert cp.returncode == 0 and _log(world) == b""
    status, body = _post(world.port, _envelope(doc))
    assert status == 200 and body.decode() == SILENT and _log(world) == b""


def test_a_log_directory_that_does_not_exist_yet_is_made_by_both(world):
    _put(world, "core/scripts/z.py")
    session = world.root / "agents" / AGENT / "session"
    shutil.rmtree(session, ignore_errors=True)
    cp = _run_wrapper(world, _compact(_doc(file_path=str(world.root / "core/scripts/z.py"))))
    assert cp.returncode == 0 and (world.root / LOG).is_file()
    shutil.rmtree(session)
    status, _ = _post(world.port, _envelope(_doc(file_path=str(world.root / "core/scripts/z.py"))))
    assert status == 200 and (world.root / LOG).is_file()


# --- the tree node: the script does both halves --------------------------------------------------------------

TREE_INDEX = "_tree" + ".yaml"


def _tree_world(w, registered: bool, where: str) -> Path:
    """A tree node under world/ (what the record skips) or under docs/ (a neutral path it logs); the index is the world's either way."""
    tree = w.root / "world" / "knowledge" / "tree"
    tree.mkdir(parents=True, exist_ok=True)
    node = (tree if where == "world" else w.root / "docs" / "knowledge" / "tree") / "t" / "node.md"
    node.parent.mkdir(parents=True, exist_ok=True)
    node.write_text("---\ntopic: t\n---\nbody\n", encoding="utf-8")
    (tree / TREE_INDEX).write_text(
        ("nodes:\n  - file: world/knowledge/tree/t/node.md\n" if registered else "nodes: []\n"), encoding="utf-8")
    return node


@pytest.mark.parametrize("where,rows", [("world", 0), ("neutral", 1)])
@pytest.mark.parametrize("registered", [True, False], ids=["registered", "unregistered"])
def test_a_tree_node_is_declined_before_anything_is_written_and_the_script_does_both_halves(world, registered, where, rows):
    node = _tree_world(world, registered, where)
    doc = _doc(file_path=str(node))
    _clear_log(world)
    status, body = _post(world.port, _envelope(doc))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body", (status, body)
    assert _log(world) == b""
    cp = _run_wrapper(world, _compact(doc))
    assert cp.returncode == 0
    # the chained record ran for the node when it is a neutral path, and Layer A reached its script, or the advisory printed
    assert _log(world).count(b"\n") == rows
    if registered:
        assert world.layer_a_log.read_text().strip().startswith("--file " + str(node))
    else:
        assert b"TREE SYNC: File 'world/knowledge/tree/t/node.md' was written but has no entry in " in cp.stdout


@pytest.mark.parametrize("path", [
    "/elsewhere/knowledge/tree/x.md", "/elsewhere/knowledge/tree/.md", "/knowledge/tree/a/b/c.md",
    "/elsewhere/knowledge/tree/x.md.md", "/elsewhere/xknowledge/tree/x.md"])
def test_every_path_the_scripts_tree_pattern_matches_is_declined(world, path):
    status, _ = _post(world.port, _envelope(_doc(file_path=path)))
    assert status == 409


@pytest.mark.parametrize("path", [
    "/elsewhere/knowledge/tree/x.mdx", "/elsewhere/knowledge/tree", "/elsewhere/knowledge/tree/x.txt", "/elsewhere/knowledge/trees/x.md",
    "/elsewhere/knowledge/tree.md", "/elsewhere/knowledge/tree/xmd", "/elsewhere/knowledge/tree/x_md"])
def test_a_path_the_scripts_tree_pattern_does_not_match_is_served(world, path):
    status, body = _post(world.port, _envelope(_doc(file_path=path)))
    assert status == 200 and body.decode() == SILENT


# --- 2. the declines -----------------------------------------------------------------------------------------

def _declined(w, payload: dict, **env_over) -> None:
    _clear_log(w)
    status, body = _post(w.port, _envelope(payload, **env_over))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body", (status, body)
    assert _log(w) == b""


@pytest.mark.parametrize("file_path", ["core/scripts/z.py", "./z.py", "C:/work/z.py", "~/z.py"])
def test_a_path_that_is_not_absolute_is_the_scripts_to_read(world, file_path):
    _declined(world, _doc(file_path=file_path))


@pytest.mark.parametrize("file_path", ["/work/a\\b.py", "/work/a\nb.py", "/work/a\tb.py", "/work/a\x7fb.py", "/work/a\x00b.py"])
def test_a_backslash_or_a_control_character_in_the_path_is_the_scripts_to_read(world, file_path):
    _declined(world, _doc(file_path=file_path))


@pytest.mark.parametrize("file_path", [123, None, ["/a"], {"a": 1}, True])
def test_a_file_path_that_is_not_a_string_is_the_scripts_to_read(world, file_path):
    _declined(world, _doc(file_path=file_path))


@pytest.mark.parametrize("tool_input", [None, [], "core/z.py", 7])
def test_a_tool_input_that_is_not_an_object_is_the_scripts_to_read(world, tool_input):
    doc = _doc()
    doc["tool_input"] = tool_input
    _declined(world, doc)


def test_a_file_name_that_is_not_text_is_the_scripts_to_read(world):
    """A name with a byte that is not UTF-8 reads as a lone surrogate here and cannot be written into the row as text."""
    raw = os.fsencode(world.root) + b"/core/\xff.py"
    os.makedirs(os.path.dirname(raw), exist_ok=True)
    with open(raw, "wb") as f:
        f.write(b"x")
    _declined(world, _doc(file_path=os.fsdecode(raw)))


def test_the_project_root_itself_as_the_path_is_the_scripts_to_read(world):
    _declined(world, _doc(file_path=f"{world.root}/"))


def test_a_payload_that_names_no_session_is_the_scripts_to_read(world):
    doc = _doc(file_path=str(_put(world, "core/z.py")))
    del doc["session_id"]
    _declined(world, doc)


def test_a_session_with_no_binding_under_the_agent_is_the_scripts_to_read(world):
    other = "cccccccc-1111-4111-8111-cccccccccccc"
    _declined(world, _doc(sid=other, file_path=str(_put(world, "core/z.py"))))


def test_a_layout_with_no_agents_parent_directory_is_the_scripts_to_read(world, monkeypatch):
    monkeypatch.setattr(he, "AGENTS_PARENT_DIR", "")
    _declined(world, _doc(file_path=str(_put(world, "core/z.py"))))


def test_a_project_reached_through_a_link_is_the_scripts_to_read_and_the_script_records_it(world, tmp_path):
    """The script's PROJECT_ROOT is the name it was started by; this process's is the real directory. A path under the link's name
    is outside the second and inside the first, so serving it as 'outside' would lose a row the script writes."""
    alias = tmp_path / "alias"
    alias.symlink_to(world.root)
    z = _put(world, "core/z.py")
    doc = _doc(file_path=f"{alias}/core/z.py")
    _clear_log(world)
    cp = _run_wrapper(world, _compact(doc), root=alias)
    assert cp.returncode == 0 and _log(world).count(b"\n") == 1, (cp.stderr, _log(world))
    assert z.is_file()
    _declined(world, doc)


def test_an_outside_path_that_does_not_resolve_into_the_root_is_served_without_a_row(world, tmp_path):
    link = tmp_path / "link-out"
    link.symlink_to(world.outside)
    (world.outside / "x.txt").write_text("x", encoding="utf-8")
    _clear_log(world)
    status, body = _post(world.port, _envelope(_doc(file_path=f"{link}/x.txt")))
    assert status == 200 and body.decode() == SILENT and _log(world) == b""


# --- 3. the failures -----------------------------------------------------------------------------------------

def test_a_session_directory_that_is_a_file_is_a_silent_pass_for_the_script_and_the_endpoint(world):
    _put(world, "core/z.py")
    session = world.root / "agents" / AGENT / "session"
    shutil.rmtree(session, ignore_errors=True)
    session.write_text("not a directory", encoding="utf-8")
    doc = _doc(file_path=str(world.root / "core/z.py"))
    cp = _run_wrapper(world, _compact(doc))
    assert cp.returncode == 0 and cp.stdout == b""
    status, body = _post(world.port, _envelope(doc))
    assert status == 200 and body.decode() == SILENT and session.read_text(encoding="utf-8") == "not a directory"


def test_a_log_that_is_a_directory_is_a_silent_pass_for_the_script_and_the_endpoint(world):
    _put(world, "core/z.py")
    (world.root / LOG).mkdir(parents=True)
    doc = _doc(file_path=str(world.root / "core/z.py"))
    cp = _run_wrapper(world, _compact(doc))
    assert cp.returncode == 0 and cp.stdout == b""
    status, body = _post(world.port, _envelope(doc))
    assert status == 200 and body.decode() == SILENT


def test_a_row_is_one_write_so_two_calls_at_once_cannot_interleave(world):
    """O_APPEND and one write(2) per row: 40 calls from 8 threads leave 40 whole rows."""
    import threading
    _put(world, "core/z.py")
    doc = _doc(file_path=str(world.root / "core/z.py"))
    errors: list = []

    def go():
        for _ in range(5):
            status, _ = _post(world.port, _envelope(doc))
            if status != 200:
                errors.append(status)

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    rows = _log(world).splitlines()
    assert not errors and len(rows) == 40
    assert all(json.loads(r)["file"] == "core/z.py" for r in rows)


def test_the_endpoint_never_writes_a_row_for_a_call_it_declines_even_when_the_file_is_a_framework_file(world):
    z = _put(world, "core/z.py")
    for bad in ({"file_path": str(z), "x": 1}, ):
        status, _ = _post(world.port, _envelope(_doc(**bad)))
        assert status == 200                                   # an extra key is none of the script's business
    assert _log(world).count(b"\n") == 1


# --- 4. the goal id --------------------------------------------------------------------------------------------

def _same_row(w, doc: dict) -> bytes:
    """The call through the script (hop off) and then through the endpoint, each into an empty log: the endpoint's log must be the
    script's byte for byte. Returns the script's row, its time stamp replaced, for the caller to assert what it names."""
    _clear_log(w)
    cp = _run_wrapper(w, _compact(doc))
    assert cp.returncode == 0 and cp.stdout == b"" and _quiet_stderr(cp.stderr), (cp.stdout, cp.stderr)
    script_rows = _stamped(_log(w))
    assert script_rows.count(b"\n") == 1, script_rows
    _clear_log(w)
    status, body = _post(w.port, _envelope(doc))
    assert status == 200 and body.decode() == SILENT, (status, body)
    assert _stamped(_log(w)) == script_rows
    return script_rows


LOOP_GOAL, OWN_GOAL = "g-1-1", "g-2-2"
OTHER = "dddddddd-1111-4111-8111-dddddddddddd"
THIRD = "eeeeeeee-1111-4111-8111-eeeeeeeeeeee"
DOTTED = "bbbbbbbb.1111-4111-8111-bbbbbbbbbbbb"

# (case, the session that edits, the session the loop runs in on this box, its in_flight_bodies rows, the goal the row must name)
ROLES = [
    ("the loop's own session", SID, SID, None, LOOP_GOAL),
    ("a chat session while the loop holds a goal", OTHER, SID, None, ""),
    ("a worker's own row while the loop holds another goal", OTHER, SID, {OTHER: OWN_GOAL}, OWN_GOAL),
    ("a worker's own row on a box with no loop", OTHER, None, {OTHER: OWN_GOAL}, OWN_GOAL),
    ("a row of its own before the loop's goal", SID, SID, {SID: OWN_GOAL}, OWN_GOAL),
    ("no loop on this box and no row of its own", SID, None, None, ""),
    ("a fan-out row that names no goal", OTHER, SID, {OTHER: None}, ""),
    ("another session's row", OTHER, SID, {THIRD: OWN_GOAL}, ""),
    ("a session id with a dot, which the script blanks before it reads", DOTTED, DOTTED, {DOTTED: OWN_GOAL}, ""),
]


@pytest.mark.parametrize("sid,loop,bodies,goal", [r[1:] for r in ROLES], ids=[r[0] for r in ROLES])
def test_the_row_names_the_goal_of_the_session_that_made_the_edit(world, sid, loop, bodies, goal):
    """The loop's in_flight is not every session's goal (). Each case is asserted twice: the script and the endpoint leave
    the same bytes, and the bytes name the goal the rule gives, so a pair that agreed on the wrong goal would fail too."""
    if sid != SID:
        _bind(world, sid)
    _goal(world, LOOP_GOAL, loop=loop, bodies=bodies)
    row = json.loads(_same_row(world, _doc(sid=sid, file_path=str(_put(world, "core/scripts/z.py")))))
    assert row["goal_id"] == goal
    assert row["sid"] == (sid if sid != DOTTED else "")


def test_a_world_script_row_names_the_goal_of_the_session_that_made_the_edit(world, tmp_path):
    """The second goal read, in the branch for a world script outside the project root (). This project's world is inside
    the root, so the script is pointed at a world outside it with MIND_WORLD and the handler is called in this process with paths
    whose world is that one: the two must leave the same row, and it must name the editing session's goal. The dotted session has a
    body row of its own, and its row still names no goal: the script blanks a dotted id before it reads the goal."""
    outside = tmp_path / "outside-world"
    script = outside / "scripts" / "w.py"
    script.parent.mkdir(parents=True)
    script.write_text("x = 1\n", encoding="utf-8")
    (outside / "team-state.yaml").write_text(
        "agent_status:\n  %s:\n    last_active: '2026-10-31T10:00:00'\n    in_flight:\n      goal_id: %s\n"
        "    in_flight_bodies:\n      %s:\n        goal_id: %s\n      %s:\n        goal_id: %s\n"
        % (AGENT, LOOP_GOAL, OTHER, OWN_GOAL, DOTTED, OWN_GOAL), encoding="utf-8")
    _loop_session(world, SID)
    _bind(world, OTHER)
    _bind(world, THIRD)
    _bind(world, DOTTED)
    agent_dir = world.root / "agents" / AGENT
    ctx = types.SimpleNamespace(paths=types.SimpleNamespace(
        world=outside, project_root=world.root, state_dir=agent_dir / "session", session_dir=lambda s: agent_dir / "sessions" / s))
    for sid, goal in ((OTHER, OWN_GOAL), (SID, LOOP_GOAL), (THIRD, ""), (DOTTED, "")):
        doc = _doc(sid=sid, file_path=str(script))
        _clear_log(world)
        cp = _run_wrapper(world, _compact(doc), {"MIND_WORLD": str(outside)})
        assert cp.returncode == 0, cp.stderr
        script_rows = _stamped(_log(world))
        _clear_log(world)
        he._goal_ids.clear()
        assert he._tree_sync_check_post_tool(ctx, _envelope(doc)) == he.PASS
        assert _stamped(_log(world)) == script_rows
        row = json.loads(script_rows)
        assert (row["file"], row["goal_id"], row["sid"], row["world_script"]) == (str(script), goal, sid if sid != DOTTED else "", True)


def test_one_remembered_row_gives_each_session_its_own_goal(world):
    """The endpoint keeps the agent's row while the two team-state files stand and picks the goal from it on every call, for the
    calling session, reading the loop's session file each time: a remembered goal would hand one session's goal to the next, and
    would miss the loop moving to another session."""
    _bind(world, OTHER)
    _bind(world, THIRD)
    _goal(world, LOOP_GOAL, bodies={OTHER: OWN_GOAL})
    z = _put(world, "core/scripts/z.py")

    def goals(*sids) -> list:
        _clear_log(world)
        for sid in sids:
            status, _ = _post(world.port, _envelope(_doc(sid=sid, file_path=str(z))))
            assert status == 200
        return [r["goal_id"] for r in _rows(world)]

    assert goals(SID, OTHER, THIRD, SID, OTHER) == [LOOP_GOAL, OWN_GOAL, "", LOOP_GOAL, OWN_GOAL]
    _loop_session(world, THIRD)                      # the loop now runs in another session; neither team-state file changed
    assert goals(SID, THIRD, OTHER) == ["", LOOP_GOAL, OWN_GOAL]


def test_a_goal_id_that_is_not_a_string_is_no_goal_for_the_script_or_the_endpoint(world):
    """team-state-read.sh printed a number as 12, which the endpoint could not reproduce, so it declined the call; the script now
    reads the row with _executing_goal.py, which takes a goal id only when it is a non-empty string, and so does the endpoint."""
    p = world.root / "world" / "team-state.yaml"
    p.write_text("agent_status:\n  %s:\n    last_active: '2026-10-31T10:00:00'\n    in_flight:\n      goal_id: 12\n" % AGENT, encoding="utf-8")
    _loop_session(world, SID)
    he._goal_ids.clear()
    row = json.loads(_same_row(world, _doc(file_path=str(_put(world, "core/z.py")))))
    assert row["goal_id"] == ""


def _row(w, text: str) -> None:
    p = _team_state.row_path(w.root / "world", AGENT)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _core(w, text: str) -> None:
    (w.root / "world" / "team-state.yaml").write_text(text, encoding="utf-8")


def _stamp(ts: str, goal: Optional[str]) -> str:
    out = "last_active: '%s'\n" % ts
    return out + ("in_flight:\n  goal_id: %s\n" % goal if goal else "")


STATES = [
    ("no team state at all", None, None, ""),
    ("a core row only", None, "agent_status:\n  alpha:\n    last_active: '2026-10-01T00:00:00'\n    in_flight:\n      goal_id: g-1-1\n", "g-1-1"),
    ("a shard only", _stamp("2026-10-01T00:00:00", "g-2-2"), None, "g-2-2"),
    ("a newer shard over a core row", _stamp("2026-10-02T00:00:00", "g-3-3"),
     "agent_status:\n  alpha:\n    last_active: '2026-10-01T00:00:00'\n    in_flight:\n      goal_id: g-9-9\n", "g-3-3"),
    ("a newer core row over a shard", _stamp("2026-10-01T00:00:00", "g-3-3"),
     "agent_status:\n  alpha:\n    last_active: '2026-10-02T00:00:00'\n    in_flight:\n      goal_id: g-4-4\n", "g-4-4"),
    ("an in_flight that is null", _stamp("2026-10-01T00:00:00", None), None, ""),
    ("an in_flight that is a string", "last_active: '2026-10-01T00:00:00'\nin_flight: none\n", None, ""),
]


@pytest.mark.parametrize("shard,core,goal", [s[1:] for s in STATES], ids=[s[0] for s in STATES])
def test_the_shard_and_the_core_row_are_read_as_the_script_reads_them(world, shard, core, goal):
    """The loop's own session (SID runs the loop): the goal is the row's in_flight, read from the shard or the core file, the newer
    of the two winning, by read_agent_row in both."""
    if shard is not None:
        _row(world, shard)
    if core is not None:
        _core(world, core)
    _loop_session(world, SID)
    he._goal_ids.clear()
    assert he._executing_goal_id(world.root / "world", AGENT, SID, world.root / "agents" / AGENT / "session") == goal
    row = json.loads(_same_row(world, _doc(file_path=str(_put(world, "core/z.py")))))
    assert row["goal_id"] == goal


def test_a_change_of_the_goal_between_two_calls_is_seen_by_the_second(world):
    z = _put(world, "core/z.py")
    for goal in ("g-1-1", "g-2-2", None, "g-3-3"):
        _goal(world, goal)
        status, _ = _post(world.port, _envelope(_doc(file_path=str(z))))
        assert status == 200 and json.loads(_log(world).splitlines()[-1])["goal_id"] == (goal or "")


# --- the pair --------------------------------------------------------------------------------------------------

def test_the_pair_is_served_and_only_for_the_event_the_hook_is_bound_to(world):
    assert HOOK in he.HOOKS
    status, body = _post(world.port, _envelope(_doc(file_path="/x/y"), event="PreToolUse"))
    assert status == 400 and json.loads(body)["error"] == "envelope_conflict"       # the payload says PostToolUse
    doc = _doc(file_path="/x/y")
    doc["hook_event_name"] = "PreToolUse"
    status, body = _post(world.port, _envelope(doc, event="PreToolUse"))
    assert status == 404 and json.loads(body)["error"] == "hook_not_served"


# --- 5. the launcher -----------------------------------------------------------------------------------------------

class _Spy:
    def __init__(self, monkeypatch):
        self.events: list = []
        original_handler, original_reject = he.HOOKS[HOOK], he._reject

        def handler(ctx, env):
            self.events.append(("handler", env["agent"], env["sid"]))
            return original_handler(ctx, env)

        def reject(status, code, detail, fields=()):
            self.events.append(("reject", status, code))
            return original_reject(status, code, detail, fields)

        monkeypatch.setitem(he.HOOKS, HOOK, handler)
        monkeypatch.setattr(he, "_reject", reject)


@pytest.fixture
def launched(world, monkeypatch):
    world.spy = _Spy(monkeypatch)
    return world


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _no_leaks(w) -> None:
    assert not list((w.root / "tmp").glob("hook-eval.*")), "a response file was left behind"


def _run_launcher(w, doc_bytes: bytes, extra: Optional[dict] = None):
    """The REAL launcher with the hop on, as the harness runs it: the payload on a pipe, the environment of a hook."""
    w.launch_log.write_text("")
    return subprocess.run(["bash", _script(w)], env=_env(w, extra), cwd=str(w.root), capture_output=True, input=doc_bytes, timeout=120)


def _rows(w) -> list:
    return [json.loads(ln) for ln in _log(w).splitlines()]


def _is_the_body(ran: list) -> bool:
    """The body parses the payload twice before it does anything else; the hop starts no interpreter."""
    return len(ran) >= 2 and ran[0] == "-c" and ran[1] == "-c"


def test_a_served_call_answers_in_the_daemon_and_starts_no_interpreter(launched):
    z = _put(launched, "core/scripts/z.py")
    _goal(launched, "g-12-3")
    proc = _run_launcher(launched, _compact(_doc(file_path=str(z))))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _launches(launched) == [], "the daemon answered, so no interpreter may have been started"
    assert launched.spy.events == [("handler", AGENT, SID)]
    assert [(r["file"], r["goal_id"], r["sid"]) for r in _rows(launched)] == [("core/scripts/z.py", "g-12-3", SID)]
    _no_leaks(launched)


def test_a_served_call_for_a_path_the_record_skips_appends_nothing_and_starts_no_interpreter(launched):
    private = _put(launched, f"agents/{AGENT}/session/x.txt")
    proc = _run_launcher(launched, _compact(_doc(file_path=str(private))))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _launches(launched) == [] and _log(launched) == b""
    assert launched.spy.events == [("handler", AGENT, SID)]
    _no_leaks(launched)


@pytest.mark.parametrize("case", ["daemon-down", "flag-off", "token-configured", "tree-node", "session-id-in-env"])
def test_every_other_outcome_runs_the_body_once(launched, case):
    z = _put(launched, "core/scripts/z.py")
    target, extra, goal = z, {}, ""
    if case == "daemon-down":
        (launched.root / "mind_api" / "state" / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")
    elif case == "flag-off":
        extra = {"HOOKS_DAEMON_ENABLED": "0"}
    elif case == "token-configured":
        extra = {"MIND_API_TOKEN": "t"}
    elif case == "tree-node":
        target = _tree_world(launched, True, "neutral")
    else:
        # a session id in the environment is not served (the launcher's guard), so the body records this worker's edit, and names
        # the goal of its in_flight_bodies row, keyed on the payload's session id
        extra, goal = {"MIND_SID": SID}, "g-77-7"
        _core(launched, "agent_status:\n  %s:\n    last_active: '2026-10-31T10:00:00'\n    in_flight_bodies:\n      %s:\n        goal_id: %s\n"
                        % (AGENT, SID, goal))
    proc = _run_launcher(launched, _compact(_doc(file_path=str(target))), extra)
    assert proc.returncode == 0 and _quiet_stderr(proc.stderr), proc
    assert _is_the_body(_launches(launched)), _launches(launched)
    assert len(_rows(launched)) == 1, "the row is made once, by the body: never by the daemon as well"
    assert _rows(launched)[0]["goal_id"] == goal and _rows(launched)[0]["sid"] == SID
    if case == "tree-node":
        assert launched.spy.events == [("handler", AGENT, SID), ("reject", 409, "needs_local_body")]
        assert launched.layer_a_log.read_text().strip().startswith("--file " + str(target)), "the body got the payload the hop had read"
    else:
        assert launched.spy.events == [], "the daemon was not asked, or never got the call"
        assert not launched.layer_a_log.exists(), "Layer A is for a knowledge-tree node only"
    _no_leaks(launched)


@pytest.mark.parametrize("marker,served", [("1", True), ("", False)], ids=["dispatched", "not-dispatched"])
def test_a_git_bash_hook_is_served_only_under_the_hook_dispatcher(launched, marker, served):
    """The launcher opts in to the hop on MSYS (): the dispatcher's marker says stdin ends, so the read cannot hang."""
    z = _put(launched, "core/scripts/z.py")
    extra = {"OSTYPE": "msys", "HOOK_DISPATCHER_STDIN_EOF": marker, "MIND_SKIP_PY_SHIM": "1"}
    proc = _run_launcher(launched, _compact(_doc(file_path=str(z))), extra)
    assert proc.returncode == 0 and _quiet_stderr(proc.stderr), proc
    assert launched.spy.events == ([("handler", AGENT, SID)] if served else []), launched.spy.events
    assert (_launches(launched) == []) is served, _launches(launched)
    assert len(_rows(launched)) == 1


def test_an_empty_stdin_is_not_served_and_the_body_runs(launched):
    """A hand run from a script or the Bash tool: nothing names an event or a session, so the daemon is not asked."""
    proc = _run_launcher(launched, b"")
    assert (proc.returncode, proc.stdout) == (0, b"") and _quiet_stderr(proc.stderr)
    assert launched.spy.events == [] and _is_the_body(_launches(launched)) and _log(launched) == b""


# --- what the launcher says about itself ----------------------------------------------------------------------

LAUNCHER = CORE_SCRIPTS / "tree-sync-check.sh"


def test_the_marker_still_names_the_file_to_the_bucket_classifier_and_says_what_changed():
    marker = LAUNCHER.read_text(encoding="utf-8").splitlines()[1]
    assert "IRREDUCIBLY LOCAL" in marker, "daemon-migration-classify.py keys on this substring"
    # no goal id among the needles: the plant strips goal ids from comments, so the shipped marker does not carry one
    for needle in ("_hook_eval.sh", "c142", "never spawns the daemon"):
        assert needle in marker, f"the marker must say the exception is bounded: {needle!r}"


def test_the_block_is_guarded_by_the_flag_and_the_session_id_and_runs_before_anything_slow():
    text = LAUNCHER.read_text(encoding="utf-8")
    at = text.index("hook_eval_try tree-sync-check PostToolUse && exit 0")
    guard = [ln for ln in text[:at].splitlines() if ln.startswith("if ")][-1]
    assert "HOOKS_DAEMON_ENABLED" in guard
    assert '-z "${MIND_SID:-}"' in guard, ("a daemon not yet restarted onto the session-keyed handler names the loop's goal for every "
                                           "session: the guard keeps what it serves no wider than it was (g-378-18813)")
    assert at < text.index('source "$SCRIPT_DIR/_paths.sh"'), "sourcing _paths.sh is the cost the hop avoids"
    assert at < text.index("input=$(cat)"), "the body must come after the hop"
    assert text.count("hook_eval_try") == 1


def test_the_events_the_launcher_claims_are_exactly_the_ones_the_daemon_serves_for_it():
    claim = re.search(r"hook_eval_try (\S+)((?: [A-Za-z]+)+)", LAUNCHER.read_text(encoding="utf-8"))
    assert claim
    hook_id, events = claim.group(1), claim.group(2).split()
    assert events and len(set(events)) == len(events)
    assert set(events) == {event for (hook, event) in he.HOOKS if hook == hook_id}


def test_the_hook_binds_the_launcher_under_each_of_the_three_write_tools():
    settings = hook_registry.effective_settings(
        json.loads((CORE_SCRIPTS.parent.parent / ".claude" / "settings.json").read_text(encoding="utf-8")))
    bound = {group["matcher"]: [h["command"] for h in group["hooks"] if "tree-sync-check.sh" in h.get("command", "")]
             for group in settings["hooks"]["PostToolUse"]}
    assert {m for m, c in bound.items() if c} == {"Write", "Edit", "MultiEdit"}, "the hook is bound to other tools than the daemon was audited for"
    assert all(c == ["bash $CLAUDE_PROJECT_DIR/core/scripts/tree-sync-check.sh"] for c in bound.values() if c), bound
