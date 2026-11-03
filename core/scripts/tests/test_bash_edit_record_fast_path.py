"""bash-edit-record.sh starts one interpreter per Bash call, bounds its stdin read, and opens the edit log only when a file changed
(g-115-12620 unit u12).

The hook is a PostToolUse hook on the Bash call (83.6% of this box's tool calls) and the slowest one there, so the event takes as long
as it does: 77 ms on the live tree (plan section 17). It used to start two interpreters (one only to read the session id from the payload
and hash the command, one for the work), parse the last 1 MiB of the edit log before it knew there was anything to compare with it, and
read stdin with a bare `cat`. Now:

  * A payload the harness writes (compact JSON, "session_id" first, an id of letters, digits, `_` and `-`) is read in bash: the id is
    cut from the text, the body derives the window key from the same payload, and ONE interpreter (`python3 -S`) runs. Anything else (a
    spaced or reordered document, an id with any other character, a document that does not close) takes the interpreter every payload
    took before, unchanged.
  * stdin is read through `timeout N cat` (BASH_EDIT_RECORD_STDIN_TIMEOUT_S, default 10 s, inside the 15 s the hook is registered with;
    rb-1568, g-115-1382). Where no bound can be had (an MSYS or Cygwin host, no `timeout` on PATH, a `timeout` that cannot run `cat`)
    it reads as it always did.
  * The tail of the log is read on the first candidate and not before: almost every call changes no framework file.

Six things are pinned, because any one alone proves little:

  * AGREEMENT. Every scenario is run as the compact document the harness writes (the fast path) and as the same logical document in
    spaced form (the unchanged path). Both must leave the same rows, windows and cursor, and both must leave what the scenario says.
    The scenarios carry expected outcomes of their own, so a regression that hit both paths alike is still seen.
  * POSITIVE CONTROLS. Each scenario that must record names the row; each that must not names what stays as it was.
  * MECHANISM. A python3 shim on PATH logs every launch: the fast path starts one interpreter, `-S`, on the body; the unchanged path
    starts two; a call that has nothing to do (no cursor yet, a session bound to no agent) starts none on the fast path.
  * BOUNDED. A stdin that is held open and never reaches EOF ends the hook with rc 0 at the bound and nothing recorded, also when
    a document was cut off after its first keys. The bound is the documented variable; a value `timeout` would read as "no bound" (0)
    or cannot parse falls back to 10.
  * LAZY. The body opens the log for reading only when a file changed, and once however many changed (run in-process with `open`
    watched).
  * MUTANTS. Each load-bearing line is broken in a copy; the corpus must go red for every one.

Runs under the environment the harness gives a PostToolUse[Bash] hook (no MIND_* variables, guard-1742). POSIX only: the shims are
shell scripts. HOOK_BASELINE_REF=<commit before u12> adds a comparison with the old hook, from git.
"""
from __future__ import annotations

import builtins
import json
import os
import re
import runpy
import shutil
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))
from _bash_helpers import BASH  # noqa: E402  guard-580: never a bare "bash" argv
import _bash_inflight as bif  # noqa: E402

REAL_TIMEOUT = shutil.which("timeout")
pytestmark = [pytest.mark.skipif(os.name == "nt", reason="the python shim and the shell snippets are POSIX mechanisms"),
              pytest.mark.skipif(REAL_TIMEOUT is None, reason="the hook bounds its stdin read with coreutils `timeout`")]

HOOK = "bash-edit-record.sh"
BODY = "bash-edit-record.py"
ENGINE = "_bash_edit_record.py"     # what the body calls (u29): the same function the daemon's hook endpoint calls
STAGED = ("_paths.sh", "_bash_inflight.py", "_edit_record_skip.py", ENGINE, BODY)
AGENT = "alpha"
SID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
SID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
SID_LEGACY = "cccccccc-3333-4333-8333-cccccccccccc"
SID_UNBOUND = "eeeeeeee-5555-4555-8555-eeeeeeeeeeee"
SID_DOT = "ab.cd"          # a character the bash read does not take: this id goes the unchanged way
SID_ESCAPED = "abAcd"      # written in the payload as abAcd: the text and the id differ
CMD_A = "export MIND_SID=a; python3 retrieve-loop.py"
CMD_B = "export MIND_SID=b; python3 write-tests.py"
CMD_ODD = 'echo "é \\ \\n" && printf \'%s\\n\' "ü"\tx\nls | wc -l'     # quotes, backslashes, a tab, a newline, non-ASCII
KEY_A = bif.command_key(CMD_A)
KEY_B = bif.command_key(CMD_B)
VAR = "BASH_EDIT_RECORD_STDIN_TIMEOUT_S"

_SHIM = """#!/bin/sh
case "$1" in
    -c) echo "LAUNCH -c" >> "$SHIM_LOG" ;;
    *) echo "LAUNCH $1 $2" >> "$SHIM_LOG" ;;
esac
exec "$REAL_PYTHON" "$@"
"""
# A `timeout` that logs the bound it was given and then runs, and one that logs it and cannot run its command (reads nothing).
_TIMEOUT_LOGGING = """#!/bin/sh
echo "$1" >> "$TIMEOUT_LOG"
exec "$REAL_TIMEOUT" "$@"
"""
_TIMEOUT_FAILING = """#!/bin/sh
echo "$1" >> "$TIMEOUT_LOG"
exit 127
"""


