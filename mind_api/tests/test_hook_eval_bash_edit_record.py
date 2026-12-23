"""bash-edit-record on the daemon fast path: the byte-compat table, the engine seam, the declines and the launcher ( u29).

bash-edit-record.sh settles three things in bash (the agent's session dir, the cursor window, the session id) and starts
bash-edit-record.py, which calls record() in core/scripts/_bash_edit_record.py. The endpoint settles the same three from the
envelope and calls the same function, so what is left to go wrong is the SEAM, and that is what this file pins:

  1. The table. Every scenario runs through the REAL wrapper (staged, hop off, in the environment the harness gives a
     PostToolUse[Bash] hook: no MIND_* variable, the session found by its binding file; guard-1742), as the compact document
     the harness writes and as the same document spaced, and through the endpoint, over one staged world that is reset between
     the runs. The rows, the windows and the cursor must agree, and each scenario states what the wrapper's own run must have
     left, so two empty worlds cannot match by accident (guard-2903).
  2. The arguments. The handler hands record() the project root, the log, the cursor, the clock, the session, the sessions/
     directory and the window key. A spy on record() states each.
  3. The declines and the failures. A call the daemon cannot do as the wrapper does is answered 409 and leaves the world alone;
     an engine that cannot be imported is a 5xx before anything is written; an engine that raises is the wrapper's `|| true`.
  4. The launcher. The REAL bash-edit-record.sh and _hook_eval.sh run in a project root the in-thread daemon serves, with a
     python3 shim that logs every launch: a served call starts no interpreter, and every other outcome runs the body on the
     payload it was given.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import pytest

from mind_api.src.endpoints import hooks_eval as he

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="drives a .sh and a python shim through bash with a Windows path (guard-1040)")

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

import _bash_edit_record  # noqa: E402
import _bash_inflight as bif  # noqa: E402

AGENT = "alpha"
SID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
SID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
SID_DOT = "ab.cd"          # a character the bash read of the session id does not take: this id goes the unchanged way
CMD_A = "export MIND_SID=a; python3 retrieve-loop.py"
CMD_B = "export MIND_SID=b; python3 write-tests.py"
HOOK = ("bash-edit-record", "PostToolUse")
SILENT = ('{"ok": true, "hook_id": "bash-edit-record", "event": "PostToolUse", '
          '"decision": "pass", "exit_code": 0, "stdout": "", "stderr": ""}')
WRAPPER_FILES = ("bash-edit-record.sh", "bash-edit-record.py", "_bash_edit_record.py", "_bash_inflight.py",
                 "_edit_record_skip.py", "_paths.sh", "_hook_eval.sh")
ROW_TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")

_SHIM = """#!/bin/sh
case "$1" in
    -c) echo "LAUNCH -c" >> "$SHIM_LOG" ;;
    *) echo "LAUNCH $1 $2" >> "$SHIM_LOG" ;;
esac
exec "$REAL_PYTHON" "$@"
"""


# --- the staged world --------------------------------------------------------------------------------------

@pytest.fixture
def world(running_daemon, tmp_path):
    """The daemon's project root with the real wrapper, its body and helpers staged in it, one agent, two bound sessions."""
    root, port = running_daemon
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in WRAPPER_FILES:
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
        (scripts / name).chmod(0o755)
    (root / ".claude").mkdir(exist_ok=True)
    (root / "tmp").mkdir(exist_ok=True)
    state = root / "mind_api" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text(_SHIM)
    (shim / "python3").chmod((shim / "python3").stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    w = types.SimpleNamespace(root=root, port=port, shim=shim, launch_log=tmp_path / "launch.log", made=[],
                              asd=root / "agents" / AGENT / "session", sessions=root / "agents" / AGENT / "sessions")
    w.asd.mkdir(parents=True, exist_ok=True)
    for sid in (SID_A, SID_B):
        _bind(w, sid)
    # _paths.sh writes core/scripts/.platform-memo.sh the first time it is sourced in a root: do that now, so the file is
    # old news (_reset keeps it older than the cursor) and never a change the walk records
    subprocess.run(["bash", "-c", 'source "$1" 2>/dev/null', "_", str(scripts / "_paths.sh")], env=_env(w),
                   capture_output=True, timeout=60)
    return w


def _bind(w, sid: str) -> None:
    d = w.sessions / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "binding.yaml").write_text(
        f"session_id: {sid}\nagent: {AGENT}\nmode: autonomous\nstarted_at: '2026-10-19T10:00:00'\nstarted_by: claude-code\n",
        encoding="utf-8")


