"""The hook dispatcher's own start: hook-dispatcher.sh, hook-dispatch-entry.py and the imports of the engine.

Every tool call pays for the slot before any hook runs, so three things keep its start short (hook-dispatcher.md, "The
dispatcher's own start"). Each has tests here that go red when it is taken out:

  - the launcher script starts hook-dispatch-entry.py, which imports the engine, so the engine's cached bytecode runs;
  - the engine and the registry import subprocess, hashlib, argparse and importlib.util only where a call uses them;
  - on Windows the engine notes which interpreter the ``py`` launcher started, and for a day the launcher script starts
    that interpreter itself. The script reads the note with shell built-ins and acts on none of it unchecked.
"""
import functools
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_dispatch as hd  # noqa: E402
from _runtime_bash import BASH  # noqa: E402
from test_hook_dispatcher import Rig, payload_for  # noqa: E402

ENTRY = SCRIPTS / "hook-dispatch-entry.py"
ENGINE = SCRIPTS / "hook_dispatch.py"
WINDOWS = os.name == "nt"
needs_windows = pytest.mark.skipif(not WINDOWS, reason="only a Windows start goes through the py launcher")


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "rig")


def _copied_tree(tmp_path, *names):
    """A scratch core/scripts holding copies of the named files, beside an empty core/logs: where an engine started from
    there writes its note."""
    scripts = tmp_path / "tree" / "core" / "scripts"
    scripts.mkdir(parents=True)
    (scripts.parent / "logs").mkdir()
    for name in names:
        shutil.copy(SCRIPTS / name, scripts / name)
    return scripts


# --------------------------------------------------------------------------- the entry


def _slot(script, rig, registry, *args):
    """One slot call as hook-dispatcher.sh makes it: the interpreter with -S, the payload on stdin."""
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(registry), encoding="utf-8")
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(rig.root), HOOK_DISPATCHER_REGISTRY=str(reg), HOOK_DISPATCHER_SEMANTICS="parallel")
    raw = json.dumps(payload_for(cwd=str(rig.root))).encode()
    return subprocess.run([sys.executable, "-S", str(script), *(args or ("pre",))], input=raw, capture_output=True, env=env, timeout=120)


def _answer(done):
    return done.returncode, done.stdout, done.stderr