def envelope(sid: str, command: str, stdout: str = "") -> dict:
    return {"session_id": sid, "transcript_path": f"/root/.claude/projects/-opt-x/{sid}.jsonl", "cwd": "/opt/x",
            "permission_mode": "bypassPermissions", "effort": {"level": "max"}, "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": command, "description": "d"},
            "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False},
            "tool_use_id": "toolu_01ABCDEFGHIJKLMNOPQRSTUV"}


def compact(d: dict) -> bytes:
    """How the harness writes a hook payload."""
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def spaced(d: dict) -> bytes:
    """The same document with json.dumps' default separators and ASCII escapes: the bash read declines it."""
    return json.dumps(d).encode("utf-8")


def default_docs(sid: str, command: str, stdout: str) -> dict:
    d = envelope(sid, command, stdout)
    return {"compact": compact(d), "spaced": spaced(d)}


def mutate(text: str, edits, name: str) -> str:
    for e in edits:
        if callable(e):
            new = e(text)
            assert new != text, f"mutant did not change {name}"
            text = new
        else:
            old, rep = e
            assert old in text, f"mutant text not found in {name}: {old!r}"
            text = text.replace(old, rep, 1)
    return text


@dataclass
class Run:
    rc: int
    out: str
    err: str
    launches: list


class Stage:
    """One scratch project root: the hook, its body and helpers, one agent with two bound sessions, and the shims that count what the hook starts."""

    def __init__(self, tmp: Path, label: str, patch: dict | None = None, baseline_ref: str | None = None):
        base = tmp / label
        self.base = base
        self.root = base / "root"
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        (self.root / ".claude").mkdir()
        patch = patch or {}
        for name in (HOOK, *STAGED):
            if name == HOOK and baseline_ref:
                data = subprocess.run(["git", "show", f"{baseline_ref}:core/scripts/{HOOK}"], cwd=CORE_SCRIPTS, check=True,
                                      capture_output=True).stdout.decode("utf-8")
            else:
                data = (CORE_SCRIPTS / name).read_text(encoding="utf-8")
            (scripts / name).write_text(mutate(data, patch.get(name, ()), name), encoding="utf-8")
            (scripts / name).chmod(0o755)
        a = self.root / "agents" / AGENT
        (a / "session").mkdir(parents=True)
        (a / "self.md").write_text(f"# {AGENT}\n")
        (a / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n")
        self._made: list = []
        for sid in (SID_A, SID_B):
            self.bind(sid)
        shim_dir = base / "shim"
        shim_dir.mkdir()
        self._exe(shim_dir / "python3", _SHIM)
        self.shim_dir = shim_dir
        self.launch_log = base / "launch.log"
        self.timeout_log = base / "timeout.log"
        self.tshim_dir = self._timeout_shim("tshim", _TIMEOUT_LOGGING)
        self.fshim_dir = self._timeout_shim("fshim", _TIMEOUT_FAILING)
        # _paths.sh writes core/scripts/.platform-memo.sh the first time it is sourced in a root: do that now, so the file is old news
        subprocess.run([BASH, "-c", 'source "$1" 2>/dev/null', "_", (scripts / "_paths.sh").as_posix()], env=self.env(), capture_output=True, timeout=60)

    @staticmethod
    def _exe(path: Path, text: str) -> None:
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def _timeout_shim(self, name: str, text: str) -> Path:
        d = self.base / name
        d.mkdir()
        self._exe(d / "timeout", text)
        return d

    def path_for(self, kind: str) -> str:
        """PATH for a scenario: 'logging' (a `timeout` that logs its bound and runs), 'failing' (one that cannot run its command),
        'absent' (every tool of the host's PATH except `timeout`, as symlinks)."""
        host = os.environ["PATH"]
        if kind == "logging":
            return f"{self.tshim_dir}:{self.shim_dir}:{host}"
        if kind == "failing":
            return f"{self.fshim_dir}:{self.shim_dir}:{host}"
        assert kind == "absent", kind
        farm = self.base / "nobin"
        if not farm.exists():
            farm.mkdir()
            for d in host.split(":"):
                if not os.path.isdir(d):
                    continue
                for name in sorted(os.listdir(d)):
                    src = os.path.join(d, name)
                    if name != "timeout" and not (farm / name).exists() and os.path.isfile(src) and os.access(src, os.X_OK):
                        os.symlink(src, farm / name)
        return f"{self.shim_dir}:{farm}"

    def env(self, extra=None) -> dict:
        """What the harness gives a PostToolUse[Bash] hook: PATH, HOME, locale; no MIND_* and no PROJECT_ROOT (guard-1742)."""
        e = {"PATH": f"{self.shim_dir}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"), "LANG": os.environ.get("LANG", "C.UTF-8"),
             "TZ": "UTC", "SHIM_LOG": str(getattr(self, "launch_log", self.base / "launch.log")), "REAL_PYTHON": sys.executable,
             "TIMEOUT_LOG": str(getattr(self, "timeout_log", self.base / "timeout.log")), "REAL_TIMEOUT": REAL_TIMEOUT or ""}
        e.update(extra or {})
        return e

    # -- the state a scenario sets up --
    @property
    def asd(self) -> Path:
        return self.root / "agents" / AGENT / "session"

    @property
    def log(self) -> Path:
        return self.asd / "uncommitted-edits.jsonl"

    def bind(self, sid: str) -> Path:
        d = self.root / "agents" / AGENT / "sessions" / sid
        d.mkdir(parents=True, exist_ok=True)
        (d / "binding.yaml").write_text(
            f"session_id: {sid}\nagent: {AGENT}\nmode: autonomous\nstarted_at: '2026-10-19T10:00:00'\nstarted_by: claude-code\n")
        return d

    def window(self, sid: str, command: str, start: float, key: str | None = None) -> None:
        d = self.root / "agents" / AGENT / "sessions" / sid / bif.DIRNAME
        d.mkdir(parents=True, exist_ok=True)
        (d / (key or bif.command_key(command))).write_text(json.dumps({"start": start, "expires": time.time() + 600}))

    def make(self, rel: str, mtime: int, body: str = "# x\n") -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        os.utime(p, (mtime, mtime))
        self._made.append(p)
        return p

    def seed_log(self, text: str) -> None:
        self.log.write_text(text)

    def reset(self, base: int, cursor="") -> None:
        """Back to: a minute-old cursor (cursor='' ; None = no cursor file; other text = that text), no windows, no log, no scenario
        files, and everything staged older than the cursor."""
        for p in reversed(self._made):
            p.unlink(missing_ok=True)
        self._made.clear()
        a = self.root / "agents" / AGENT
        shutil.rmtree(a / "session", ignore_errors=True)
        (a / "session").mkdir()
        if cursor is not None:
            (a / "session" / ".bash-edit-cursor").write_text(f"{base - 60}\n" if cursor == "" else cursor)
        for sd in (a / "sessions").iterdir():
            if sd.name in (SID_A, SID_B):
                shutil.rmtree(sd / bif.DIRNAME, ignore_errors=True)
            else:
                shutil.rmtree(sd, ignore_errors=True)
        shutil.rmtree(a / "victim", ignore_errors=True)
        for f in self.root.glob(".active-agent-*"):
            f.unlink()
        for sub in ("core", ".claude"):
            for p in (self.root / sub).rglob("*"):
                if p.is_file() or p.is_symlink():
                    os.utime(p, (base - 3600, base - 3600), follow_symlinks=False)
        # _paths.sh reads its platform memo only while the memo is NEWER than _paths.sh itself, and writes it again (a change to this
        # hook) when it is not: leave it newer than _paths.sh and older than the cursor
        memo = self.root / "core" / "scripts" / ".platform-memo.sh"
        if memo.exists():
            os.utime(memo, (base - 3000, base - 3000))

    # -- running and reading back --
    def run_hook(self, payload: bytes, extra_env=None) -> Run:
        self.launch_log.write_text("")
        self.timeout_log.write_text("")
        target = (self.root / "core" / "scripts" / HOOK).as_posix()
        p = subprocess.run([BASH, target], input=payload, env=self.env(extra_env), cwd=str(self.root), capture_output=True, timeout=120)
        return Run(p.returncode, self.norm(p.stdout), self.norm(p.stderr), self.launched())

    def norm(self, b: bytes) -> str:
        return b.decode("utf-8", "replace").replace(str(self.root), "<ROOT>")

    def launched(self) -> list:
        return [ln[len("LAUNCH "):] for ln in self.launch_log.read_text().splitlines() if ln.startswith("LAUNCH ")]

    def rows(self) -> list:
        return [json.loads(ln) for ln in self.log.read_text().splitlines() if ln.strip()] if self.log.exists() else []

    def effects(self, base: int) -> dict:
        """Rows (without the clock), the windows left, and whether the cursor was moved to the call's own clock."""
        rows = self.rows()
        for r in rows:
            r.pop("edit_ts", None)
        windows = {}
        for sd in sorted((self.root / "agents" / AGENT / "sessions").iterdir()):
            w = sd / bif.DIRNAME
            names = sorted(x.name for x in w.iterdir()) if w.is_dir() else []
            if names:
                windows[sd.name] = names
        cur = self.asd / ".bash-edit-cursor"
        moved = None
        if cur.exists():
            try:
                moved = int(cur.read_text().strip()) >= base
            except ValueError:
                moved = False
        return {"rows": rows, "windows": windows, "cursor_moved": moved}


