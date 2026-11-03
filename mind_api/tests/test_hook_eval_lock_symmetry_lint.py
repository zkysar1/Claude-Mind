"""lock-symmetry-lint on the daemon fast path: the byte-compat table, the verdict cache, the declines and the launcher ( u31).

lock-symmetry-lint.sh --quiet --force runs after every Write, Edit and MultiEdit. It reads no stdin, exits 0 whatever it finds, and
prints nothing unless a bash lock taken with `mkdir` (a path that says "lock") in core/scripts/*.sh or world/scripts/*.sh is never
released with `rm -rf` or `rmdir`. The endpoint answers the silent case from the engine the CLI runs
(core/scripts/_lock_symmetry_lint.py), keeping one verdict per corpus, and declines every other. What is left to go wrong is the
seam, and that is what this file pins:

  1. The table. Every corpus runs through the REAL wrapper (staged, hop off, in the environment the harness gives a PostToolUse
     hook) and through the endpoint: the endpoint serves exactly the corpora the wrapper prints nothing for, and declines the
     others, and the second call (the cached one) answers as the first did.
  2. The verdict cache. An unchanged corpus is scanned once; a changed one, in whatever way (an edit, a new script, a deleted
     one, a same-size edit with the mtime put back) is scanned again; a failed scan stores nothing.
  3. The declines and the failures. A corpus the daemon cannot read is answered 409; an engine that cannot be imported is a 5xx
     before anything is decided.
  4. The launcher. The REAL lock-symmetry-lint.sh and _hook_eval.sh run in a project root the in-thread daemon serves, with a
     python3 shim that logs every launch: a served call starts no interpreter, and every other outcome runs the body. Only the
     arguments the hook is bound with are served, and a terminal on stdin is never waited for.
  5. The CLI. The shim over the engine behaves as the script it replaced did.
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
import time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Union

import pytest

from mind_api.src.endpoints import hooks_eval as he

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="drives a .sh and a python shim through bash with a Windows path (guard-1040)")

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

import _lock_symmetry_lint  # noqa: E402
import hook_registry  # noqa: E402

AGENT = "alpha"
SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
HOOK = ("lock-symmetry-lint", "PostToolUse")
SILENT = ('{"ok": true, "hook_id": "lock-symmetry-lint", "event": "PostToolUse", '
          '"decision": "pass", "exit_code": 0, "stdout": "", "stderr": ""}')
WRAPPER_FILES = ("lock-symmetry-lint.sh", "lock-symmetry-lint.py", "_lock_symmetry_lint.py", "_paths.sh", "_platform.sh",
                 "_hook_eval.sh")
ARGS = ("--quiet", "--force")
WARN = b"WARN no RELEASE found for ACQUIRE site"
ACQ = 'mkdir "$PROJECT_ROOT/.queue-lock"\n'
REL = 'rm -rf "$PROJECT_ROOT/.queue-lock"\n'

_SHIM = """#!/bin/sh
case "$1" in
    -c) echo "LAUNCH -c" >> "$SHIM_LOG" ;;
    *) echo "LAUNCH $1 $2" >> "$SHIM_LOG" ;;
esac
exec "$REAL_PYTHON" "$@"
"""


# --- the staged world --------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _fresh_verdicts(monkeypatch):
    """The engine keeps its verdicts in the process, and the in-thread daemon is this process: start every test with none."""
    monkeypatch.setattr(_lock_symmetry_lint, "_clean_cache", {})


@pytest.fixture
def world(running_daemon, tmp_path):
    """The daemon's project root with the real wrapper, its engine and helpers staged in it, one agent, one bound session."""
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
    w = types.SimpleNamespace(root=root, port=port, shim=shim, launch_log=tmp_path / "launch.log", made=[])
    bound = root / "agents" / AGENT / "sessions" / SID
    bound.mkdir(parents=True, exist_ok=True)
    (bound / "binding.yaml").write_text(
        f"session_id: {SID}\nagent: {AGENT}\nmode: autonomous\nstarted_at: '2026-10-19T10:00:00'\nstarted_by: claude-code\n",
        encoding="utf-8")
    # _paths.sh writes core/scripts/.platform-memo.sh the first time it is sourced in a root, and that file is a script the lint
    # reads: do it now, so it is part of the corpus every test starts from
    subprocess.run(["bash", "-c", 'source "$1" 2>/dev/null', "_", str(scripts / "_paths.sh")], env=_env(w),
                   capture_output=True, timeout=60)
    return w