@pytest.mark.parametrize("names", [[], ["ok"], ["deny"], ["adv", "exit2"], ["inject", "adv"]])
def test_the_entry_answers_as_the_engine_file_does(rig, names):
    registry = rig.registry([("Bash", names)])
    engine, entry = _slot(ENGINE, rig, registry), _slot(ENTRY, rig, registry)
    assert _answer(entry) == _answer(engine) and entry.returncode == 0
    if names == ["deny"]:  # the control: two real answers were compared, not two empty ones
        assert json.loads(entry.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_entry_refuses_an_unknown_event_as_the_engine_file_does(rig):
    registry = rig.registry([("Bash", ["ok"])])
    engine, entry = _slot(ENGINE, rig, registry, "sideways"), _slot(ENTRY, rig, registry, "sideways")
    assert _answer(entry) == _answer(engine) and entry.returncode == 1 and b"usage" in entry.stderr


@pytest.mark.skipif(sys.version_info < (3, 11), reason="an interpreter older than 3.11 always puts the script's folder on the path")
def test_the_entry_finds_the_engine_when_the_interpreter_leaves_its_folder_off_the_path(rig, monkeypatch):
    monkeypatch.setenv("PYTHONSAFEPATH", "1")  # as -P: the folder of the script named on the command line is not on sys.path
    monkeypatch.delenv("PYTHONPATH", raising=False)  # one that names the scripts folder would put it back, and nothing would be tested
    registry = rig.registry([("Bash", ["deny"])])
    engine, entry = _slot(ENGINE, rig, registry), _slot(ENTRY, rig, registry)
    assert _answer(entry) == _answer(engine) and entry.returncode == 0, entry.stderr
    assert json.loads(entry.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_note_marker_is_taken_off_and_the_call_is_answered(rig, tmp_path):
    scripts = _copied_tree(tmp_path, "hook-dispatch-entry.py", "hook_dispatch.py", "hook_registry.py", "path_scope.py")
    note = scripts.parent / "logs" / hd.PYTHON_NOTE
    registry = rig.registry([("Bash", ["deny"])])
    plain = _slot(scripts / ENTRY.name, rig, registry)
    assert not note.exists()  # a start that did not come through the launcher notes nothing
    marked = _slot(scripts / ENTRY.name, rig, registry, "--note-python", "pre")
    assert _answer(marked) == _answer(plain)
    assert json.loads(marked.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    if WINDOWS:
        at, exe = note.read_text(encoding="utf-8").rstrip("\n").split("\t")
        assert 0 <= time.time() - int(at) < 120 and Path(exe) == Path(sys.executable)
    else:
        assert not note.exists()  # there is no launcher to leave out


def test_an_engine_from_before_the_note_still_answers_a_start_that_asks_for_one(tmp_path):
    """A tree caught with the entry new and the engine old. The engine has answered by the time the entry asks it to note
    the interpreter, so an engine that cannot must not turn the exit code: exit 1 would throw the answer away."""
    scripts = _copied_tree(tmp_path, "hook-dispatch-entry.py")
    (scripts / "hook_dispatch.py").write_text(
        'import sys\n\n\ndef main(argv=None):\n    sys.stdout.write("OLD ENGINE " + " ".join(sys.argv[1:]) + "\\n")\n    return 0\n', encoding="utf-8")
    done = subprocess.run([sys.executable, "-S", str(scripts / "hook-dispatch-entry.py"), "--note-python", "pre"], input=b"",
                          capture_output=True, timeout=120)
    assert (done.returncode, done.stdout.replace(b"\r", b"")) == (0, b"OLD ENGINE pre\n"), done.stderr


# --------------------------------------------------------------------------- the note


def test_the_note_holds_the_time_and_the_path_and_nothing_else(tmp_path):
    assert hd._write_python_note(str(tmp_path), "C:\\Py 3\\python.exe", 1700000000.9) is True
    assert (tmp_path / hd.PYTHON_NOTE).read_bytes() == b"1700000000\tC:/Py 3/python.exe\n"
    assert [p.name for p in tmp_path.iterdir()] == [hd.PYTHON_NOTE]  # no temporary file stays


@pytest.mark.parametrize("exe", ["", None, "python.exe", "/usr/bin/python3", "C:", "1:\\x\\python.exe",
                                 "C:\\Py\tx\\python.exe", "C:\\Py\nx\\python.exe", "C:\\Py\rx\\python.exe"])
def test_a_path_the_launcher_script_would_refuse_is_not_noted(tmp_path, exe):
    assert hd._write_python_note(str(tmp_path), exe, 1700000000) is False
    assert list(tmp_path.iterdir()) == []


def test_no_note_without_the_logs_folder(tmp_path):
    assert hd._write_python_note(str(tmp_path / "absent"), "C:\\Py\\python.exe", 1700000000) is False
    assert not (tmp_path / "absent").exists()


def test_a_note_that_cannot_be_put_in_place_leaves_no_temporary_file(tmp_path):
    (tmp_path / hd.PYTHON_NOTE).mkdir()  # the name of the note is taken by a folder
    with pytest.raises(OSError):
        hd._write_python_note(str(tmp_path), "C:\\Py\\python.exe", 1700000000)
    assert [p.name for p in tmp_path.iterdir()] == [hd.PYTHON_NOTE]


# --------------------------------------------------------------------------- the imports

HEAVY = ("subprocess", "hashlib", "argparse", "importlib.util")
PROBE = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import hook_dispatch as hd
loaded = lambda: [m for m in %r if m in sys.modules]
at_import = loaded()
payload = json.dumps({"session_id": "s-1", "cwd": sys.argv[3], "hook_event_name": "PreToolUse", "tool_name": "Bash",
                      "tool_input": {"command": "echo hi"}, "tool_use_id": "t-1"}).encode()
env = {"CLAUDE_PROJECT_DIR": sys.argv[3], "PATH": os.environ["PATH"]}
launched = {}
code = hd.dispatch("pre", payload, json.loads(sys.argv[2]), env, "parallel", launched)[0]
print(json.dumps({"at_import": at_import, "after": loaded(), "code": code, "started": launched.get("n")}))
""" % (HEAVY,)


def _probe(rig, registry):
    """What a fresh interpreter, started as the slot starts it, has loaded after importing the engine and after one call."""
    rig.reset()
    done = subprocess.run([sys.executable, "-S", "-c", PROBE, str(SCRIPTS), json.dumps(registry), str(rig.root)],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_call_that_starts_no_child_loads_none_of_the_modules_it_does_not_use(rig):
    assert _probe(rig, rig.registry([("Read", ["ok"])])) == {"at_import": [], "after": [], "code": 0, "started": 0}


def test_a_call_that_starts_a_child_loads_subprocess_for_it(rig):
    assert _probe(rig, rig.registry([("Bash", ["ok"])])) == {"at_import": [], "after": ["subprocess"], "code": 0, "started": 1}
    assert rig.names() == ["ok"]


def test_a_throttle_stamp_loads_hashlib_for_it(rig):
    (rig.root / "core" / "logs").mkdir(parents=True)
    registry = rig.registry([("Bash", ["ok"])])
    registry["hooks"]["PreToolUse"][0]["hooks"][0]["min_interval_s"] = 60
    got = _probe(rig, registry)
    assert got["at_import"] == [] and "hashlib" in got["after"] and got["started"] == 1
    assert len(list((rig.root / "core" / "logs" / "hook-throttle").iterdir())) == 1


# --------------------------------------------------------------------------- the launcher script

FAKE_ENGINE = """import sys


def main(argv=None):
    sys.stdout.write("ENGINE " + " ".join(sys.argv[1:]) + "\\n")
    return 0


def note_interpreter():
    sys.stdout.write("NOTED\\n")


if __name__ == "__main__":
    sys.stdout.write("ENGINE-AS-SCRIPT " + " ".join(sys.argv[1:]) + "\\n")
"""
FAKE_PYTHON = "#!/usr/bin/env bash\nprintf 'FAKE %s\\n' \"$*\"\n"
LAUNCHED = ["ENGINE pre", "NOTED"]  # what a start through the launcher prints, in the script's Windows branch
STARTS = [False] if WINDOWS else [True, False]  # native (the system as it is), or the script's Windows branch


def _shell_path(path):
    """A drive path as the shell names it: C:/x/y as /c/x/y."""
    text = path.as_posix()
    return "/" + text[0].lower() + text[2:]


@functools.lru_cache(maxsize=None)
def _shell_runs_the_branch():
    """Whether the shell here can run the script's Windows branch when told the system is Windows. The branch takes the
    time from printf (bash 4.2) and changes the case of a letter (bash 4)."""
    probe = 'printf -v t "%(%s)T" -1 && [ -n "$t" ] && x=a && [ "${x^^}" = A ]'
    return WINDOWS or subprocess.run([BASH, "-c", probe], capture_output=True).returncode == 0


@pytest.fixture
def launcher(tmp_path):
    """A scratch tree: the real launcher script and entry, an engine that only says how it was reached, and a stand-in
    interpreter that only says it was started. The call returns (exit code, stdout lines, stderr).

    The script's Windows branch (the note, and the form of its own path) runs on every system. Where the system is not
    Windows the shell is handed OSTYPE=msys, which it keeps, and the stand-ins live under a folder named "C:", so that
    from tmp_path their names have the drive form the script asks of a note. native=True leaves the system as it is."""
    scripts = _copied_tree(tmp_path, "hook-dispatcher.sh", "_python_launcher.sh", "hook-dispatch-entry.py")
    (scripts / "hook_dispatch.py").write_text(FAKE_ENGINE, encoding="utf-8")
    home = tmp_path if WINDOWS else tmp_path / "C:"
    fake = home / "py dir" / "fakepython"  # a space in the path, as an interpreter under "Program Files" has
    fake.parent.mkdir(parents=True)
    fake.write_bytes(FAKE_PYTHON.encode())
    fake.chmod(0o755)
    loose = tmp_path / "rel dir" / "fakepython"  # the same stand-in under a name that has no drive form
    loose.parent.mkdir()
    shutil.copy(fake, loose)
    loose.chmod(0o755)
    plain = fake.with_name("notes.txt")  # a file, and nothing a shell can start
    plain.write_text("not a program\n", encoding="utf-8")
    broken = fake.with_name("broken.exe")  # marked as a program in the system's own way, with no program in it
    broken.write_bytes((b"MZ" if WINDOWS else b"\x7fELF") + b"\x00\x00\x00garbage\x00")
    broken.chmod(0o755)
    empty = fake.with_name("empty.exe")
    empty.write_bytes(b"")
    empty.chmod(0o755)
    path = scripts.parent / "logs" / hd.PYTHON_NOTE

    def run(note=None, native=False, script=None, env=None):
        """One start. env adds to the environment, and a value of None takes that name out of it."""
        if not (native or _shell_runs_the_branch()):
            pytest.skip("the shell here cannot run the script's Windows branch (it needs bash 4.2)")
        if note is None:
            if path.exists():
                path.unlink()
        else:
            path.write_bytes(note.encode())
        full = dict(os.environ, **({} if native or WINDOWS else {"OSTYPE": "msys"}))
        for name, value in (env or {}).items():
            if value is None:
                full.pop(name, None)
            else:
                full[name] = value
        done = subprocess.run([BASH, script or (scripts / "hook-dispatcher.sh").as_posix(), "pre"], input=b"", capture_output=True,
                              cwd=str(tmp_path), env=full, timeout=120)
        return done.returncode, done.stdout.decode("utf-8", "replace").replace("\r", "").splitlines(), done.stderr.decode("utf-8", "replace")

    def noted(target):
        """The name a note gives a file: its absolute path on Windows, elsewhere its drive-form name from tmp_path."""
        return target.as_posix() if WINDOWS else target.relative_to(tmp_path).as_posix()

    run.scripts, run.fake, run.now, run.noted = scripts, fake, int(time.time()), noted
    run.plain, run.broken, run.empty = plain, broken, empty
    return run


def _note(run, at=None, exe=None):
    return "%s\t%s\n" % (run.now if at is None else at, run.noted(run.fake) if exe is None else exe)


@pytest.mark.parametrize("native", STARTS)
def test_without_a_note_the_launcher_starts_the_entry(launcher, native):
    code, lines, err = launcher(native=native)
    assert (code, lines) == (0, ["ENGINE pre"] if native else LAUNCHED), err  # only the Windows branch asks for a note


def test_a_fresh_note_starts_that_interpreter_and_no_launcher(launcher):
    code, lines, err = launcher(_note(launcher))
    assert (code, lines) == (0, ["FAKE -S %s/hook-dispatch-entry.py pre" % launcher.scripts.as_posix()]), err


REFUSED = {
    "a day old": lambda run: _note(run, at=run.now - 86400),
    "from the future": lambda run: _note(run, at=run.now + 600),
    "no time": lambda run: _note(run, at=""),
    "a time that is not a number": lambda run: _note(run, at="12ab"),
    "a time too long to be one": lambda run: _note(run, at=2 ** 64 + run.now - 100),  # wraps to a fresh time when evaluated
    "a relative path": lambda run: _note(run, exe="rel dir/fakepython"),  # there, and runnable: only its form is wrong
    "a path that is not there": lambda run: _note(run, exe=run.noted(run.fake) + "-gone"),
    "a file that cannot be run": lambda run: _note(run, exe=run.noted(run.plain)),
    "a carriage return at the line end": lambda run: _note(run).replace("\n", "\r\n"),
    "an empty note": lambda run: "",
    "a space where the tab belongs": lambda run: "%d %s\n" % (run.now, run.noted(run.fake)),
}


@pytest.mark.parametrize("why", sorted(REFUSED))
def test_a_note_the_script_cannot_trust_leaves_the_launcher_in(launcher, why):
    if why == "a file that cannot be run" and subprocess.run([BASH, "-c", '[ -x "$1" ]', "_", launcher.plain.as_posix()]).returncode == 0:
        pytest.skip("this shell calls every file runnable (a mount that maps the file system's own permissions)")
    code, lines, err = launcher(REFUSED[why](launcher))
    assert (code, lines) == (0, LAUNCHED), err


def test_the_time_field_is_never_evaluated(launcher, tmp_path):
    proof = tmp_path / "evaluated"
    code, lines, err = launcher("1+a[$(touch %s)]\t%s\n" % (proof.as_posix(), launcher.noted(launcher.fake)))
    assert (code, lines) == (0, LAUNCHED), err
    assert not proof.exists()


UNSTARTABLE = {
    "a folder": lambda run: run.fake.parent,
    "a program file with no program in it": lambda run: run.broken,
    "an empty program file": lambda run: run.empty,
}


@pytest.mark.parametrize("what", sorted(UNSTARTABLE))
def test_a_noted_interpreter_that_cannot_start_leaves_the_launcher_to_do_it(launcher, what):
    """The note passes every check and the start fails. A failed exec ends a script, and for an empty file ends it with
    exit 0 and nothing run: the script must go on to the launcher instead."""
    code, lines, err = launcher(_note(launcher, exe=launcher.noted(UNSTARTABLE[what](launcher))))
    assert (code, lines) == (0, LAUNCHED), err


@pytest.mark.skipif(WINDOWS, reason="the other side of the fresh-note test")
def test_a_note_is_not_read_where_no_launcher_is_used(launcher):
    # The note is the one the fresh-note test starts the stand-in from, so only the check of the platform keeps the
    # stand-in from starting here.
    code, lines, err = launcher(_note(launcher), native=True)
    assert (code, lines) == (0, ["ENGINE pre"]), err


@pytest.mark.parametrize("native", STARTS)
def test_a_tree_without_the_entry_runs_the_engine_file(launcher, native):
    (launcher.scripts / "hook-dispatch-entry.py").unlink()
    code, lines, err = launcher(_note(launcher), native=native)
    assert (code, lines) == (0, ["ENGINE-AS-SCRIPT pre"]), err


@needs_windows
@pytest.mark.parametrize("conversion", ["on", "off"])
@pytest.mark.parametrize("named", ["by its drive path", "by its shell path"])
def test_the_interpreter_is_handed_a_drive_path_however_the_script_was_named(launcher, named, conversion):
    """The interpreter is a native program. The shell turns /c/... into C:/... for it, unless MSYS_NO_PATHCONV=1 is
    inherited (_platform.sh exports it): then the entry reached it as /c/..., it could not open it and exited 2, which
    blocks the tool call. The script names its own folder in drive form, so every way of naming it answers."""
    drive = launcher.scripts.as_posix()
    script, want = drive + "/hook-dispatcher.sh", drive
    if named == "by its shell path":
        script, want = _shell_path(launcher.scripts / "hook-dispatcher.sh"), drive[0].upper() + drive[1:]
    env = {"MSYS_NO_PATHCONV": "1" if conversion == "off" else None}
    code, lines, err = launcher(_note(launcher), script=script, env=env)
    assert (code, lines) == (0, ["FAKE -S %s/hook-dispatch-entry.py pre" % want]), err
    code, lines, err = launcher(script=script, env=env)  # through the launcher: a real interpreter has to open the entry
    assert (code, lines) == (0, LAUNCHED), err


def _real_tree(rig, tmp_path):
    """A scratch tree holding the real launcher script, entry, engine and registry reader: its note, and one call through it."""
    scripts = _copied_tree(tmp_path, "hook-dispatcher.sh", "_python_launcher.sh", "hook-dispatch-entry.py", "hook_dispatch.py",
                           "hook_registry.py", "path_scope.py")
    reg = rig.root / "registry.json"
    reg.write_text(json.dumps(rig.registry([("Bash", ["inject", "adv"])])), encoding="utf-8")
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(rig.root), HOOK_DISPATCHER_REGISTRY=str(reg), HOOK_DISPATCHER_SEMANTICS="parallel")
    raw = json.dumps(payload_for(cwd=str(rig.root))).encode()

    def call(shell=False, **more):
        script = scripts / "hook-dispatcher.sh"
        return subprocess.run([BASH, _shell_path(script) if shell else script.as_posix(), "pre"], input=raw, capture_output=True,
                              env=dict(env, **more), timeout=120)

    return scripts.parent / "logs" / hd.PYTHON_NOTE, call


@needs_windows
def test_the_real_engine_answers_the_same_by_either_start(rig, tmp_path):
    note, call = _real_tree(rig, tmp_path)
    first = call()  # no note yet: through the launcher, which leaves one
    written = note.read_bytes()
    time.sleep(1.1)  # a second start through the launcher would note a later time
    second = call()
    assert _answer(second) == _answer(first) and second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["hookSpecificOutput"]["updatedInput"] == {"command": "export INJECTED=1; echo hi"}
    assert note.read_bytes() == written  # so the second call did not come through the launcher


@needs_windows
def test_the_real_engine_answers_by_either_start_when_named_by_a_shell_path_with_path_conversion_off(rig, tmp_path):
    note, call = _real_tree(rig, tmp_path)
    first = call(shell=True, MSYS_NO_PATHCONV="1")  # through the launcher
    assert first.returncode == 0, first.stderr
    written = note.read_bytes()
    time.sleep(1.1)
    second = call(shell=True, MSYS_NO_PATHCONV="1")  # from the note
    assert _answer(second) == _answer(first) and second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["hookSpecificOutput"]["updatedInput"] == {"command": "export INJECTED=1; echo hi"}
    assert note.read_bytes() == written


@needs_windows
def test_a_start_that_fell_back_notes_an_interpreter_that_works(rig, tmp_path):
    note, call = _real_tree(rig, tmp_path)
    broken = tmp_path / "broken.exe"
    broken.write_bytes(b"MZ\x00\x00\x00garbage\x00")
    note.write_bytes(("%d\t%s\n" % (time.time(), broken.as_posix())).encode())
    done = call()
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["hookSpecificOutput"]["updatedInput"] == {"command": "export INJECTED=1; echo hi"}
    noted = Path(note.read_text(encoding="utf-8").rstrip("\n").split("\t")[1])
    assert noted != broken and noted.is_file()  # the same call put the note right