def tokens(run: Run) -> list:
    """The interpreter launches of a run: C = `python3 -c ...` (the unchanged path's first), B = `python3 -S .../bash-edit-record.py`."""
    out = []
    for ln in run.launches:
        if ln == "-c":
            out.append("C")
        elif ln.startswith("-S ") and ln.endswith("/core/scripts/" + BODY):
            out.append("B")
        else:
            out.append(ln)
    return out


# =============================================================================================================================
# The corpus. Each scenario is run as the compact document (fast path) and the spaced one (unchanged path).
# =============================================================================================================================

@dataclass
class Scn:
    name: str
    prepare: object = None               # callable(stage, base) -> None
    sid: str = SID_A
    command: str = CMD_A
    stdout: str = ""
    cursor: object = ""                  # '' = a minute old; None = no cursor file; other text = that text
    docs: object = None                  # callable(sid, command, stdout) -> {"compact": bytes, "spaced": bytes}
    env: dict = field(default_factory=dict)
    want_rows: list = field(default_factory=list)       # (file, sid) of the rows this call appends, in order
    want_cands: dict = field(default_factory=dict)      # index of an appended row -> its candidates
    want_windows: dict = field(default_factory=dict)    # session -> window keys left
    want_cursor: object = True
    launches: tuple = (("B",), ("C", "B"))              # the compact form's, then the spaced form's
    post: object = None                  # callable(stage) -> list of problems


def _all(*fs):
    def go(st, base):
        for f in fs:
            f(st, base)
    return go