def _env(w, extra: dict | None = None) -> dict:
    """What the harness gives a PostToolUse hook: PATH, HOME, locale; no MIND_* and no PROJECT_ROOT (guard-1742)."""
    env = {"PATH": f"{w.shim}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"),
           "LANG": os.environ.get("LANG", "C.UTF-8"), "TZ": "UTC", "SHIM_LOG": str(w.launch_log),
           "REAL_PYTHON": sys.executable, "TMPDIR": str(w.root / "tmp")}
    env.update(extra or {})
    return env


def _put(w, rel: str, content: Union[str, bytes]) -> Path:
    p = w.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    w.made.append(p)
    return p


def _reset(w) -> None:
    """Back to the corpus the fixture left: nothing a scenario made is left."""
    for p in reversed(w.made):
        p.unlink(missing_ok=True)
    w.made.clear()
    for sub in ("world/scripts", "tools", "core/scripts/sub"):
        shutil.rmtree(w.root / sub, ignore_errors=True)


# --- the two ways to make a call ---------------------------------------------------------------------------

def _doc(tool: str = "Write", **tool_input) -> dict:
    """The document the harness writes for a PostToolUse[Write|Edit|MultiEdit] call: "session_id" first."""
    tool_input = tool_input or {"file_path": "/opt/x/core/scripts/new.sh", "content": "echo hi\n"}
    return {"session_id": SID, "transcript_path": f"/root/.claude/projects/-opt-x/{SID}.jsonl", "cwd": "/opt/x",
            "permission_mode": "bypassPermissions", "hook_event_name": "PostToolUse", "tool_name": tool,
            "tool_input": tool_input, "tool_response": {"type": "update", "filePath": tool_input.get("file_path")},
            "tool_use_id": "toolu_01ABCDEFGH"}


def _compact(d: dict) -> bytes:
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _envelope(payload: dict, **over) -> dict:
    env = {"v": 1, "agent": AGENT, "sid": SID, "cwd": "/opt/x", "event": "PostToolUse", "hook_id": "lock-symmetry-lint",
           "payload": payload}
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


def _run_wrapper(w, stdin: Union[bytes, int] = b"", extra: dict | None = None, args: tuple = ARGS):
    """The REAL launcher. `stdin` is the bytes the harness pipes in, or a file descriptor to hand over as it is."""
    w.launch_log.write_text("")
    feed = {"input": stdin} if isinstance(stdin, bytes) else {"stdin": stdin}
    return subprocess.run(["bash", str(w.root / "core" / "scripts" / "lock-symmetry-lint.sh"), *args], env=_env(w, extra),
                          cwd=str(w.root), capture_output=True, timeout=120, **feed)


def _launches(w) -> list:
    return [ln[len("LAUNCH "):] for ln in w.launch_log.read_text().splitlines() if ln.startswith("LAUNCH ")]


def _is_the_body(launch: str) -> bool:
    return launch.split()[0].endswith("/core/scripts/lock-symmetry-lint.py")


def _quiet_stderr(raw: bytes) -> bool:
    """Empty, or only the notes _paths.sh makes when no agent is named, which the harness does not do for a hook."""
    return all(ln.startswith(b"[_paths] ") for ln in raw.splitlines())


# --- 1. the table --------------------------------------------------------------------------------------------

@dataclass
class Scn:
    name: str
    files: dict           # path under the root -> text or bytes
    silent: bool          # the wrapper prints nothing, so the endpoint must serve the call