def _env(w, extra: dict | None = None) -> dict:
    """What the harness gives a PostToolUse[Bash] hook: PATH, HOME, locale; no MIND_* and no PROJECT_ROOT (guard-1742)."""
    env = {"PATH": f"{w.shim}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"),
           "LANG": os.environ.get("LANG", "C.UTF-8"), "TZ": "UTC", "SHIM_LOG": str(w.launch_log),
           "REAL_PYTHON": sys.executable, "TMPDIR": str(w.root / "tmp")}
    env.update(extra or {})
    return env


def _make(w, rel: str, mtime: int) -> Path:
    p = w.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# x\n", encoding="utf-8")
    os.utime(p, (mtime, mtime))
    w.made.append(p)
    return p


def _window(w, sid: str, command: str, start: float) -> str:
    d = w.sessions / sid / bif.DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    key = bif.command_key(command)
    (d / key).write_text(json.dumps({"start": start, "expires": time.time() + 600}), encoding="utf-8")
    return key


def _reset(w, base: int, cursor="") -> None:
    """Back to: the cursor a minute old (cursor='' ; None = no cursor file; other text = that text), no windows, no log, no
    scenario files, and everything staged older than the cursor."""
    for p in reversed(w.made):
        p.unlink(missing_ok=True)
    w.made.clear()
    shutil.rmtree(w.asd, ignore_errors=True)
    w.asd.mkdir(parents=True)
    if cursor is not None:
        (w.asd / ".bash-edit-cursor").write_bytes(f"{base - 60}\n".encode() if cursor == "" else
                                                   (cursor(base) if callable(cursor) else cursor).encode())
    for sd in w.sessions.iterdir():
        if sd.name in (SID_A, SID_B):
            shutil.rmtree(sd / bif.DIRNAME, ignore_errors=True)
        else:
            shutil.rmtree(sd, ignore_errors=True)
    for sub in ("core", ".claude"):
        for p in (w.root / sub).rglob("*"):
            if p.is_file() or p.is_symlink():
                os.utime(p, (base - 3600, base - 3600), follow_symlinks=False)
    memo = w.root / "core" / "scripts" / ".platform-memo.sh"
    if memo.exists():
        os.utime(memo, (base - 3000, base - 3000))


# --- the two ways to make a call ---------------------------------------------------------------------------

def _doc(sid: str, command: str, tool_input=None) -> dict:
    """The document the harness writes for a PostToolUse[Bash] call: "session_id" first."""
    return {"session_id": sid, "transcript_path": f"/root/.claude/projects/-opt-x/{sid}.jsonl", "cwd": "/opt/x",
            "permission_mode": "bypassPermissions", "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": command, "description": "d"} if tool_input is None else tool_input,
            "tool_response": {"stdout": "", "stderr": "", "interrupted": False}, "tool_use_id": "toolu_01ABCDEFGH"}


def _compact(d: dict) -> bytes:
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _spaced(d: dict) -> bytes:
    """The same document with json.dumps' default separators: the bash read of the session id declines it."""
    return json.dumps(d).encode("utf-8")


def _envelope(payload: dict, *, sid: str | None = None, **over) -> dict:
    env = {"v": 1, "agent": AGENT, "sid": sid or payload.get("session_id") or SID_A, "cwd": "/opt/x", "event": "PostToolUse",
           "hook_id": "bash-edit-record", "payload": payload}
    env.update(over)
    return env


def _post(port: int, env: dict, *, agent: str = AGENT):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/hooks/eval", data=json.dumps(env).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _run_wrapper(w, stdin: bytes, extra: dict | None = None):
    w.launch_log.write_text("")
    return subprocess.run(["bash", str(w.root / "core" / "scripts" / "bash-edit-record.sh")], input=stdin,
                          env=_env(w, extra), cwd=str(w.root), capture_output=True, timeout=120)


def _launches(w) -> list:
    return [ln[len("LAUNCH "):] for ln in w.launch_log.read_text().splitlines() if ln.startswith("LAUNCH ")]


def _effects(w, base: int) -> dict:
    """What a call left: whether the session dir is there, the rows without the clock, the windows left, whether the cursor
    moved to the call's own clock. The scan runs on the daemon's worker after the reply (g-386-03): wait for it first."""
    assert he.drain_bash_edit_worker(30), "the bash-edit-record worker did not go idle"
    log = w.asd / "uncommitted-edits.jsonl"
    rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()] if log.exists() else []
    for r in rows:
        assert ROW_TS.fullmatch(r.pop("edit_ts")), r
    rows.sort(key=lambda r: (r["file"], r["mtime"]))
    windows = {}
    for sd in sorted(w.sessions.iterdir()):
        names = sorted(x.name for x in (sd / bif.DIRNAME).iterdir()) if (sd / bif.DIRNAME).is_dir() else []
        if names:
            windows[sd.name] = names
    cur = w.asd / ".bash-edit-cursor"
    moved = None
    if cur.exists():
        try:
            moved = int(cur.read_text().strip()) >= base
        except ValueError:
            moved = False
    return {"asd": w.asd.is_dir(), "rows": rows, "windows": windows, "cursor_moved": moved}