def _own(st, base):
    st.window(SID_A, CMD_A, base - 20)


def _chg(rel: str, age: int = 5):
    return lambda st, base: st.make(rel, base - age)


def _big_log(st, base):
    row = '{"file":"core/scripts/%s.py","mtime":%d,"edit_ts":"2026-10-19T00:00:00","goal_id":"g-x","sid":"%s"}\n'
    pad_row = '{"file":"core/scripts/pad-%06d.py","mtime":%d,"edit_ts":"2026-08-01T00:00:00","goal_id":"","sid":""}\n'
    pad = "".join(pad_row % (i, base - 9_000_000 - i) for i in range((1 << 20) // len(pad_row % (0, base)) + 2000))
    assert len(pad) > (1 << 20) + 100_000, "the padding must outgrow the window it pushes a row out of"
    st.seed_log(row % ("far", base - 3, SID_A) + pad + row % ("near", base - 3, SID_A))
    st.make("core/scripts/far.py", base - 3)
    st.make("core/scripts/near.py", base - 3)
    _own(st, base)


def _logged(st, base):
    st.seed_log('{"file":"core/scripts/mine.py","mtime":%d,"edit_ts":"2026-10-19T00:00:00","goal_id":"","sid":"%s"}\n' % (base - 5, SID_A))
    st.make("core/scripts/mine.py", base - 5)
    st.make("core/scripts/other.py", base - 4)
    _own(st, base)


IGNORED = ["core/logs/hook-fires/gate", "core/.pycache/opt/x/_mod.cpython-312.pyc", "core/scripts/tests/_tmp_case/t/repo/self.md",
           ".claude/.history/snapshots/s/SKILL.md/2026-10-02_alpha.yaml", ".claude/worktrees/wt1/core/scripts/copy.py"]


def _ignored(st, base):
    for rel in IGNORED:
        st.make(rel, base - 5)
    st.make("core/scripts/real.py", base - 5)
    _own(st, base)


def _other_sessions_command(st, base):
    st.window(SID_B, CMD_B, base - 30)
    st.window(SID_A, CMD_A, base - 3)          # A's own command started after the change: it is B's
    st.make("core/scripts/theirs.py", base - 5)


def _two_sessions(st, base):
    st.window(SID_B, CMD_B, base - 30)
    st.window(SID_A, CMD_A, base - 20)
    st.make("core/scripts/both.py", base - 5)


def _legacy(st, base):
    (st.root / f".active-agent-{SID_LEGACY}").write_text(f"{AGENT}\n")
    st.window(SID_LEGACY, CMD_A, base - 20)
    st.make("core/scripts/legacy.py", base - 5)


def _dotted(st, base):
    st.bind(SID_DOT)
    st.window(SID_DOT, CMD_A, base - 20)
    st.make("core/scripts/dotted.py", base - 5)


def _escaped_doc(sid, command, stdout):
    d = envelope(sid, command, stdout)
    docs = {"compact": compact(d), "spaced": spaced(d)}
    docs["compact"] = docs["compact"].replace(b'"session_id":"abAcd"', b'"session_id":"ab\\u0041cd"', 1)
    docs["spaced"] = docs["spaced"].replace(b'"session_id": "abAcd"', b'"session_id": "ab\\u0041cd"', 1)
    for v in docs.values():
        assert b"ab\\u0041cd" in v
    return docs


def _reordered_doc(sid, command, stdout):
    d = envelope(sid, command, stdout)
    r = {"tool_input": d["tool_input"], "tool_response": d["tool_response"], "session_id": sid, "hook_event_name": d["hook_event_name"]}
    return {"compact": compact(r), "spaced": spaced(r)}


def _head_only_doc(sid, command, stdout):
    return {"compact": compact({"session_id": sid}), "spaced": spaced({"session_id": sid})}


def _empty_sid_doc(sid, command, stdout):
    return {"compact": b'{"session_id":""}', "spaced": b'{"session_id": ""}'}


def _truncated_doc(sid, command, stdout):
    return {"compact": ('{"session_id":"%s","tool_input":{"command":"ls"' % sid).encode(),
            "spaced": ('{"session_id": "%s", "tool_input": {"command": "ls"' % sid).encode()}


def _decoy(st, base):
    """A directory the id `../victim` would reach if it were joined into a path: it holds a binding (so the agent resolves) and a window."""
    v = st.root / "agents" / AGENT / "victim"
    (v / bif.DIRNAME).mkdir(parents=True)
    (v / "binding.yaml").write_text(f"session_id: ../victim\nagent: {AGENT}\n")
    (v / bif.DIRNAME / KEY_A).write_text(json.dumps({"start": base - 20, "expires": time.time() + 600}))
    st.make("core/scripts/decoyed.py", base - 5)


def _decoy_survives(st) -> list:
    w = st.root / "agents" / AGENT / "victim" / bif.DIRNAME / KEY_A
    return [] if w.exists() else ["a session id with path characters was joined into a path: the window beside the sessions was removed"]


SCENARIOS = [
    Scn("quiet, own window open", _own),
    Scn("one change in core", _all(_own, _chg("core/scripts/mine.py")), want_rows=[("core/scripts/mine.py", SID_A)]),
    Scn("one change in claude", _all(_own, _chg(".claude/rules/mine.md")), want_rows=[(".claude/rules/mine.md", SID_A)]),
    Scn("one change, no window open", _chg("core/scripts/bg.py"), want_rows=[("core/scripts/bg.py", "")]),
    Scn("change made in another sessions command", _other_sessions_command, want_rows=[("core/scripts/theirs.py", SID_B)],
        want_windows={SID_B: [KEY_B]}),
    Scn("change while two sessions run commands", _two_sessions, want_rows=[("core/scripts/both.py", "")],
        want_cands={0: [SID_A, SID_B]}, want_windows={SID_B: [KEY_B]}),
    Scn("a file older than the cursor is left", _all(_own, _chg("core/scripts/stale.py", 90), _chg("core/scripts/fresh.py")),
        want_rows=[("core/scripts/fresh.py", SID_A)]),
    Scn("a change already logged is not logged twice", _logged, want_rows=[("core/scripts/other.py", SID_A)]),
    Scn("a log larger than the tail window", _big_log, want_rows=[("core/scripts/far.py", SID_A)]),
    Scn("git-ignored trees are not walked", _ignored, want_rows=[("core/scripts/real.py", SID_A)]),
    Scn("a command with quotes, a tab, a newline and non-ASCII", lambda st, base: (st.window(SID_A, CMD_ODD, base - 20), st.make("core/scripts/odd.py", base - 5)),
        command=CMD_ODD, want_rows=[("core/scripts/odd.py", SID_A)]),
    Scn("a payload of 300 KB", _all(_own, _chg("core/scripts/large.py")), stdout="x" * 300_000, want_rows=[("core/scripts/large.py", SID_A)]),
    Scn("a document with no command", _all(_own, _chg("core/scripts/nocmd.py")), docs=_head_only_doc,
        want_rows=[("core/scripts/nocmd.py", SID_A)], want_windows={SID_A: [KEY_A]}),
    Scn("no cursor yet seeds it and records nothing", _all(_own, _chg("core/scripts/early.py")), cursor=None,
        want_windows={SID_A: [KEY_A]}, launches=((), ("C",))),
    Scn("a corrupt cursor reads as two minutes", _all(_own, _chg("core/scripts/recent.py"), _chg("core/scripts/ancient.py", 200)),
        cursor="garbage\n", want_rows=[("core/scripts/recent.py", SID_A)]),
    Scn("a session bound to no agent", _chg("core/scripts/orphan.py"), sid=SID_UNBOUND, want_cursor=False, launches=((), ("C",))),
    Scn("MIND_AGENT names the agent", _chg("core/scripts/named.py"), sid=SID_UNBOUND, env={"MIND_AGENT": AGENT},
        want_rows=[("core/scripts/named.py", "")]),
    Scn("an empty session id with MIND_AGENT", _chg("core/scripts/empty.py"), docs=_empty_sid_doc, env={"MIND_AGENT": AGENT},
        want_rows=[("core/scripts/empty.py", "")], launches=(("C", "B"), ("C", "B"))),
    Scn("the legacy binding file", _legacy, sid=SID_LEGACY, want_rows=[("core/scripts/legacy.py", SID_LEGACY)]),
    Scn("a session id with a dot goes the unchanged way", _dotted, sid=SID_DOT, want_rows=[("core/scripts/dotted.py", SID_DOT)],
        want_windows={SID_DOT: [KEY_A]}, launches=(("C", "B"), ("C", "B"))),
    Scn("a session id written with an escape", _all(lambda st, base: st.bind(SID_ESCAPED), _chg("core/scripts/escaped.py")), sid=SID_ESCAPED,
        docs=_escaped_doc, want_rows=[("core/scripts/escaped.py", "")], launches=(("C", "B"), ("C", "B"))),
    Scn("a session id with path characters", _decoy, sid="../victim", want_rows=[("core/scripts/decoyed.py", "")],
        launches=(("C", "B"), ("C", "B")), post=_decoy_survives),
    Scn("keys in another order", _all(_own, _chg("core/scripts/reordered.py")), docs=_reordered_doc,
        want_rows=[("core/scripts/reordered.py", SID_A)], launches=(("C", "B"), ("C", "B"))),
    Scn("a document cut off before it closes", _all(_own, _chg("core/scripts/cut.py")), docs=_truncated_doc, want_cursor=False,
        want_windows={SID_A: [KEY_A]}, launches=(("C",), ("C",))),
]
IDS = [s.name for s in SCENARIOS]
assert len(set(IDS)) == len(IDS)


def observe(st: Stage, s: Scn, form: str, base: int):
    st.reset(base, s.cursor)
    if s.prepare:
        s.prepare(st, base)
    seeded = st.rows()
    docs = (s.docs or default_docs)(s.sid, s.command, s.stdout)
    run = st.run_hook(docs[form], extra_env=s.env)
    return run, st.effects(base), seeded


def check(st: Stage, s: Scn) -> list:
    base = int(time.time())
    problems = []
    seen = {}
    for form in ("compact", "spaced"):
        run, fx, seeded = observe(st, s, form, base)
        seen[form] = (run, fx)
        tag = f"{s.name} / {form}"
        if run.rc != 0:
            problems.append(f"{tag}: rc {run.rc}")
        if run.out or run.err:
            problems.append(f"{tag}: output: stdout {run.out[:120]!r} stderr {run.err[:120]!r}")
        rows = fx["rows"]
        if rows[:len(seeded)] != [{k: v for k, v in r.items() if k != "edit_ts"} for r in seeded]:
            problems.append(f"{tag}: the hook changed rows that were already logged")
        new = rows[len(seeded):]
        got = [(r["file"], r["sid"]) for r in new]
        if got != s.want_rows:
            problems.append(f"{tag}: appended {got}, wanted {s.want_rows}")
        for i, want in s.want_cands.items():
            have = new[i].get("candidates") if i < len(new) else None
            if have != want:
                problems.append(f"{tag}: row {i} candidates {have}, wanted {want}")
        if fx["windows"] != s.want_windows:
            problems.append(f"{tag}: windows left {fx['windows']}, wanted {s.want_windows}")
        if fx["cursor_moved"] != s.want_cursor:
            problems.append(f"{tag}: cursor moved {fx['cursor_moved']}, wanted {s.want_cursor}")
        want_launch = list(s.launches[0 if form == "compact" else 1])
        if tokens(run) != want_launch:
            problems.append(f"{tag}: interpreters started {run.launches}, wanted {want_launch} (C = python3 -c, B = python3 -S on the body)")
        if s.post:
            problems.extend(f"{tag}: {m}" for m in s.post(st))
    a, b = seen["compact"], seen["spaced"]
    if (a[0].rc, a[0].out, a[0].err, a[1]) != (b[0].rc, b[0].out, b[0].err, b[1]):
        problems.append(f"{s.name}: the compact and the spaced form of one document left different effects: {a[1]} / {b[1]}")
    return problems


@pytest.fixture(scope="module")
def stage(tmp_path_factory):
    return Stage(tmp_path_factory.mktemp("u12"), "new")


@pytest.mark.parametrize("s", SCENARIOS, ids=IDS)
def test_scenario(stage, s):
    problems = check(stage, s)
    assert not problems, problems


def test_a_document_with_a_good_head_and_no_valid_json_is_recorded_without_a_window(stage):
    """The one difference from the unchanged path, on a document the harness never sends. The old first interpreter failed on it
    and the hook left without recording; the bash read takes the id from the head, the body cannot read the command, and so it
    records without closing the window. A window left open only makes attribution more conservative (_bash_inflight), and a
    record kept is the safe direction."""
    base = int(time.time())
    stage.reset(base)
    _own(stage, base)
    stage.make("core/scripts/broken-doc.py", base - 5)
    run = stage.run_hook(('{"session_id":"%s","tool_input":{"command":"ls"}' % SID_A).encode())
    fx = stage.effects(base)
    assert run.rc == 0 and not run.err
    assert [(r["file"], r["sid"]) for r in fx["rows"]] == [("core/scripts/broken-doc.py", SID_A)]
    assert fx["windows"] == {SID_A: [KEY_A]} and tokens(run) == ["B"]


# =============================================================================================================================
# BOUNDED: a stdin that never reaches EOF must not hold the hook (rb-1568, ).
# =============================================================================================================================

HOLD_BOUND = 2       # seconds, handed to the hook through its variable
HOLD_LATEST = 3.2    # a hook that honours the bound is done by now
HOLD_GIVE_UP = 6     # a hook still running here is hung
BOUND_CASES = [("3", "3"), ("0", "10"), ("abc", "10"), ("1.5", "10"), ("-4", "10"), ("", "10"), (None, "10")]
CUT_OFF = ('{"session_id":"%s","tool_input":{"command":"ls"}' % SID_A).encode()    # ends in a brace: the bash read would take it


def _quiet_doc():
    return default_docs(SID_A, CMD_A, "")["compact"]


def hold_open(st: Stage, prefix: bytes = b""):
    """Run the hook on a stdin that is held open and never closed, after writing `prefix`: (rc, seconds), rc None if it hung."""
    st.launch_log.write_text("")
    script = (st.root / "core" / "scripts" / HOOK).as_posix()
    p = subprocess.Popen([BASH, script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=st.env({VAR: str(HOLD_BOUND)}), cwd=str(st.root), start_new_session=True)
    if prefix:
        p.stdin.write(prefix)
        p.stdin.flush()
    t0 = time.monotonic()
    try:
        rc = p.wait(timeout=HOLD_GIVE_UP)
    except subprocess.TimeoutExpired:
        rc = None
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    took = time.monotonic() - t0
    for f in (p.stdin, p.stdout, p.stderr):
        f.close()
    return rc, took


def hold_problems(st: Stage) -> list:
    problems = []
    for label, prefix in (("nothing written", b""), ("a document cut off after its first keys", CUT_OFF)):
        base = int(time.time())
        st.reset(base)
        _own(st, base)
        st.make("core/scripts/pending.py", base - 5)
        rc, took = hold_open(st, prefix)
        if rc is None:
            problems.append(f"{label}: still running after {HOLD_GIVE_UP} s on a stdin that never closes")
            continue
        if rc != 0:
            problems.append(f"{label}: rc {rc}")
        if took > HOLD_LATEST:
            problems.append(f"{label}: took {took:.1f} s for a {HOLD_BOUND} s bound")
        fx = st.effects(base)
        if fx["rows"] or fx["cursor_moved"] or st.launched():
            problems.append(f"{label}: the hook went on after the bound: rows {fx['rows']}, cursor moved {fx['cursor_moved']}, interpreters {st.launched()}")
    return problems


def bound_problems(st: Stage) -> list:
    """The bound handed to `timeout` is the documented variable, ten when it is unset, and never a value `timeout` reads as no bound."""
    problems = []
    for value, want in BOUND_CASES:
        base = int(time.time())
        st.reset(base)
        _own(st, base)
        extra = {"PATH": st.path_for("logging")}
        if value is not None:
            extra[VAR] = value
        st.run_hook(_quiet_doc(), extra_env=extra)
        got = st.timeout_log.read_text().split()
        if got != [want]:
            problems.append(f"{VAR}={value!r}: timeout was given {got}, wanted [{want!r}]")
    return problems


FALLBACKS = [
    ("no timeout on PATH", lambda st: {"PATH": st.path_for("absent")}, 0),
    ("a timeout that cannot run cat", lambda st: {"PATH": st.path_for("failing")}, 1),
    ("an MSYS host", lambda st: {"PATH": st.path_for("logging"), "OSTYPE": "msys", "MIND_SKIP_PY_SHIM": "1"}, 0),
    ("a Cygwin host", lambda st: {"PATH": st.path_for("logging"), "OSTYPE": "cygwin", "MIND_SKIP_PY_SHIM": "1"}, 0),
]


def fallback_problems(st: Stage) -> list:
    """Where no bound can be had the hook reads as it always did, and the call still records."""
    problems = []
    for label, env_for, timeouts in FALLBACKS:
        base = int(time.time())
        st.reset(base)
        _all(_own, _chg("core/scripts/fell-back.py"))(st, base)
        run = st.run_hook(default_docs(SID_A, CMD_A, "")["compact"], extra_env=env_for(st))
        fx = st.effects(base)
        if run.rc != 0 or run.err:
            problems.append(f"{label}: rc {run.rc} stderr {run.err[:100]!r}")
        if [(r["file"], r["sid"]) for r in fx["rows"]] != [("core/scripts/fell-back.py", SID_A)] or fx["windows"]:
            problems.append(f"{label}: the call did not record: rows {fx['rows']} windows {fx['windows']}")
        if len(st.timeout_log.read_text().split()) != timeouts:
            problems.append(f"{label}: timeout was called {st.timeout_log.read_text().split()}, wanted {timeouts} call(s)")
    return problems


@pytest.mark.parametrize("label,prefix", [("nothing written", b""), ("a document cut off after its first keys", CUT_OFF)],
                         ids=["nothing-written", "cut-off-document"])
def test_a_stdin_that_never_closes_ends_the_hook_at_the_bound(stage, label, prefix):
    base = int(time.time())
    stage.reset(base)
    _own(stage, base)
    stage.make("core/scripts/pending.py", base - 5)
    rc, took = hold_open(stage, prefix)
    assert rc is not None, f"{label}: still running after {HOLD_GIVE_UP} s"
    assert rc == 0 and took <= HOLD_LATEST, (label, rc, took)
    fx = stage.effects(base)
    assert not fx["rows"] and not fx["cursor_moved"] and not stage.launched(), (label, fx, stage.launched())


def test_the_bound_is_the_documented_variable_with_ten_as_the_default(stage):
    assert not bound_problems(stage)


def test_where_no_bound_can_be_had_the_hook_reads_as_before_and_records(stage):
    assert not fallback_problems(stage)


# =============================================================================================================================
# LAZY: the body opens the log for reading only when a file changed, and once however many changed.
# =============================================================================================================================

def run_body_in_process(st: Stage, base: int) -> list:
    """Run the body in this process with `open` watched; the modes with which it opened the log, in order."""
    logp = str(st.log)
    env = {"LOGP": logp, "CUR": str(base - 60), "NOWE": str(base), "PROOT": str(st.root), "SID": SID_A, "SDIR": str(st.root / "core" / "scripts"),
           "SROOT": str(st.root / "agents" / AGENT / "sessions"), "KEY": "", "KEYSRC": ""}
    saved_env = {k: os.environ.get(k) for k in env}
    saved_path = list(sys.path)
    real_open = builtins.open
    modes = []

    def spy(file, mode="r", *a, **k):
        if isinstance(file, (str, os.PathLike)) and os.fspath(file) == logp:
            modes.append(mode)
        return real_open(file, mode, *a, **k)

    # the body imports the engine by name from the staged directory: a copy cached by an earlier import (the live one, or another stage's) must not answer
    saved_engine = sys.modules.pop(ENGINE[:-3], None)
    os.environ.update(env)
    builtins.open = spy
    try:
        runpy.run_path(str(st.root / "core" / "scripts" / BODY), run_name="bash_edit_record_body")
    finally:
        builtins.open = real_open
        sys.path[:] = saved_path
        sys.modules.pop(ENGINE[:-3], None)
        if saved_engine is not None:
            sys.modules[ENGINE[:-3]] = saved_engine
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return modes


LAZY_CASES = [("no candidate", 0, 0, []), ("one candidate", 1, 0, ["rb", "a"]), ("three candidates", 3, 0, ["rb", "a"]),
              ("one candidate, already logged", 1, 1, ["rb"])]


def lazy_problems(st: Stage) -> list:
    problems = []
    for label, n_files, n_logged, want in LAZY_CASES:
        base = int(time.time())
        st.reset(base)
        rows = ""
        for i in range(n_files):
            st.make(f"core/scripts/lazy-{i}.py", base - 5 - i)
            if i < n_logged:
                rows += '{"file":"core/scripts/lazy-%d.py","mtime":%d,"edit_ts":"2026-10-19T00:00:00","goal_id":"","sid":""}\n' % (i, base - 5 - i)
        st.seed_log(rows or "")
        got = run_body_in_process(st, base)
        if got != want:
            problems.append(f"{label}: the log was opened with modes {got}, wanted {want}")
    return problems


def test_the_log_is_opened_only_when_a_file_changed_and_once(stage):
    assert not lazy_problems(stage)


# =============================================================================================================================
# MUTANTS: each load-bearing line, broken in a copy. The corpus must go red for every one.
# =============================================================================================================================

MUTANTS = {
    # the bound on the stdin read
    "stdin is read without a bound": {HOOK: [('$(timeout "$_ber_tmo" cat 2>/dev/null)', "$(cat 2>/dev/null)")]},
    "the bound is not the documented variable": {HOOK: [("${BASH_EDIT_RECORD_STDIN_TIMEOUT_S:-10}", "${BASH_EDIT_RECORD_STDIN_TIMEOUT_X:-10}")]},
    "the default bound is not ten": {HOOK: [("${BASH_EDIT_RECORD_STDIN_TIMEOUT_S:-10}", "${BASH_EDIT_RECORD_STDIN_TIMEOUT_S:-99}")]},
    "a zero bound is passed on": {HOOK: [("[[ $_ber_tmo =~ ^[1-9][0-9]*$ ]] || _ber_tmo=10", ":")]},
    "an MSYS host is not recognised": {HOOK: [("msys*|cygwin*) input=$(cat 2>/dev/null) || exit 0 ;;", "nomatch*) input=$(cat 2>/dev/null) || exit 0 ;;")]},
    "a timeout that cannot run cat ends the hook": {HOOK: [("125|126|127) input=$(cat 2>/dev/null) || exit 0 ;;", "125|126) input=$(cat 2>/dev/null) || exit 0 ;;")]},
    "the hook goes on after the bound fires": {HOOK: [lambda t: re.sub(r"\*\) exit 0 ;;(\s+)# 124", r"*) : ;;\1# 124", t, count=1)]},
    # the read of the session id in bash
    "any session id is taken as it is": {HOOK: [("$_ber_sid != *[!$_ber_idchars]*", "-n x")]},
    "a document need not close": {HOOK: [('&& $input == *"}" ]]', "]]")]},
    "the window key is not handed to the body": {HOOK: [('KEYSRC="$keysrc"', 'KEYSRC=""')]},
    "the payload is not given to the body": {HOOK: [('<<<"$input" 2>/dev/null || true', "</dev/null 2>/dev/null || true")]},
    "the interpreter loads site": {HOOK: [('python3 -S "$SCRIPT_DIR/bash-edit-record.py"', 'python3 "$SCRIPT_DIR/bash-edit-record.py"')]},
    # the body: what it hands the engine
    "the body derives no window key": {BODY: [('key = _stdin_key() if os.environ.get("KEYSRC") == "stdin" else os.environ.get("KEY", "")', 'key = ""')]},
    "the body passes no session": {BODY: [('sid=os.environ.get("SID", "")', 'sid=""')]},
    # the engine
    "the window key is hashed from nothing": {ENGINE: [('return command_key((doc.get("tool_input") or {}).get("command") or "")', 'return command_key("")')]},
    "a session id outside the charset is used": {ENGINE: [('return sid if all(c in _SID_CHARS for c in sid) else ""', "return sid")]},
    "the log tail is read before any candidate": {ENGINE: [("    seen = None\n    now_iso", "    seen = _logged_rows(logp)\n    now_iso")]},
    "the log tail is read once per candidate": {ENGINE: [("                if seen is None:\n                    seen = _logged_rows(logp)", "                seen = _logged_rows(logp)")]},
    "the whole log is read, not its tail": {ENGINE: [("f.seek(max(0, f.tell() - TAIL_BYTES))", "f.seek(0)")]},
    "rows already logged are recorded again": {ENGINE: [("if (rel, m) in seen:\n                    continue", "if False:\n                    continue")]},
}


@pytest.mark.parametrize("name", list(MUTANTS))
def test_mutant_is_caught(tmp_path, name):
    st = Stage(tmp_path, "mutant", patch=MUTANTS[name])
    red = next((p for s in SCENARIOS if (p := check(st, s))), [])
    # cheapest evidence first: the held-open runs take seconds each and only the mutants of the bound need them
    for probe in (lambda: bound_problems(st), lambda: fallback_problems(st), lambda: lazy_problems(st), lambda: hold_problems(st)):
        if red:
            break
        red = probe()
    assert red, f"mutant survived: {name}"


def test_the_unmutated_stage_passes_every_probe(tmp_path):
    """The control for the mutants above: a probe that is red on a copy is red because of the mutation."""
    st = Stage(tmp_path, "control")
    assert not [p for s in SCENARIOS for p in check(st, s)]
    assert not bound_problems(st) and not fallback_problems(st) and not lazy_problems(st)


def test_no_other_difference_from_the_baseline_commit(tmp_path):
    """HOOK_BASELINE_REF=<commit before u12>: the old hook, from git, leaves what the new one leaves on the whole corpus."""
    ref = os.environ.get("HOOK_BASELINE_REF")
    if not ref:
        pytest.skip("set HOOK_BASELINE_REF=<commit before u12> to compare with the old hook")
    old = Stage(tmp_path, "old", baseline_ref=ref)
    new = Stage(tmp_path, "new")
    base = int(time.time())
    for s in SCENARIOS:
        for form in ("compact", "spaced"):
            a_run, a_fx, _ = observe(old, s, form, base)
            b_run, b_fx, _ = observe(new, s, form, base)
            assert (a_run.rc, a_run.out, a_run.err, a_fx) == (b_run.rc, b_run.out, b_run.err, b_fx), f"{s.name} / {form}"