SCENARIOS = [
    Scn("a corpus with no lock in it", {}, True),
    Scn("a lock taken and released in one script", {"core/scripts/a.sh": ACQ + REL}, True),
    Scn("a lock taken in one script and released in another", {"core/scripts/take.sh": ACQ, "core/scripts/drop.sh": REL}, True),
    Scn("a lock released with rmdir", {"core/scripts/a.sh": ACQ + 'rmdir "$PROJECT_ROOT/.queue-lock"\n'}, True),
    Scn("a lock named by a variable", {"core/scripts/a.sh":
        'LOCK_DIR="$PROJECT_ROOT/.var-lock"\nmkdir "$LOCK_DIR"\nrm -rf "$LOCK_DIR"\n'}, True),
    Scn("the temporary twin of a lock is the same lock",
        {"core/scripts/a.sh": ACQ + 'rm -rf "$PROJECT_ROOT/.queue-lock.tmp"\n'}, True),
    Scn("a commented acquire is not an acquire", {"core/scripts/a.sh": "# " + ACQ}, True),
    Scn("a mkdir that names no lock", {"core/scripts/a.sh": 'mkdir -p "$PROJECT_ROOT/.cache-dir"\n'}, True),
    Scn("a release with no acquire is not printed under --quiet", {"core/scripts/a.sh": REL}, True),
    Scn("a script outside the two roots is not read", {"tools/a.sh": ACQ}, True),
    Scn("a script in a subdirectory is not read", {"core/scripts/sub/a.sh": ACQ}, True),
    Scn("a file that is not a .sh is not read", {"core/scripts/a.py": ACQ}, True),
    Scn("an acquire with no release", {"core/scripts/a.sh": ACQ}, False),
    Scn("an if-wrapped mkdir -p with no release",
        {"core/scripts/a.sh": 'if mkdir -p "$PROJECT_ROOT/.lonely-lock"; then\n  :\nfi\n'}, False),
    Scn("a release of another lock", {"core/scripts/a.sh": ACQ + 'rm -rf "$PROJECT_ROOT/.other-lock"\n'}, False),
    Scn("an orphan next to a balanced pair", {"core/scripts/a.sh": ACQ + REL, "core/scripts/b.sh":
        'mkdir "$PROJECT_ROOT/.stray-lock"\n'}, False),
    Scn("an orphan in a script of the second root", {"world/scripts/w.sh": ACQ}, False),
    Scn("an orphan in a script that is not valid UTF-8", {"core/scripts/a.sh": b"\xff\xfe\n" + ACQ.encode()}, False),
]


@pytest.mark.parametrize("scn", SCENARIOS, ids=lambda s: s.name)
def test_the_endpoint_serves_exactly_the_corpora_the_wrapper_prints_nothing_for(world, scn):
    _reset(world)
    for rel, content in scn.files.items():
        _put(world, rel, content)
    proc = _run_wrapper(world, _compact(_doc()), {"HOOKS_DAEMON_ENABLED": "0"})
    assert proc.returncode == 0 and _quiet_stderr(proc.stderr), proc
    assert len(_launches(world)) == 1, "the wrapper's own run must have run the lint"
    assert (proc.stdout == b"") is scn.silent, proc.stdout
    if not scn.silent:
        assert WARN in proc.stdout, proc.stdout          # printed for the reason this file is about, not for a crash
    for call in ("the scan", "the cached verdict"):
        status, body = _post(world.port, _envelope(_doc()))
        if scn.silent:
            assert (status, body.decode("utf-8")) == (200, SILENT), (call, status, body)
        else:
            assert status == 409 and json.loads(body)["error"] == "needs_local_body", (call, status, body)


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_the_verdict_does_not_depend_on_the_tool_or_on_how_big_the_payload_is(world, tool):
    big = {"file_path": "/opt/x/core/scripts/big.sh", "content": "echo hi\n" * 200_000}          # 1.6 MB: inside the 4 MiB cap
    status, body = _post(world.port, _envelope(_doc(tool, **big)))
    assert (status, body.decode("utf-8")) == (200, SILENT), (status, body[:200])
    _put(world, "core/scripts/a.sh", ACQ)
    status, body = _post(world.port, _envelope(_doc(tool, **big)))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body"