# --- scenarios -----------------------------------------------------------------------------------------------

@dataclass
class Scn:
    name: str
    prepare: Optional[Callable] = None        # (world, base) -> None, after the reset
    sid: str = SID_A
    command: str = CMD_A
    tool_input: object = None                 # None = the usual {"command": ..., "description": ...}
    cursor: object = ""                       # '' = a minute old; None = no cursor file; text = that text; callable(base) -> text
    want_rows: list = field(default_factory=list)       # (file, sid) of the rows the call leaves, sorted by file
    want_cands: dict = field(default_factory=dict)      # file -> its candidates
    want_windows: dict = field(default_factory=dict)    # session -> window keys left
    want_cursor: object = True
    want_asd: bool = True


def _files(*specs):
    """prepare(): make each (rel, age) file, `age` seconds before the call."""
    def go(w, base):
        for rel, age in specs:
            _make(w, rel, base - age)
    return go


def _then(*steps):
    def go(w, base):
        for s in steps:
            s(w, base)
    return go


KEY_A, KEY_B = bif.command_key(CMD_A), bif.command_key(CMD_B)


def _seed_log(w, base):
    row = '{"file":"core/scripts/dup.py","mtime":%d,"edit_ts":"2026-10-19T00:00:00","goal_id":"g-x","sid":"%s"}\n'
    (w.asd / "uncommitted-edits.jsonl").write_text(row % (base - 5, SID_B), encoding="utf-8")


SCENARIOS = [
    Scn("a session dir that is not there is never made",
        prepare=lambda w, base: (shutil.rmtree(w.asd), _make(w, "core/scripts/n1.py", base - 5)), cursor=None,
        want_cursor=None, want_asd=False),
    Scn("a first run sets the cursor and records nothing", prepare=_files(("core/scripts/n2.py", 5)), cursor=None),
    Scn("a corrupt cursor is a two-minute window", cursor="not-a-number\n",
        prepare=_files(("core/scripts/in-window.py", 30), ("core/scripts/outside.py", 200)),
        want_rows=[("core/scripts/in-window.py", "")]),
    Scn("a cursor file holding only a newline is corrupt too", cursor="\n",
        prepare=_files(("core/scripts/in-window.py", 30), ("core/scripts/outside.py", 200)),
        want_rows=[("core/scripts/in-window.py", "")]),
    Scn("a cursor without a trailing newline is a cursor", cursor=lambda base: f"{base - 60}",
        prepare=_files(("core/scripts/after.py", 30), ("core/scripts/before.py", 90)),
        want_rows=[("core/scripts/after.py", "")]),
    Scn("every trailing newline is dropped from the cursor, as $(<file) drops them", cursor=lambda base: f"{base - 60}\n\n\n",
        prepare=_files(("core/scripts/after.py", 30), ("core/scripts/before.py", 90)),
        want_rows=[("core/scripts/after.py", "")]),
    Scn("a cursor with a space in it is corrupt and not trimmed", cursor=lambda base: f"{base - 60} \n",
        prepare=_files(("core/scripts/between.py", 100)), want_rows=[("core/scripts/between.py", "")]),
    Scn("a change made while this session's own command ran is credited to it, and its window is closed",
        prepare=lambda w, base: (_window(w, SID_A, CMD_A, base - 20), _make(w, "core/scripts/own.py", base - 5)),
        want_rows=[("core/scripts/own.py", SID_A)]),
    Scn("two sessions running at the file's second make it ambiguous",
        prepare=lambda w, base: (_window(w, SID_A, CMD_A, base - 20), _window(w, SID_B, CMD_B, base - 30),
                                 _make(w, "core/scripts/both.py", base - 5)),
        want_rows=[("core/scripts/both.py", "")], want_cands={"core/scripts/both.py": [SID_A, SID_B]},
        want_windows={SID_B: [KEY_B]}),
    Scn("a session running at no time of the change gets none of it",
        prepare=_files(("core/scripts/nobody.py", 5)), want_rows=[("core/scripts/nobody.py", "")]),
    Scn("a window that opened after the file's second claims nothing",
        prepare=lambda w, base: (_window(w, SID_A, CMD_A, base), _make(w, "core/scripts/early.py", base - 30)),
        want_rows=[("core/scripts/early.py", "")]),
    Scn("a row already in the log is not written again and keeps its writer",
        prepare=lambda w, base: (_make(w, "core/scripts/dup.py", base - 5), _make(w, "core/scripts/fresh.py", base - 6),
                                 _seed_log(w, base)),
        want_rows=[("core/scripts/dup.py", SID_B), ("core/scripts/fresh.py", "")]),
    Scn("the trees git ignores are not walked",
        prepare=_files(("core/logs/x.log", 5), ("core/scripts/__pycache__/x.pyc", 5), ("core/.pycache/y.pyc", 5),
                       ("core/scripts/ok.py", 5)),
        want_rows=[("core/scripts/ok.py", "")]),
    Scn("the second scan root is .claude", prepare=_files((".claude/skills/s/SKILL.md", 5)),
        want_rows=[(".claude/skills/s/SKILL.md", "")]),
    Scn("a file a second in the future is inside the slack and thirty seconds is not",
        prepare=_files(("core/scripts/soon.py", -1), ("core/scripts/later.py", -30)),
        want_rows=[("core/scripts/soon.py", "")]),
    Scn("a session id outside the charset is not written, and its window stays",
        sid=SID_DOT, command=CMD_A,
        prepare=lambda w, base: (_bind(w, SID_DOT), _window(w, SID_DOT, CMD_A, base - 20),
                                 _make(w, "core/scripts/dot.py", base - 5)),
        want_rows=[("core/scripts/dot.py", SID_DOT)], want_windows={SID_DOT: [KEY_A]}),
    Scn("a tool_input that is not an object hashes no key and closes no window",
        tool_input="not an object",
        prepare=lambda w, base: (_window(w, SID_A, CMD_A, base - 20), _make(w, "core/scripts/odd.py", base - 5)),
        want_rows=[("core/scripts/odd.py", SID_A)], want_windows={SID_A: [KEY_A]}),
]


