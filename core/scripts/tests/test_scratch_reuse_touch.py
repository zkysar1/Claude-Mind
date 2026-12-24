"""scratch-reuse-touch.py - hermetic unit tests ().

A throw-away project under tmp_path stands in for the repo: agents/alpha/temp/scratch/sid-aaa/<entry>. Entries are
aged 20 days by mtime on the real clock, the hook runs in-process on a payload, and "touched" means the entry's
mtime is back within two minutes of now. The last two tests let the real sweep judge an entry the hook saw read
and its idle twin; they run on the sweep tests' shifted clock, so the hook's stamp is replaced there by one that
writes that clock's time (the stamp itself is pinned by its own test on the real clock).

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_scratch_reuse_touch.py -q
"""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import _paths  # noqa: E402
import hook_helpers  # noqa: E402
import hook_registry  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_session_scratch_sweep import NOW, Env, _by_name, _doc  # noqa: E402

HOOK = SCRIPT_DIR / "scratch-reuse-touch.py"
WRAPPER = SCRIPT_DIR / "scratch-reuse-touch.sh"
REGISTRY = SCRIPT_DIR.parent / "config" / "hook-registry.json"
WRAPPER_COMMAND = "bash $CLAUDE_PROJECT_DIR/core/scripts/scratch-reuse-touch.sh"
SID = "sid-aaa"
IDLE = 20 * 86400