def test_an_edit_that_adds_and_one_that_removes_an_orphan_flip_the_answer_on_the_next_call(world):
    script = _put(world, "core/scripts/a.sh", ACQ + REL)
    assert _post(world.port, _envelope(_doc()))[0] == 200
    script.write_text(ACQ, encoding="utf-8")
    assert _post(world.port, _envelope(_doc()))[0] == 409
    script.write_text(ACQ + REL, encoding="utf-8")
    assert _post(world.port, _envelope(_doc()))[0] == 200


# --- 2. the verdict cache ----------------------------------------------------------------------------------------

@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "proj"
    (root / "core" / "scripts").mkdir(parents=True)
    return root


@pytest.fixture
def scans(monkeypatch):
    """Every scan the engine makes, by the root it was made for."""
    seen: list = []
    real = _lock_symmetry_lint.run_scan

    def counted(root):
        seen.append(root)
        return real(root)

    monkeypatch.setattr(_lock_symmetry_lint, "run_scan", counted)
    return seen


def test_an_unchanged_corpus_is_scanned_once(proj, scans):
    (proj / "core/scripts/a.sh").write_text(ACQ + REL, encoding="utf-8")
    assert [_lock_symmetry_lint.corpus_is_clean(proj) for _ in range(4)] == [True] * 4
    assert len(scans) == 1


def test_an_unchanged_corpus_with_an_orphan_is_scanned_once_too(proj, scans):
    (proj / "core/scripts/a.sh").write_text(ACQ, encoding="utf-8")
    assert [_lock_symmetry_lint.corpus_is_clean(proj) for _ in range(3)] == [False] * 3
    assert len(scans) == 1