def _check_expectations(scn: Scn, fx: dict) -> None:
    """What the scenario says the call leaves, so that two empty worlds cannot agree by accident."""
    assert [(r["file"], r["sid"]) for r in fx["rows"]] == scn.want_rows, fx
    for r in fx["rows"]:
        assert r.get("candidates") == scn.want_cands.get(r["file"]), r
    assert fx["windows"] == scn.want_windows, fx
    assert fx["cursor_moved"] is scn.want_cursor, fx
    assert fx["asd"] is scn.want_asd, fx


@pytest.mark.parametrize("scn", SCENARIOS, ids=lambda s: s.name)
def test_the_endpoint_leaves_what_the_wrapper_leaves(world, scn):
    base = int(time.time())
    doc = _doc(scn.sid, scn.command, scn.tool_input)
    wrapper_fx = {}
    for form, stdin in (("compact", _compact(doc)), ("spaced", _spaced(doc))):
        _reset(world, base, scn.cursor)
        scn_prepare(scn, world, base)
        proc = _run_wrapper(world, stdin, {"HOOKS_DAEMON_ENABLED": "0"})
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b""), (form, proc)
        wrapper_fx[form] = _effects(world, base)
    assert wrapper_fx["compact"] == wrapper_fx["spaced"], "the two forms of one document leave different worlds"
    _check_expectations(scn, wrapper_fx["compact"])

    _reset(world, base, scn.cursor)
    scn_prepare(scn, world, base)
    status, body = _post(world.port, _envelope(doc))
    assert (status, body.decode("utf-8")) == (200, SILENT), (status, body)
    assert _effects(world, base) == wrapper_fx["compact"]


def scn_prepare(scn: Scn, w, base: int) -> None:
    if scn.prepare:
        scn.prepare(w, base)


# --- the arguments the handler hands the engine --------------------------------------------------------------