def load_mod():
    spec = importlib.util.spec_from_file_location("scratch_reuse_touch", HOOK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


RT = load_mod()


def read(path, sid=SID):
    return {"tool_name": "Read", "session_id": sid, "tool_input": {"file_path": str(path)}}


def bash(cmd, sid=SID):
    return {"tool_name": "Bash", "session_id": sid, "tool_input": {"command": cmd}}


def grep(path, pattern="needle", sid=SID):
    return {"tool_name": "Grep", "session_id": sid, "tool_input": {"pattern": pattern, "path": str(path)}}


class Proj:
    """agents/alpha with a scratch home holding one <SID> root; _paths pointed at it."""

    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / "proj"
        self.agents = self.root / "agents"
        self.home = self.agents / "alpha" / "temp" / "scratch"
        self.sid_root = self.home / SID
        self.sid_root.mkdir(parents=True)
        (self.agents / "alpha" / "local-paths.conf").write_text("", encoding="utf-8")
        monkeypatch.setitem(sys.modules, "_paths", _paths)
        monkeypatch.setitem(sys.modules, "hook_helpers", hook_helpers)
        monkeypatch.setattr(_paths, "PROJECT_ROOT", self.root)
        monkeypatch.setattr(_paths, "agents_root", lambda: self.agents)
        self.monkeypatch = monkeypatch

    @staticmethod
    def age(path):
        t = time.time() - IDLE
        # Windows Python raises NotImplementedError on utime's follow_symlinks
        # at CALL time; os.supports_follow_symlinks is the membership test
        # (same NOFOLLOW convention as test_session_scratch_sweep.py:43).
        # Aged paths are never symlinks at age() time, so the plain call is
        # safe where the flag is unavailable ( class A).
        if os.utime in os.supports_follow_symlinks:
            os.utime(path, (t, t), follow_symlinks=False)
        else:
            os.utime(path, (t, t))

    def entry(self, name, root=None):
        """A directory entry holding two files, aged IDLE (the entry and everything in it)."""
        d = (root or self.sid_root) / name
        d.mkdir(parents=True)
        for f in ("a.txt", "b.txt"):
            (d / f).write_text("x", encoding="utf-8")
            self.age(d / f)
        self.age(d)
        return d

    def loose(self, name):
        f = self.home / name
        f.write_text("x", encoding="utf-8")
        self.age(f)
        return f

    def bind(self):
        d = self.agents / "alpha" / "sessions" / SID
        d.mkdir(parents=True)
        (d / "binding.yaml").write_text(
            "session_id: %s\nagent: alpha\nmode: autonomous\nstarted_at: 2026-12-12T00:00:00\nstarted_by: test\n" % SID,
            encoding="utf-8")

    def run(self, payload):
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.monkeypatch.setattr(hook_helpers, "_read_stdin_bounded", lambda *a, **k: text)
        return RT.main()


def fresh(path):
    return time.time() - os.lstat(path).st_mtime < 120


def idle(path):
    return time.time() - os.lstat(path).st_mtime > 10 * 86400


# -- what counts as use ------------------------------------------------------------------------------

def test_a_read_of_a_file_inside_an_entry_touches_the_entry_not_the_file(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    assert p.run(read(ent / "a.txt")) == 0
    assert fresh(ent) and idle(ent / "a.txt") and idle(ent / "b.txt")


def test_a_loose_file_in_the_home_is_an_entry_too(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    loose = p.loose("notes.md")
    p.run(read(loose))
    assert fresh(loose)


def test_a_grep_over_an_entry_touches_it(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    ent, other = p.entry("ent"), p.entry("other")
    p.run(grep(ent))
    p.run(grep("/somewhere/else", pattern=str(other)))      # the entry is only in the pattern: not a read of it
    assert fresh(ent) and idle(other)


READS = [
    "cat {p}/a.txt",
    "head -5 {p}/a.txt | wc -l",
    "python3 {p}/run.py --flag",
    "bash {p}/run.sh",
    "cd {p} && ls",
    "bash -c 'cat {p}/a.txt'",
    "bash -lc \"cd /somewhere && cat {p}/a.txt\"",
    "timeout 5 cat {p}/a.txt",
    "FOO=1 grep -rn needle {p}",
    "cp {p}/a.txt /somewhere/else",
    "diff {p}/a.txt {p}/b.txt",
    "echo done; cat {p}/a.txt",
]

NOT_READS = [
    "echo hi > {p}/a.txt",
    "echo hi >> {p}/a.txt",
    "make 2> {p}/err.log",
    "make &> {p}/all.log",
    "echo hi | tee {p}/a.txt",
    "rm -rf {p}",
    "mkdir -p {p}/sub",
    "touch {p}/a.txt",
    "sed -i s/x/y/ {p}/a.txt",
    "cp /etc/hostname {p}/a.txt",
    "ls -la {p}",
    "stat {p}",
    "find {p} -name x",
    "du -sh {p}",
    "test -f {p}/a.txt",
    "[ -d {p} ]",
    "python3 -c \"print(open('{p}/a.txt').read())\"",
    "node -e \"require('fs').readFileSync('{p}/a.txt')\"",
    "bash -c 'ls -la {p}'",
    "bash -c \"rm -rf {p}\"",
    "sh -c 'echo hi > {p}/a.txt'",
    "bash -lc \"python3 -c \\\"print(open('{p}/a.txt').read())\\\"\"",
    "cat <<'EOF' > /dev/null\n{p}/a.txt\nEOF",
]


@pytest.mark.parametrize("template", READS)
def test_a_bash_command_that_reads_or_runs_an_entry_touches_it(tmp_path, monkeypatch, template):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    p.run(bash(template.replace("{p}", str(ent))))
    assert fresh(ent), template


@pytest.mark.parametrize("template", NOT_READS)
def test_a_bash_command_that_writes_lists_or_only_names_an_entry_does_not(tmp_path, monkeypatch, template):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    p.run(bash(template.replace("{p}", str(ent))))
    assert idle(ent), template


def spelled(path, sep):
    """path written with one separator, whatever this box writes by default."""
    return str(path).replace(os.sep, "/").replace("/", sep)


@pytest.mark.parametrize("sep", ["/", chr(92)], ids=["slash", "backslash"])
@pytest.mark.parametrize("tool", ["read", "grep", "bash"])
def test_either_separator_names_the_same_entry(tmp_path, monkeypatch, tool, sep):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    written = spelled(ent / "a.txt", sep)
    p.run({"read": read(written), "grep": grep(written), "bash": bash('cat "%s"' % written)}[tool])
    assert fresh(ent), written


@pytest.mark.parametrize("template", ['echo hi > "{p}"', 'rm -rf "{p}"', 'ls -la "{p}"'])
def test_a_backslashed_write_removal_or_listing_is_still_not_a_read(tmp_path, monkeypatch, template):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    p.run(bash(template.replace("{p}", spelled(ent / "a.txt", chr(92)))))
    assert idle(ent), template


def test_a_command_naming_no_scratch_path_touches_nothing(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    p.run(bash("cat /etc/hostname && ls " + str(p.agents)))
    assert idle(ent)


def test_an_entry_named_many_times_is_stamped_once(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    got = RT.used_entries(bash("cat %s/a.txt %s/b.txt; cat %s/c" % (ent, ent, ent)))
    assert got == [ent]


# -- tools ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Edit", "Write", "MultiEdit", "Glob", "NotebookEdit", "Agent", "WebFetch", "",
                                  "read_file", "bash", "grep"])
def test_no_other_tool_counts_whatever_it_carries(tmp_path, monkeypatch, name):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    carried = {"file_path": str(ent / "a.txt"), "path": str(ent), "command": "cat %s/a.txt" % ent,
               "pattern": str(ent), "prompt": str(ent / "a.txt")}
    p.run({"tool_name": name, "session_id": SID, "tool_input": carried})
    assert idle(ent)


# -- variables --------------------------------------------------------------------------------------------

VARIABLE_FORMS = [
    "cat agents/alpha/temp/scratch/$MIND_SID/ent/a.txt",
    "cat agents/alpha/temp/scratch/${MIND_SID}/ent/a.txt",
    "cat agents/$MIND_AGENT/temp/scratch/$MIND_SID/ent/a.txt",
    "cat agents/${MIND_AGENT}/temp/scratch/${MIND_SID}/ent/a.txt",
]


@pytest.mark.parametrize("cmd", VARIABLE_FORMS)
def test_the_two_framework_variables_resolve_to_this_sessions_values(tmp_path, monkeypatch, cmd):
    p = Proj(tmp_path, monkeypatch)
    p.bind()
    ent = p.entry("ent")
    p.run(bash(cmd))
    assert fresh(ent), cmd


def test_the_agent_variable_of_an_unbound_session_resolves_to_nothing(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)                          # no binding written
    ent = p.entry("ent")
    p.run(bash("cat agents/$MIND_AGENT/temp/scratch/$MIND_SID/ent/a.txt"))
    assert idle(ent)


@pytest.mark.parametrize("cmd", ["cat agents/alpha/temp/scratch/$SID/ent/a.txt",
                                 "cat agents/alpha/temp/scratch/${SCR}/ent/a.txt",
                                 "cat agents/alpha/temp/scratch/$MIND_SIDE/ent/a.txt"])
def test_any_other_variable_stays_unresolved(tmp_path, monkeypatch, cmd):
    p = Proj(tmp_path, monkeypatch)
    p.bind()
    ent = p.entry("ent")
    p.run(bash(cmd))
    assert idle(ent), cmd


# -- what it will not touch ------------------------------------------------------------------------------

def test_a_path_that_names_no_existing_entry_touches_nothing(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    keep = p.entry("keep")
    p.run(read(p.sid_root / "ghost" / "a.txt"))
    p.run(read(p.home / "ghost.md"))
    assert not (p.sid_root / "ghost").exists() and not (p.home / "ghost.md").exists() and idle(keep)


def test_a_parent_directory_step_never_reaches_outside_the_scratch_home(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    outside = p.agents / "alpha" / "temp" / "keep"
    outside.mkdir()
    p.age(outside)
    p.age(p.home)
    p.run(read(p.sid_root / ".." / "x" / "a.txt"))                   # c2 is ..
    p.run(read(p.home / ".." / "keep" / "a.txt"))                    # c1 is ..
    assert idle(outside) and idle(p.home)


def test_a_symlink_entry_is_left_alone_and_so_is_its_target(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    target = tmp_path / "elsewhere"
    target.mkdir()
    p.age(target)
    try:
        os.symlink(target, p.sid_root / "link")
    except OSError as exc:     # Windows without Developer Mode (WinError 1314)
        pytest.skip(f"this box cannot create a symlink ({exc}): the symlink rule is checked where it can")
    p.run(read(p.sid_root / "link" / "a.txt"))
    p.run(bash("cat %s/a.txt" % (p.sid_root / "link")))
    assert idle(target)


def test_a_session_root_is_not_an_entry(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    p.age(p.sid_root)
    p.run(bash("cat %s" % p.sid_root))
    p.run(grep(p.sid_root))
    assert idle(p.sid_root)


def test_a_path_with_no_agent_in_front_of_it_names_nobody_s_entry(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    p.run(bash("cat temp/scratch/%s/ent/a.txt" % SID))
    p.run(bash("cat $HOME/temp/scratch/%s/ent/a.txt" % SID))
    assert idle(ent)


def test_a_ref_that_names_nothing_never_hides_a_later_one_in_the_same_command(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    p.run(bash("cat %s; cat %s/a.txt" % (p.sid_root, ent)))                          # a <SID> root first
    assert fresh(ent)
    p.age(ent)
    p.run(bash("cat temp/scratch/%s/x/a.txt; cat %s/a.txt" % (SID, ent)))           # a path with no agent first
    assert fresh(ent)


def test_an_entry_of_another_agent_that_the_call_names_is_touched(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    other = p.entry("ent", root=p.agents / "bravo" / "temp" / "scratch" / "sid-bbb")
    p.run(read(other / "a.txt"))
    assert fresh(other)


# -- the stamp and the process boundary --------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["dir", "file"])
def test_the_stamp_moves_mtime_and_ctime_of_an_entry_to_now(tmp_path, kind):
    path = tmp_path / "x"
    if kind == "dir":
        path.mkdir()
    else:
        path.write_text("x", encoding="utf-8")
    t = time.time() - IDLE
    os.utime(path, (t, t))
    RT.stamp(path)
    st = os.lstat(path)
    assert time.time() - st.st_mtime < 120 and time.time() - st.st_ctime < 120


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", "42", '{"tool_name": "Bash", "tool_input": "cat x"}',
                                  '{"tool_name": "Bash", "tool_input": {"command": 7}}'])
def test_a_payload_it_cannot_read_touches_nothing_and_says_nothing(tmp_path, monkeypatch, capsys, text):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    assert p.run(text) == 0
    assert capsys.readouterr().out == "" and idle(ent)


def test_a_failure_while_deciding_or_stamping_never_breaks_the_call(tmp_path, monkeypatch, capsys):
    p = Proj(tmp_path, monkeypatch)
    first, second = p.entry("first"), p.entry("second")
    seen = []

    def boom(path):
        seen.append(path)
        raise OSError("read-only")

    monkeypatch.setattr(RT, "stamp", boom)
    assert p.run(bash("cat %s/a.txt; cat %s/a.txt" % (first, second))) == 0
    assert seen == [first, second]                                   # one failed stamp does not skip the next

    monkeypatch.setattr(RT, "_scratch_home", lambda agent: (_ for _ in ()).throw(RuntimeError("no home")))
    assert p.run(read(first / "a.txt")) == 0
    assert capsys.readouterr().out == ""


DRIVER = """
import runpy, sys
from pathlib import Path
sys.path.insert(0, %r)
import _paths
_paths.PROJECT_ROOT = Path(%r)
_paths.agents_root = lambda: Path(%r)
sys.argv = ["scratch-reuse-touch.py"]
runpy.run_path(%r, run_name="__main__")
"""


def test_the_script_reads_a_payload_from_real_stdin_and_exits_0_silently(tmp_path, monkeypatch):
    p = Proj(tmp_path, monkeypatch)
    ent = p.entry("ent")
    code = DRIVER % (str(SCRIPT_DIR), str(p.root), str(p.agents), str(HOOK))
    run = subprocess.run([sys.executable, "-c", code], input=json.dumps(read(ent / "a.txt")),
                         capture_output=True, text=True, timeout=60)
    assert (run.returncode, run.stdout, run.stderr) == (0, "", "")
    assert fresh(ent)


@pytest.mark.parametrize("stdin", ["garbage", "", json.dumps(bash("ls /tmp"))])
def test_the_wrapper_exits_0_silently_whatever_it_is_fed(stdin):
    env = dict(os.environ, STORAGE_BACKEND="local")
    run = subprocess.run([BASH, WRAPPER.as_posix()], input=stdin, capture_output=True, text=True, timeout=60, env=env)
    assert (run.returncode, run.stdout, run.stderr) == (0, "", "")


# -- the registry entry ------------------------------------------------------------------------------------

def _registry():
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def _row(registry, name, aliases=False):
    rows = [r for r in hook_registry.select_children(registry, "PostToolUse", name, aliases)
            if r["command"] == WRAPPER_COMMAND]
    return rows[0] if rows else None


@pytest.mark.parametrize("name,aliases", [("Read", False), ("Grep", False), ("Bash", False),
                                          ("Read", True), ("Grep", True), ("Bash", True)])
def test_the_registry_runs_the_wrapper_after_a_read_grep_or_bash_under_either_matching(name, aliases):
    assert _row(_registry(), name, aliases) is not None


@pytest.mark.parametrize("name", ["Edit", "Write", "MultiEdit", "Glob", "WebFetch", "Agent", "Skill"])
def test_the_registry_does_not_run_it_for_any_other_tool(name):
    assert _row(_registry(), name) is None and _row(_registry(), name, True) is None


def test_the_registry_wrapper_exists_and_its_timeout_outlasts_the_bounded_stdin_read():
    row = _row(_registry(), "Read")
    assert WRAPPER.is_file() and row["timeout"] > float(os.environ.get("HOOK_STDIN_TIMEOUT_S", "8"))


# -- the wrapper leaves before the interpreter ---------------------------------------------------------------
# The registry declares no needles for it (the contract tests hold needles to a PreToolUse Bash gate), so the dispatcher
# starts the wrapper on every Read, Grep and Bash call and the wrapper itself decides whether python is worth starting.

NL = chr(10)
BACKSLASH = chr(92)


def _wrapper_run(tmp_path, payload):
    """The real wrapper fed a payload, with a python3 that records that it was started, the bytes it was fed and the storage backend it was
    started under, and that complains on stderr."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "python3"
    lines = ["#!/usr/bin/env bash", 'printf launched >> "$STUB_MARK"', 'printf %s "$STORAGE_BACKEND" > "$STUB_BACKEND"', 'cat > "$STUB_IN"', "echo noise >&2"]
    stub.write_text(NL.join(lines) + NL, encoding="utf-8")
    stub.chmod(0o755)
    mark, got, backend = tmp_path / "mark", tmp_path / "got", tmp_path / "backend"
    for f in (mark, got, backend):
        f.write_bytes(b"")
    env = dict(os.environ, STORAGE_BACKEND="not-local", STUB_MARK=str(mark), STUB_IN=str(got), STUB_BACKEND=str(backend),
               PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
               MIND_SKIP_PY_SHIM="1")   # on Windows _paths.sh puts its own python3 ahead of this stub ()
    run = subprocess.run([BASH, WRAPPER.as_posix()], input=payload, capture_output=True, timeout=60, env=env)
    return (run.returncode, run.stdout, run.stderr), mark.read_bytes() == b"launched", got.read_bytes(), backend.read_bytes()


@pytest.mark.parametrize("call", [read("/etc/hostname"), bash("ls /tmp"), grep("/opt/anything"), bash("cat agents/alpha/temp/notes.txt"),
                                  bash(r'cat "agents\alpha\temp\notes.txt"')],
                         ids=["read", "bash", "grep", "temp-but-not-scratch", "temp-but-not-scratch-backslash"])
def test_a_call_that_names_no_scratch_path_never_starts_the_interpreter(tmp_path, call):
    done, launched, _, _ = _wrapper_run(tmp_path, json.dumps(call).encode())
    assert done == (0, b"", b"") and launched is False


@pytest.mark.parametrize("call", [read("agents/alpha/temp/scratch/%s/ent/a.txt" % SID),
                                  bash("cat agents/alpha/temp/scratch/%s/ent/a.txt" % SID),
                                  grep("agents/alpha/temp/scratch/%s/ent" % SID),
                                  read(r"agents\alpha\temp\scratch\%s\ent\a.txt" % SID),
                                  bash(r'cat "agents\alpha\temp\scratch\%s\ent\a.txt"' % SID)],
                         ids=["read", "bash", "grep", "read-backslash", "bash-backslash"])
def test_a_call_that_names_a_scratch_path_starts_the_interpreter_and_it_reads_the_payload_whole(tmp_path, call):
    payload = json.dumps(call).encode()
    done, launched, fed, backend = _wrapper_run(tmp_path, payload)
    assert done == (0, b"", b"") and launched is True and fed == payload and backend == b"local"


@pytest.mark.parametrize("payload", [b"", b'{"tool_name": "Bash", "tool_input": {"command": "echo ' + BACKSLASH.encode() + b'u00e9"}}'],
                         ids=["empty", "unicode-escape"])
def test_a_payload_the_cheap_exit_cannot_decide_still_starts_the_interpreter_with_it_intact(tmp_path, payload):
    done, launched, fed, _ = _wrapper_run(tmp_path, payload)
    assert done == (0, b"", b"") and launched is True and fed == payload


# -- the sweep sees what the hook did ------------------------------------------------------------------------

def test_an_entry_the_hook_saw_read_survives_the_sweep_that_takes_its_idle_twin(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    read_again = env.entry("read-again")                    # 20 days idle on the sweep's clock
    env.entry("never-read")
    env.patch(monkeypatch)
    monkeypatch.setitem(sys.modules, "hook_helpers", hook_helpers)
    monkeypatch.setattr(RT, "stamp", lambda path: os.utime(path, (NOW - 3600, NOW - 3600)))
    monkeypatch.setattr(hook_helpers, "_read_stdin_bounded",
                        lambda *a, **k: json.dumps(read(read_again / "out.log", sid="sid-aaa")))
    assert RT.main() == 0
    got = _by_name(_doc(env, monkeypatch, capsys))
    assert got["read-again"]["verdict"] == "keep-young" and got["never-read"]["verdict"] == "delete"


def test_a_listing_or_a_write_the_hook_ignored_leaves_an_entry_to_the_sweep(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    listed, written = env.entry("listed"), env.entry("written")
    env.patch(monkeypatch)
    monkeypatch.setitem(sys.modules, "hook_helpers", hook_helpers)
    monkeypatch.setattr(RT, "stamp", lambda path: os.utime(path, (NOW - 3600, NOW - 3600)))
    for cmd in ("ls -la %s" % listed, "echo hi > %s/out.log" % written):
        monkeypatch.setattr(hook_helpers, "_read_stdin_bounded", lambda *a, _c=cmd, **k: json.dumps(bash(_c)))
        assert RT.main() == 0
    got = _by_name(_doc(env, monkeypatch, capsys))
    assert got["listed"]["verdict"] == "delete" and got["written"]["verdict"] == "delete"