def test_a_touched_script_is_scanned_again_and_the_verdict_is_the_same(proj, scans):
    script = proj / "core/scripts/a.sh"
    script.write_text(ACQ + REL, encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    st = script.stat()
    os.utime(script, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    assert len(scans) == 2


def test_an_edit_is_seen_on_the_next_call(proj, scans):
    script = proj / "core/scripts/a.sh"
    script.write_text(ACQ + REL, encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    script.write_text(ACQ, encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is False
    script.write_text(ACQ + REL, encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    assert len(scans) == 3


def test_a_same_size_edit_that_puts_the_mtime_back_is_still_seen(proj, scans):
    """cp -p, rsync -t, touch -r and a sync layer all put an mtime back; none of them can put the ctime back."""
    balanced = 'mkdir "$P/.q-lock"\nrm -rf "$P/.q-lock"\n'
    orphan = 'mkdir "$P/.q-lock"\nrm -rf "$P/.r-lock"\n'
    assert len(balanced) == len(orphan)
    script = proj / "core/scripts/t.sh"
    script.write_text(balanced, encoding="utf-8")
    before = script.stat()
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    time.sleep(0.05)                                    # more than a tick of the coarse clock a filesystem stamps ctime with
    script.write_text(orphan, encoding="utf-8")
    os.utime(script, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = script.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size), "setup: size and mtime are the same"
    assert after.st_ctime_ns != before.st_ctime_ns, "setup: the ctime is what tells the two apart"
    assert _lock_symmetry_lint.corpus_is_clean(proj) is False
    assert len(scans) == 2


def test_a_new_script_and_a_deleted_one_are_new_corpora(proj, scans):
    (proj / "core/scripts/a.sh").write_text(ACQ + REL, encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    extra = proj / "core/scripts/b.sh"
    extra.write_text(ACQ.replace("queue", "other"), encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is False
    extra.unlink()
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    assert len(scans) == 3


def test_a_script_in_the_second_root_is_part_of_the_corpus(proj, scans):
    (proj / "core/scripts/a.sh").write_text(ACQ + REL, encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True
    (proj / "world/scripts").mkdir(parents=True)
    (proj / "world/scripts/w.sh").write_text(ACQ.replace("queue", "world"), encoding="utf-8")
    assert _lock_symmetry_lint.corpus_is_clean(proj) is False


def test_two_roots_keep_their_own_verdicts(tmp_path, scans):
    roots = []
    for name, body in (("clean", ACQ + REL), ("orphan", ACQ)):
        root = tmp_path / name
        (root / "core/scripts").mkdir(parents=True)
        (root / "core/scripts/a.sh").write_text(body, encoding="utf-8")
        roots.append(root)
    assert [_lock_symmetry_lint.corpus_is_clean(r) for r in roots * 2] == [True, False, True, False]
    assert len(scans) == 2


def test_the_fingerprint_names_every_script_in_the_order_the_scan_reads_them(proj):
    for name in ("b.sh", "a.sh"):
        (proj / "core/scripts" / name).write_text("# x\n", encoding="utf-8")
    one = _lock_symmetry_lint.corpus_fingerprint(proj)
    assert re.fullmatch(r"[0-9a-f]{32}", one) and _lock_symmetry_lint.corpus_fingerprint(proj) == one
    (proj / "core/scripts/c.sh").write_text("# x\n", encoding="utf-8")
    assert _lock_symmetry_lint.corpus_fingerprint(proj) != one


class _FakeScript:
    """A script whose stat is whatever the test says, so one field can move while the others stand still."""

    def __init__(self, name: str, **st):
        self.name, self._st = name, st

    def stat(self):
        return types.SimpleNamespace(**self._st)

    def __str__(self):
        return self.name


_STAT = {"st_mtime_ns": 1_000, "st_ctime_ns": 2_000, "st_size": 30}


@pytest.mark.parametrize("moved", ["path", "st_mtime_ns", "st_ctime_ns", "st_size"])
def test_the_fingerprint_moves_with_each_part_of_the_key_alone(monkeypatch, moved):
    def fingerprint(**over):
        name = over.pop("path", "/x/core/scripts/a.sh")
        script = _FakeScript(name, **{**_STAT, **over})
        monkeypatch.setattr(_lock_symmetry_lint, "collect_targets", lambda root: [script])
        return _lock_symmetry_lint.corpus_fingerprint(Path("/x"))

    assert fingerprint() == fingerprint()
    other = "/x/core/scripts/b.sh" if moved == "path" else _STAT[moved] + 1
    assert fingerprint(**{moved: other}) != fingerprint()


def test_a_change_made_while_the_scan_runs_is_seen_by_the_next_call(proj, monkeypatch):
    """The stats are taken before the scan reads anything, so a verdict is never newer than the key it is kept under."""
    (proj / "core/scripts/a.sh").write_text(ACQ + REL, encoding="utf-8")
    real, landed = _lock_symmetry_lint.run_scan, []

    def racing(root):
        out = real(root)                                 # the scan has read every script ...
        if not landed:
            landed.append((root / "core/scripts/b.sh").write_text(ACQ.replace("queue", "late"), encoding="utf-8"))
        return out                                       # ... and a script lands before it answers

    monkeypatch.setattr(_lock_symmetry_lint, "run_scan", racing)
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True, "the verdict of the corpus as the scan read it"
    assert _lock_symmetry_lint.corpus_is_clean(proj) is False, "the script that landed is a new corpus"


def test_a_scan_that_fails_stores_no_verdict_and_the_next_call_scans(proj, monkeypatch):
    (proj / "core/scripts/a.sh").write_text(ACQ + REL, encoding="utf-8")

    def boom(root):
        raise OSError("unreadable")

    with monkeypatch.context() as m:
        m.setattr(_lock_symmetry_lint, "run_scan", boom)
        with pytest.raises(OSError):
            _lock_symmetry_lint.corpus_is_clean(proj)
    assert _lock_symmetry_lint._clean_cache == {}
    assert _lock_symmetry_lint.corpus_is_clean(proj) is True


def test_a_script_the_stat_cannot_reach_raises_and_stores_nothing(proj):
    (proj / "core/scripts/gone.sh").symlink_to(proj / "nowhere")
    with pytest.raises(OSError):
        _lock_symmetry_lint.corpus_is_clean(proj)
    assert _lock_symmetry_lint._clean_cache == {}


# --- 3. the declines and the failures ---------------------------------------------------------------------------

def test_the_engine_is_asked_about_the_projects_root(world, monkeypatch):
    asked: list = []
    real = _lock_symmetry_lint.corpus_is_clean

    def spy(root):
        asked.append(root)
        return real(root)

    monkeypatch.setattr(_lock_symmetry_lint, "corpus_is_clean", spy)
    status, body = _post(world.port, _envelope(_doc()))
    assert (status, body.decode("utf-8")) == (200, SILENT)
    assert len(asked) == 1 and isinstance(asked[0], Path) and str(asked[0]) == str(world.root)


def test_a_corpus_the_daemon_cannot_read_is_declined_and_the_wrapper_prints_what_it_prints(world):
    link = world.root / "core/scripts/gone.sh"
    link.symlink_to(world.root / "nowhere")
    world.made.append(link)
    status, body = _post(world.port, _envelope(_doc()))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body"
    proc = _run_wrapper(world, _compact(_doc()), {"HOOKS_DAEMON_ENABLED": "0"})
    assert (proc.returncode, proc.stdout) == (0, b"") and _quiet_stderr(proc.stderr), "the script skips what it cannot read"


def test_an_engine_that_raises_is_declined(world, monkeypatch):
    def boom(root):
        raise RuntimeError("scan failed")

    monkeypatch.setattr(_lock_symmetry_lint, "corpus_is_clean", boom)
    status, body = _post(world.port, _envelope(_doc()))
    assert status == 409 and json.loads(body)["error"] == "needs_local_body"


def test_an_engine_that_cannot_be_imported_is_a_5xx_and_the_next_call_is_served(world, monkeypatch):
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "_lock_symmetry_lint", None)          # `import` of a module mapped to None raises ImportError
        status, body = _post(world.port, _envelope(_doc()))
    assert status >= 500, (status, body)
    assert _post(world.port, _envelope(_doc()))[0] == 200, "control: with the engine back the same call is served"


def test_the_pair_is_served_for_post_tool_use_only(world):
    assert HOOK in he.HOOKS and ("lock-symmetry-lint", "PreToolUse") not in he.HOOKS
    payload = {**_doc(), "hook_event_name": "PreToolUse"}
    status, body = _post(world.port, _envelope(payload, event="PreToolUse"))
    assert status == 404 and json.loads(body)["error"] == "hook_not_served"


def test_the_cli_and_the_endpoint_ask_one_engine():
    handler = Path(he.__file__).read_text(encoding="utf-8")
    engine = (CORE_SCRIPTS / "_lock_symmetry_lint.py").read_text(encoding="utf-8")
    assert "_lock_symmetry_lint.corpus_is_clean(" in handler
    assert "ACQUIRE_RE" not in handler and "run_scan" not in handler, "the handler must not carry a scan of its own"
    assert engine.count("run_scan(root)") == 2, "main() and corpus_is_clean() must both go through run_scan"


# --- 4. the launcher -----------------------------------------------------------------------------------------------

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


def test_a_served_call_answers_in_the_daemon_and_starts_no_interpreter(launched):
    proc = _run_wrapper(launched, _compact(_doc()))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _launches(launched) == [], "the daemon answered, so no interpreter may have been started"
    assert launched.spy.events == [("handler", AGENT, SID)]
    _no_leaks(launched)


@pytest.mark.parametrize("case", ["daemon-down", "flag-off", "token-configured", "declined"])
def test_every_other_outcome_runs_the_body(launched, case):
    extra: dict = {}
    if case == "daemon-down":
        (launched.root / "mind_api" / "state" / "daemon.port").write_text(f"{_closed_port()}\n", encoding="utf-8")
    elif case == "flag-off":
        extra = {"HOOKS_DAEMON_ENABLED": "0"}
    elif case == "token-configured":
        extra = {"MIND_API_TOKEN": "t"}
    else:
        _put(launched, "core/scripts/orphan.sh", ACQ)                 # the daemon declines a corpus with an orphan
    proc = _run_wrapper(launched, _compact(_doc()), extra)
    assert proc.returncode == 0 and _quiet_stderr(proc.stderr), proc
    ran = _launches(launched)
    assert len(ran) == 1 and _is_the_body(ran[0]), ran
    if case == "declined":
        assert launched.spy.events == [("handler", AGENT, SID), ("reject", 409, "needs_local_body")]
        assert WARN in proc.stdout and b"orphan.sh" in proc.stdout
        assert proc.stdout == _run_wrapper(launched, _compact(_doc()), {"HOOKS_DAEMON_ENABLED": "0"}).stdout, \
            "the report after a decline is the report the script always printed"
    else:
        assert launched.spy.events == [] and proc.stdout == b""
    _no_leaks(launched)


@pytest.mark.parametrize("args,rc", [
    ((), 0), (("--quiet",), 0), (("--force",), 0), (("--force", "--quiet"), 0), (("--quiet --force",), 2),
    (("--quiet", "--force", "--check-pair", "a", "b"), 0), (("--quiet", "--other"), 2), (("--other", "--force"), 2)])
def test_only_the_arguments_the_hook_is_bound_with_are_served(launched, args, rc):
    proc = _run_wrapper(launched, _compact(_doc()), args=args)
    assert launched.spy.events == [], "the daemon must not be asked"
    ran = _launches(launched)
    assert len(ran) == 1 and _is_the_body(ran[0]), ran
    assert proc.returncode == rc, proc


def test_a_terminal_on_stdin_is_never_waited_for(launched):
    """The script never read stdin, so a hand run from a terminal must not start to: the hop would sit in `cat` for its bound."""
    import pty
    master, slave = pty.openpty()
    try:
        t0 = time.monotonic()
        proc = _run_wrapper(launched, slave, {"HOOK_STDIN_TIMEOUT_S": "6"})
        elapsed = time.monotonic() - t0
    finally:
        os.close(master)
        os.close(slave)
    assert proc.returncode == 0 and elapsed < 3, (proc, elapsed)
    assert launched.spy.events == [] and len(_launches(launched)) == 1


def test_an_empty_stdin_is_not_served_and_the_body_runs(launched):
    """A hand run from a script or the Bash tool: nothing names an event or a session, so the daemon is not asked."""
    proc = _run_wrapper(launched, b"")
    assert (proc.returncode, proc.stdout) == (0, b"") and _quiet_stderr(proc.stderr)
    assert launched.spy.events == [] and len(_launches(launched)) == 1


# --- what the launcher says about itself ----------------------------------------------------------------------

LAUNCHER = CORE_SCRIPTS / "lock-symmetry-lint.sh"


def test_the_marker_still_names_the_file_to_the_bucket_classifier_and_says_what_changed():
    marker = LAUNCHER.read_text(encoding="utf-8").splitlines()[1]
    assert "IRREDUCIBLY LOCAL" in marker, "daemon-migration-classify.py keys on this substring"
    # no goal id among the needles: the plant strips goal ids from comments, so the shipped marker does not carry one
    for needle in ("_hook_eval.sh", "c142", "never spawns the daemon"):
        assert needle in marker, f"the marker must say the exception is bounded: {needle!r}"


def test_the_block_is_guarded_by_the_flag_the_arguments_and_the_terminal_and_runs_before_anything_slow():
    text = LAUNCHER.read_text(encoding="utf-8")
    at = text.index("hook_eval_try lock-symmetry-lint PostToolUse")
    guard = [ln for ln in text[:at].splitlines() if ln.startswith("if ")][-1]
    assert "HOOKS_DAEMON_ENABLED" in guard
    assert "-t 0" in guard, "a terminal on stdin is not a hook payload"
    assert '"$#" = 2' in guard and '"${1:-}" = --quiet' in guard and '"${2:-}" = --force' in guard, \
        "only the exact arguments of the hook are served"
    assert at < text.index('source "$(cd'), "sourcing _paths.sh is the cost the hop avoids"
    assert at < text.index("exec python3"), "the body must come after the hop"
    assert text.count("hook_eval_try") == 1 and text.count("exec python3") == 1


def test_the_events_the_launcher_claims_are_exactly_the_ones_the_daemon_serves_for_it():
    claim = re.search(r"hook_eval_try (\S+)((?: [A-Za-z]+)+)", LAUNCHER.read_text(encoding="utf-8"))
    assert claim
    hook_id, events = claim.group(1), claim.group(2).split()
    assert events and len(set(events)) == len(events)
    assert set(events) == {event for (hook, event) in he.HOOKS if hook == hook_id}


def test_the_hook_binds_the_launcher_with_exactly_the_arguments_it_serves():
    settings = hook_registry.effective_settings(
        json.loads((CORE_SCRIPTS.parent.parent / ".claude" / "settings.json").read_text(encoding="utf-8")))
    commands = [h["command"] for group in settings["hooks"]["PostToolUse"] for h in group["hooks"]
                if "lock-symmetry-lint.sh" in h.get("command", "")]
    assert commands, "the hook is no longer bound: this file and the daemon's pair are dead code"
    assert all(c.endswith("lock-symmetry-lint.sh --quiet --force") for c in commands), commands


def test_the_engine_is_inside_the_daemon_code_boundary():
    """The handler imports core/scripts/_lock_symmetry_lint.py: an underscore module, which the boundary lists by pattern."""
    out = subprocess.run(["bash", str(CORE_SCRIPTS / "mind-api-code-changed.sh"), "--print-pathspec"],
                         capture_output=True, timeout=60)
    lines = out.stdout.decode("utf-8").splitlines()
    assert "core/scripts/_*.py" in lines and (CORE_SCRIPTS / "_lock_symmetry_lint.py").is_file()


# --- 5. the CLI ---------------------------------------------------------------------------------------------------

def _cli(root: Path, cwd: Path, *args: str):
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), "PROJECT_ROOT": str(root)}
    return subprocess.run([sys.executable, str(CORE_SCRIPTS / "lock-symmetry-lint.py"), *args], env=env, cwd=str(cwd),
                          capture_output=True, timeout=60)


@pytest.mark.parametrize("body,args,rc,prints", [
    (ACQ + REL, (), 0, True),
    (ACQ + REL, ("--quiet",), 0, False),
    (ACQ, (), 1, True),
    (ACQ, ("--quiet",), 1, True),
    (ACQ, ("--force",), 0, True),
    (ACQ, ("--quiet", "--force"), 0, True),
    (ACQ + REL, ("--quiet", "--force"), 0, False),
    (ACQ + REL, ("--check-pair", "a", "a"), 0, True),
    (ACQ, ("--check-pair", "a", "a"), 1, True)], ids=lambda v: str(v)[:40])
def test_the_cli_shim_behaves_as_the_script_it_replaced(proj, tmp_path, body, args, rc, prints):
    (proj / "core/scripts/a.sh").write_text(body, encoding="utf-8")
    proc = _cli(proj, tmp_path, *args)             # from a directory that is not the project: the shim finds its engine itself
    assert proc.returncode == rc and proc.stderr == b"", proc
    assert bool(proc.stdout) is prints, proc.stdout


def test_the_shim_is_all_that_is_left_of_the_script_and_the_engine_holds_main():
    shim = (CORE_SCRIPTS / "lock-symmetry-lint.py").read_text(encoding="utf-8")
    assert "from _lock_symmetry_lint import main" in shim and "ACQUIRE_RE" not in shim
    assert "def main()" in (CORE_SCRIPTS / "_lock_symmetry_lint.py").read_text(encoding="utf-8")