@pytest.fixture
def spy(monkeypatch):
    calls: list = []

    def record(**kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(_bash_edit_record, "record", record)
    return calls


def test_the_engine_is_called_with_the_arguments_the_body_gets_from_the_wrapper(world, spy):
    base = int(time.time())
    _reset(world, base)
    t0 = int(time.time())
    status, _ = _post(world.port, _envelope(_doc(SID_A, CMD_A)))
    t1 = int(time.time())
    assert he.drain_bash_edit_worker(30)
    assert status == 200 and len(spy) == 1
    kw = spy[0]
    assert set(kw) == {"proot", "logp", "cur", "nowe", "sid", "sroot", "key"}
    assert kw["proot"] == str(world.root)
    assert kw["logp"] == str(world.asd / "uncommitted-edits.jsonl")
    assert kw["sroot"] == str(world.sessions)
    assert kw["sid"] == SID_A and kw["key"] == KEY_A
    assert kw["cur"] == base - 60 and t0 <= kw["nowe"] <= t1
    assert all(isinstance(kw[k], str) for k in ("proot", "logp", "sroot", "sid", "key"))
    assert all(type(kw[k]) is int for k in ("cur", "nowe"))
    assert int((world.asd / ".bash-edit-cursor").read_text().strip()) == kw["nowe"], "the cursor moves to the call's own clock"


def test_a_corrupt_cursor_hands_the_engine_a_window_of_two_minutes_before_now(world, spy):
    _reset(world, int(time.time()), "garbage\n")
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    assert he.drain_bash_edit_worker(30)
    assert len(spy) == 1 and spy[0]["cur"] == spy[0]["nowe"] - 120


def test_a_first_run_and_a_missing_session_dir_never_reach_the_engine(world, spy):
    _reset(world, int(time.time()), None)
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    assert he.drain_bash_edit_worker(30)                 # a scan queued by mistake would reach the spy after the reply
    assert (world.asd / ".bash-edit-cursor").is_file() and spy == []
    shutil.rmtree(world.asd)
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    assert he.drain_bash_edit_worker(30)
    assert not world.asd.exists() and spy == []


def test_the_key_is_empty_when_the_command_cannot_be_hashed(world, spy):
    _reset(world, int(time.time()))
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A, tool_input={"command": 7})))[0] == 200
    assert he.drain_bash_edit_worker(30)
    assert spy[0]["key"] == ""


def test_the_cli_and_the_endpoint_call_one_function():
    cli = (CORE_SCRIPTS / "bash-edit-record.py").read_text(encoding="utf-8")
    handler = Path(he.__file__).read_text(encoding="utf-8")
    assert "engine.record(" in cli and "os.walk" not in cli and "scandir" not in cli, "the body must hand the work to the engine"
    assert "_bash_edit_record.record(" in handler
    assert "os.walk" not in handler and "scandir" not in handler, "the handler must not carry a walk of its own"


# --- the reply does not wait for the scan () ----------------------------------------------------------

class _GatedRecord:
    """Stands in for record(): blocks every call on a gate, then runs the real one; counts the calls running at once."""

    def __init__(self, monkeypatch):
        self.real = _bash_edit_record.record
        self.gate = threading.Event()
        self.started = threading.Event()
        self.lock = threading.Lock()
        self.running = self.peak = 0
        self.calls: list = []
        monkeypatch.setattr(_bash_edit_record, "record", self)

    def __call__(self, **kwargs):
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
            self.calls.append(kwargs)
        self.started.set()
        try:
            assert self.gate.wait(30)
            return self.real(**kwargs)
        finally:
            with self.lock:
                self.running -= 1


@pytest.fixture
def gated(world, monkeypatch):
    g = _GatedRecord(monkeypatch)
    yield g
    g.gate.set()
    he.drain_bash_edit_worker(30)


def test_a_served_call_returns_before_a_slow_scan_finishes_and_its_rows_land_after(world, gated):
    base = int(time.time())
    _reset(world, base)
    _make(world, "core/scripts/changed.py", base - 5)
    status, body = _post(world.port, _envelope(_doc(SID_A, CMD_A)))
    assert (status, body.decode("utf-8")) == (200, SILENT)
    assert gated.started.wait(10), "control: the scan was started"
    assert gated.running == 1 and not (world.asd / "uncommitted-edits.jsonl").exists(), "the reply came while the scan was still held"
    assert int((world.asd / ".bash-edit-cursor").read_text().strip()) >= base, "the cursor moved before the reply"
    gated.gate.set()
    fx = _effects(world, base)                      # drains the worker first
    assert [r["file"] for r in fx["rows"]] == ["core/scripts/changed.py"]


def test_two_back_to_back_calls_never_scan_at_once_and_log_no_duplicate_rows(world, gated):
    base = int(time.time())
    _reset(world, base)
    _make(world, "core/scripts/changed.py", base - 5)
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    assert gated.started.wait(10)
    assert _post(world.port, _envelope(_doc(SID_B, CMD_B)))[0] == 200, "a call arriving while a scan runs is answered, not held"
    assert gated.running == 1 and len(gated.calls) == 1, "the second call waits behind the running scan"
    gated.gate.set()
    fx = _effects(world, base)
    assert len(gated.calls) == 2 and gated.peak == 1, "both scans ran, one at a time"
    assert [r["file"] for r in fx["rows"]] == ["core/scripts/changed.py"], "the same change is logged once"


def test_the_oldest_unscanned_cursor_is_kept_on_disk_until_the_queue_drains(world, gated):
    base = int(time.time())
    _reset(world, base)
    pending = world.asd / ".bash-edit-pending"
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    assert gated.started.wait(10)
    assert pending.read_text().strip() == str(base - 60), "a daemon exit now would leave the window named for the next call"
    gated.gate.set()
    _effects(world, base)
    assert not pending.exists()


def test_a_dead_daemons_pending_window_is_scanned_again_as_a_duplicate_never_lost(world, spy):
    base = int(time.time())
    _reset(world, base)
    (world.asd / ".bash-edit-pending").write_text(f"{base - 500}\n")
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    assert he.drain_bash_edit_worker(30)
    assert len(spy) == 1 and spy[0]["cur"] == base - 500, "the scan starts at the older cursor"
    assert int((world.asd / ".bash-edit-cursor").read_text().strip()) >= base


def test_a_worker_that_cannot_start_falls_back_to_the_inline_scan(world, spy, monkeypatch):
    _reset(world, int(time.time()))

    def refuse(*a, **k):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(he, "threading", types.SimpleNamespace(Thread=refuse))
    status, _ = _post(world.port, _envelope(_doc(SID_A, CMD_A)))
    assert status == 200 and len(spy) == 1, "the scan ran before the reply"
    assert not (world.asd / ".bash-edit-pending").exists()


def test_a_run_of_calls_is_served_by_one_worker_thread_not_a_thread_per_call(world, spy, monkeypatch):
    """A thread started and ended per call widened the daemon's RSS band past the leak the census must read (,
    test_daemon_rss_census.py): a worker whose queue drained waits for the next call, so three calls start one thread."""
    _reset(world, int(time.time()))
    started = []

    class _Counting(threading.Thread):
        def start(self):
            if self.name == "bash-edit-record":
                started.append(self.name)
            return super().start()

    monkeypatch.setattr(he.threading, "Thread", _Counting)
    for doc in (_doc(SID_A, CMD_A), _doc(SID_B, CMD_B), _doc(SID_A, CMD_A)):
        assert _post(world.port, _envelope(doc))[0] == 200
        assert he.drain_bash_edit_worker(30)
    assert len(spy) == 3, "control: every call was scanned"
    assert len(started) == 1, f"{len(started)} worker threads were started for three calls"


def test_a_call_folded_into_a_full_queue_closes_its_own_command_window(world, gated):
    """Past _BASH_EDIT_QUEUE_MAX a call widens the last queued window and gives up its own record() run, which is where a
    command's window is closed (g-386-03). The fold closes it, so the ended command is not read as a running one."""
    base = int(time.time())
    _reset(world, base)
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    assert gated.started.wait(10), "control: the first scan is held, so every later call queues"
    for _ in range(he._BASH_EDIT_QUEUE_MAX):
        assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200
    _window(world, SID_B, CMD_B, base - 30)
    assert SID_B in {sid for sid, _ in bif.open_windows(world.sessions)}, "control: the window is open before the call"
    assert _post(world.port, _envelope(_doc(SID_B, CMD_B)))[0] == 200
    assert len(he._bash_edit_workers[str(world.asd / "uncommitted-edits.jsonl")]["queue"]) == he._BASH_EDIT_QUEUE_MAX, \
        "the call folded: the queue did not grow"
    assert SID_B not in {sid for sid, _ in bif.open_windows(world.sessions)}, "the folded call left its command's window open"


def test_the_pending_file_the_cursor_and_the_queue_move_under_one_lock(world):
    """A worker whose queue drained removes the pending file under the queue's lock. A call that named its window in that file
    before it held the lock could lose it to that removal and then queue (g-386-03), so a call writes nothing until it holds it."""
    base = int(time.time())
    _reset(world, base)
    cursor = _cursor_bytes(world)
    answered: list = []
    with he._bash_edit_cv:
        t = threading.Thread(target=lambda: answered.append(_post(world.port, _envelope(_doc(SID_A, CMD_A)))[0]), daemon=True)
        t.start()
        time.sleep(0.5)
        assert answered == [], "control: the call waits for the lock"
        assert _cursor_bytes(world) == cursor and not (world.asd / ".bash-edit-pending").exists(), \
            "the call moved the cursor or named its window before it held the queue's lock"
    t.join(20)
    assert answered == [200]
    assert he.drain_bash_edit_worker(30)
    assert _cursor_bytes(world) != cursor, "control: once the lock is free the call moves the cursor"


# --- the declines and the failures ---------------------------------------------------------------------------

def _cursor_bytes(w) -> Optional[bytes]:
    p = w.asd / ".bash-edit-cursor"
    return p.read_bytes() if p.exists() else None


def test_a_payload_that_names_no_session_is_declined_and_leaves_the_world_alone(world):
    _reset(world, int(time.time()))
    before = _cursor_bytes(world)
    doc = _doc(SID_A, CMD_A)
    del doc["session_id"]
    status, body = _post(world.port, _envelope(doc, sid=SID_A))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body"
    assert _cursor_bytes(world) == before and not (world.asd / "uncommitted-edits.jsonl").exists()
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200, "control: with the session named the same call is served"
    assert _cursor_bytes(world) != before


def test_a_cursor_holding_a_nul_byte_is_declined_and_left_as_it_was(world):
    _reset(world, int(time.time()), lambda base: f"{base - 60}\0\n")
    before = _cursor_bytes(world)
    status, body = _post(world.port, _envelope(_doc(SID_A, CMD_A)))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body"
    assert _cursor_bytes(world) == before


def test_a_payload_naming_another_session_than_the_envelope_is_the_envelopes_conflict(world):
    _reset(world, int(time.time()))
    before = _cursor_bytes(world)
    status, body = _post(world.port, _envelope(_doc(SID_B, CMD_A), sid=SID_A))
    assert status == 400 and json.loads(body)["error"] == "envelope_conflict"
    assert _cursor_bytes(world) == before


def test_an_engine_that_cannot_be_imported_is_a_5xx_before_anything_is_written(world, monkeypatch):
    _reset(world, int(time.time()))
    before = _cursor_bytes(world)
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "_bash_edit_record", None)       # `import` of a module mapped to None raises ImportError
        status, body = _post(world.port, _envelope(_doc(SID_A, CMD_A)))
    assert status >= 500, (status, body)
    assert _cursor_bytes(world) == before, "the wrapper must find the cursor where it was, to run whole"
    assert _post(world.port, _envelope(_doc(SID_A, CMD_A)))[0] == 200, "control: with the engine back the same call is served"


def test_an_engine_that_raises_is_the_wrappers_or_true(world, monkeypatch):
    base = int(time.time())
    _reset(world, base)
    _make(world, "core/scripts/lost.py", base - 5)

    def boom(**kwargs):
        raise OSError("log unwritable")

    with monkeypatch.context() as m:
        m.setattr(_bash_edit_record, "record", boom)
        status, body = _post(world.port, _envelope(_doc(SID_A, CMD_A)))
    assert (status, body.decode("utf-8")) == (200, SILENT)
    assert _effects(world, base)["cursor_moved"] is True and not (world.asd / "uncommitted-edits.jsonl").exists()


@pytest.mark.skipif(not getattr(sys, "get_int_max_str_digits", lambda: 0)(), reason="this Python sets no limit on the digits of an int")
def test_a_cursor_too_long_to_read_as_a_number_is_a_5xx_with_the_cursor_untouched(world):
    _reset(world, int(time.time()), "9" * (sys.get_int_max_str_digits() + 1) + "\n")
    before = _cursor_bytes(world)
    status, _ = _post(world.port, _envelope(_doc(SID_A, CMD_A)))
    assert status >= 500 and _cursor_bytes(world) == before


def test_the_pair_is_served_for_post_tool_use_only(world):
    assert HOOK in he.HOOKS and ("bash-edit-record", "PreToolUse") not in he.HOOKS
    payload = {**_doc(SID_A, CMD_A), "hook_event_name": "PreToolUse"}
    status, body = _post(world.port, _envelope(payload, event="PreToolUse"))
    assert status == 404 and json.loads(body)["error"] == "hook_not_served"


# --- the launcher ------------------------------------------------------------------------------------------------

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


def _stage_call(w, cursor="") -> int:
    """A minute-old cursor, this session's command running 20 s ago and one framework file changed 5 s ago."""
    base = int(time.time())
    _reset(w, base, cursor)
    _window(w, SID_A, CMD_A, base - 20)
    _make(w, "core/scripts/changed.py", base - 5)
    return base


def test_a_served_call_records_in_the_daemon_and_starts_no_interpreter(launched):
    base = _stage_call(launched)
    proc = _run_wrapper(launched, _compact(_doc(SID_A, CMD_A)))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _launches(launched) == [], "the daemon answered, so no interpreter may have been started"
    assert launched.spy.events == [("handler", AGENT, SID_A)]
    fx = _effects(launched, base)
    assert [(r["file"], r["sid"]) for r in fx["rows"]] == [("core/scripts/changed.py", SID_A)]
    assert fx["windows"] == {} and fx["cursor_moved"] is True
    _no_leaks(launched)


@pytest.mark.parametrize("case", ["daemon-down", "flag-off", "token-configured", "declined"])
def test_every_other_outcome_runs_the_body_on_the_payload_it_was_given(launched, case):
    extra: dict = {}
    cursor: object = ""
    if case == "daemon-down":
        (launched.root / "mind_api" / "state" / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")
    elif case == "flag-off":
        extra = {"HOOKS_DAEMON_ENABLED": "0"}
    elif case == "token-configured":
        extra = {"MIND_API_TOKEN": "t"}
    else:
        cursor = lambda base: f"{base - 60}\0\n"                  # noqa: E731  the daemon declines a NUL; bash drops it
    base = _stage_call(launched, cursor)
    proc = _run_wrapper(launched, _compact(_doc(SID_A, CMD_A)), extra)
    assert proc.returncode == 0, proc.stderr
    ran = _launches(launched)
    assert len(ran) == 1 and ran[0].startswith("-S ") and ran[0].endswith("/core/scripts/bash-edit-record.py"), ran
    fx = _effects(launched, base)
    # the payload reached the body whole: it found the session, closed the window and credited the change
    assert [(r["file"], r["sid"]) for r in fx["rows"]] == [("core/scripts/changed.py", SID_A)], fx
    assert fx["windows"] == {} and fx["cursor_moved"] is True
    if case == "declined":
        assert launched.spy.events == [("handler", AGENT, SID_A), ("reject", 409, "needs_local_body")]
    else:
        assert launched.spy.events == []
    _no_leaks(launched)


def test_a_payload_the_bash_reader_does_not_serve_still_reaches_the_daemon_and_is_served(launched):
    """The hop reads stdin whole, whatever the key order or spacing: the bash reader of the body is not in its way."""
    base = _stage_call(launched)
    proc = _run_wrapper(launched, _spaced(_doc(SID_A, CMD_A)))
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert _launches(launched) == [] and launched.spy.events == [("handler", AGENT, SID_A)]
    assert [(r["file"], r["sid"]) for r in _effects(launched, base)["rows"]] == [("core/scripts/changed.py", SID_A)]


# --- what the launcher says about itself ----------------------------------------------------------------------

LAUNCHER = CORE_SCRIPTS / "bash-edit-record.sh"


def test_the_marker_still_names_the_file_to_the_bucket_classifier_and_says_what_changed():
    marker = LAUNCHER.read_text(encoding="utf-8").splitlines()[1]
    assert "IRREDUCIBLY LOCAL" in marker, "daemon-migration-classify.py keys on this substring"
    # no goal id among the needles: the plant strips goal ids from comments, so the shipped marker does not carry one
    for needle in ("_hook_eval.sh", "c142", "never spawns the daemon"):
        assert needle in marker, f"the marker must say the exception is bounded: {needle!r}"


def test_the_block_is_guarded_by_the_flag_and_runs_before_anything_slow():
    text = LAUNCHER.read_text(encoding="utf-8")
    at = text.index("hook_eval_try bash-edit-record PostToolUse")
    guard = [ln for ln in text[:at].splitlines() if ln.startswith("if ")][-1]
    assert "HOOKS_DAEMON_ENABLED" in guard
    assert at < text.index('source "$SCRIPT_DIR/_paths.sh"'), "sourcing _paths.sh is the cost the hop avoids"
    assert at < text.index('timeout "$_ber_tmo" cat'), "the hop reads stdin first; the body's bounded read comes after it"
    assert at < text.index('python3 -S "$SCRIPT_DIR/bash-edit-record.py"'), "the body must come after the hop"
    assert text.count("hook_eval_try") == 1


def test_the_events_the_launcher_claims_are_exactly_the_ones_the_daemon_serves_for_it():
    claim = re.search(r"hook_eval_try (\S+)((?: [A-Za-z]+)+)", LAUNCHER.read_text(encoding="utf-8"))
    assert claim
    hook_id, events = claim.group(1), claim.group(2).split()
    assert events and len(set(events)) == len(events)
    assert set(events) == {event for (hook, event) in he.HOOKS if hook == hook_id}


def test_the_engine_is_inside_the_daemon_code_boundary():
    """The handler imports core/scripts/_bash_edit_record.py: an underscore module, which the boundary lists by pattern."""
    out = subprocess.run(["bash", str(CORE_SCRIPTS / "mind-api-code-changed.sh"), "--print-pathspec"],
                         capture_output=True, timeout=60)
    lines = out.stdout.decode("utf-8").splitlines()
    assert "core/scripts/_*.py" in lines and (CORE_SCRIPTS / "_bash_edit_record.py").is_file()
