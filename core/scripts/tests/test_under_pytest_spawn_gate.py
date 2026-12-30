"""test_under_pytest_spawn_gate.py --  regression tests.

THE DEFECT. The shared-runtime claim gate (g-115-3329) recognised a test by ONE env
var, PYTEST_CURRENT_TEST, and the auto-spawn opt-out is another, RT_NO_AUTOSPAWN. A
test that runs a wrapper with an environment built from scratch (an env= dict) drops
both, so every gate read "not a test, no pin" and the wrapper booted a real daemon
into the shared runtime dir. That daemon was detached (parent pid 1), so it outlived
the run: one scoped CI run, cut by its time limit, left a daemon alive in the CI clone
for about twenty hours. The two tests that did it carry
_ENV = {STORAGE_BACKEND, PATH, HOME}:
test_tree_update_stdin_and_argv_guards.py::test_idle_stdin_does_not_hang and
::test_piped_payload_is_still_read.

THE FIX under test. _under_pytest.sh reads the process ANCESTRY, which an env= dict
cannot scrub, and both spawn chokepoints use it: _runtime.sh
(rt_shared_claim_from_pytest, called by rt_ensure_running and rt_spawn) and
mind-api-start.sh.

HOW THESE TESTS ARE BUILT. Every refusal assertion has a positive control that runs
the SAME harness and expects the spawn to go through (an allow variable, an isolated
runtime dir, a process outside pytest), because a gate that refused everything would
pass the refusal assertions alone. Nothing here can start a real daemon even when the
gate regresses: rt_spawn is stubbed where rt_ensure_running is driven, the real
rt_spawn runs with its launcher resolution stubbed away, and the launcher runs from a
copy of itself whose "shared" runtime dir is a tmp dir.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402

# allow-bare-bash-file: the bash argv lists in the fake process tables are synthetic /proc data, never executed; every real shell call here uses BASH

CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
RUNTIME_SH = CORE_SCRIPTS / "_runtime.sh"
START_SH = CORE_SCRIPTS / "mind-api-start.sh"
UNDER_PYTEST_SH = CORE_SCRIPTS / "_under_pytest.sh"

# Everything mind-api-start.sh sources or runs on the way to its gates and its spawn.
LAUNCHER_FILES = (
    "mind-api-start.sh", "_paths.sh", "_daemon_env_scrub.sh", "_daemon_host_hold.sh",
    "_daemon_drain_wait.sh", "_protected_root_gate.sh", "_under_pytest.sh",
    "_python_launcher.sh", "_runtime.sh",
)

needs_proc = pytest.mark.skipif(
    not Path("/proc/self/stat").exists(),
    reason="the ancestry walk reads /proc, and this host has none",
)


def _env(home: Path, **overrides) -> dict:
    """An environment built from scratch: the shape that caused the incident."""
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(home), "STORAGE_BACKEND": "local"}
    env.update({k: str(v) for k, v in overrides.items()})
    return env


def _bash(script: str, env: dict, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, "-c", script], capture_output=True, text=True, timeout=timeout,
        cwd=str(PROJECT_ROOT), env=env,
    )


# --- the walk, against a fake /proc tree ---------------------------------------

def _fake_proc(root: Path, procs: dict) -> Path:
    """Write a /proc-shaped tree: pid -> (comm, ppid, argv[, {"pwd": ..., "cwd": ...}])."""
    root.mkdir(parents=True, exist_ok=True)
    for pid, (comm, ppid, argv, *where) in procs.items():
        d = root / str(pid)
        d.mkdir()
        (d / "stat").write_text(
            f"{pid} ({comm}) S {ppid} {pid} {pid} 0 -1 4194304 100 0 0 0\n", encoding="utf-8")
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        for name, folder in (where[0] if where else {}).items():
            if name == "pwd":
                (d / "environ").write_bytes(f"HOME=/root\0PWD={folder}\0OLDPWD=/\0".encode())
            else:
                Path(folder).mkdir(parents=True, exist_ok=True)
                try:
                    (d / "cwd").symlink_to(folder, target_is_directory=True)
                except OSError:
                    pytest.skip("this host makes no symlink without a special right")
    return root


def _walk(tmp_path: Path, start: int, procs: dict, **env) -> subprocess.CompletedProcess:
    root = _fake_proc(tmp_path / "proc", procs)
    script = (
        "set -u\n"
        f'source "{UNDER_PYTEST_SH.as_posix()}"\n'
        f'under_pytest {start} "{root.as_posix()}"\n'
        'echo "RC=$? HOW=${_up_how}"\n'
    )
    return _bash(script, _env(tmp_path, **env), timeout=30)


def _chain(argv, comm="python3", **where):
    """A wrapper (300) under the process whose argv is under test (200), under a shell, under init."""
    return {
        300: ("bash", 200, ["bash", "-c", "wrapper"]),
        200: (comm, 100, list(argv), where),
        100: ("bash", 1, ["bash"]),
        1: ("init", 0, ["/sbin/init"]),
    }


@pytest.mark.parametrize("argv", [
    ["python3", "-u", "-m", "pytest", "-q", "core/scripts/tests"],
    ["/usr/bin/python3", "/usr/local/bin/pytest", "tests/"],
    ["/venv/bin/py.test", "-x"],
    ["python3", "-mpytest", "tests/"],
    ["python3", "-m", "py.test"],
], ids=["dash-m", "console-script", "py-dot-test", "joined-m", "dash-m-alias"])
def test_walk_names_a_pytest_ancestor(tmp_path, argv):
    r = _walk(tmp_path, 300, _chain(argv))
    assert "RC=0" in r.stdout and "ancestor pid 200" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("argv", [
    ["python3", "-m", "http.server", "8000"],
    ["bash", "-c", "pytest -q tests"],          # ONE item that merely mentions pytest
    ["/srv/pytester/run.sh"],                    # pytest as a substring of a longer name
    ["/opt/pytest-suite/run"],                   # a directory name that contains pytest
    ["ssh", "host", "echo", "pytest-done"],
], ids=["other-module", "shell-line", "longer-name", "dir-name", "word-with-suffix"])
def test_walk_ignores_a_command_line_that_only_mentions_pytest(tmp_path, argv):
    r = _walk(tmp_path, 300, _chain(argv))
    assert "RC=1" in r.stdout, r.stdout + r.stderr


def test_walk_checks_the_start_process_itself(tmp_path):
    r = _walk(tmp_path, 200, _chain(["python3", "-m", "pytest"]))
    assert "RC=0" in r.stdout and "ancestor pid 200" in r.stdout, r.stdout + r.stderr


def test_walk_examines_pid_1_because_a_container_can_run_pytest_as_its_entrypoint(tmp_path):
    procs = {300: ("bash", 1, ["bash", "-c", "wrapper"]), 1: ("python3", 0, ["python3", "-m", "pytest"])}
    r = _walk(tmp_path, 300, procs)
    assert "RC=0" in r.stdout and "ancestor pid 1" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("argv", [
    ["bash", "core/scripts/tests/test_guardrails_update_field_argv.sh"],
    ["bash", "/clone/core/scripts/tests/test_iteration_commit.sh"],
    ["bash", "./core/scripts/tests/test_x.sh"],
    ["bash", "/clone/tests/test_y.sh"],
    ["bash", "/clone/core/scripts/tests/test_z.py"],
    ["bash", "tests/test_runner.py"],
    ["/usr/bin/bash", "-x", "core/scripts/tests/test_x.sh", "--quick"],
    ["python3", "core/scripts/tests/test_z.py"],
    ["bash", "/srv/a folder/core/scripts/tests/test_x.sh"],
], ids=[
    "guardrails-argv-sh", "iteration-commit-sh", "relative-dot-slash",
    "bare-tests-dir", "py-under-tests", "test-py-below-tests",
    "option-before-the-script", "python-runs-it", "folder-with-a-space",
])
def test_walk_names_a_shell_test_ancestor_below_a_tests_folder(tmp_path, argv):
    """: a test run by hand with bash leaves a store service behind.

    The two named shell tests (core/scripts/tests/test_guardrails_update_field_argv.sh
    and test_iteration_commit.sh) are invoked as `bash <path>`, which names no pytest and
    carries no PYTEST_CURRENT_TEST, so under_pytest returned "not a test" and the wrapper
    booted a real daemon into the shared runtime dir that outlived the run. A shell test
    that needs a service sets its own runtime folder and stops it in a trap; the detector
    must see the test_*-below-a-tests-folder ancestor so the shared dir is never claimed.
    """
    r = _walk(tmp_path, 300, _chain(argv, comm="bash"))
    assert "RC=0" in r.stdout and "ancestor pid 200" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("argv", [
    ["bash", "core/scripts/tests/helper.sh"],       # in a tests folder but not test_*
    ["bash", "core/scripts/test_helpers.py"],       # test_* but not below a tests folder
    ["bash", "core/scripts/test_helper_lib.py"],    # test_* but not below tests/
    ["bash", "tests/helper_lib.py"],                # tests/ folder but not test_*
    ["bash", "-c", "echo 'bash tests/test_x.sh'"],  # ONE item mentioning it, spaces included
    ["bash", "-lc", "bash core/scripts/tests/test_x.sh"],  # a line that ENDS in one: its child is asked
    ["bash", "core/scripts/aspirations-update-goal.sh", "g-1", "progress_note",
     "done; see core/scripts/tests/test_x.py"],            # a note that ends in one
    ["bash", "core/scripts/a-tool.sh", "--files", "core/scripts/tests/test_x.py"],  # given to a tool
    ["git", "add", "core/scripts/tests/test_x.py"],        # no shell and no python
], ids=["helper-sh", "test-helpers-not-tests", "helper-lib", "helper-in-tests", "shell-line-mention",
        "shell-line-that-ends-in-one", "note-that-ends-in-one", "path-given-to-a-tool", "other-program"])
def test_walk_still_ignores_a_test_named_file_that_is_not_the_test_caller(tmp_path, argv):
    """The negative control: a test_* name or a tests/ path alone is not enough.

    Only a file NAMED test_* BELOW a tests folder counts, and only as the script that a
    shell or a python runs. A helper.sh inside tests/, a test_helpers.py outside tests/,
    a note that ends in such a path or the path given to another tool must stay "not a
    test", or the detector would refuse an ordinary agent's spawn.
    """
    r = _walk(tmp_path, 300, _chain(argv, comm="bash"))
    assert "RC=1" in r.stdout, r.stdout + r.stderr


INSIDE = [["bash", "test_x.sh"], ["/bin/bash", "./test_x.sh"], ["python3", "test_z.py"], ["bash", "sub/test_x.sh"]]
INSIDE_IDS = ["bare-name", "dot-slash", "python", "folder-below"]


@pytest.mark.parametrize("argv", INSIDE, ids=INSIDE_IDS)
def test_walk_names_a_test_started_from_inside_its_tests_folder(tmp_path, argv):
    """: `bash test_x.sh` and `./test_x.sh` name no tests folder, so the folder the
    script was started from decides. Its starter exported that as PWD; the script may have left it."""
    r = _walk(tmp_path, 300, _chain(argv, comm="bash", pwd="/clone/core/scripts/tests"))
    assert "RC=0" in r.stdout and "ancestor pid 200" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("argv", INSIDE, ids=INSIDE_IDS)
def test_walk_asks_the_working_folder_when_the_starter_exported_no_pwd(tmp_path, argv):
    r = _walk(tmp_path, 300, _chain(argv, comm="bash", cwd=tmp_path / "clone/core/scripts/tests"))
    assert "RC=0" in r.stdout and "ancestor pid 200" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("argv, folder", [
    (["bash", "test_x.sh"], "clone/core/scripts"),                       # test_* started outside a tests folder
    (["bash", "test_x.sh"], "clone/mytests/tests-old"),                  # tests only as a part of a name
    (["bash", "../aspirations-update-goal.sh", "g-1", "test_x.sh"], "clone/core/scripts/tests"),
    (["bash", "helper.sh"], "clone/core/scripts/tests"),
    (["bash", "/clone/core/scripts/test_x.sh"], "clone/core/scripts/tests"),   # a full path says where it is
    (["bash", "-c", "bash test_x.sh"], "clone/core/scripts/tests"),
    (["git", "add", "test_x.sh"], "clone/core/scripts/tests"),
], ids=["outside", "part-of-a-name", "given-to-a-tool", "helper", "full-path-elsewhere", "shell-line", "other-program"])
def test_walk_still_ignores_an_ordinary_call_made_inside_a_tests_folder(tmp_path, argv, folder):
    """The negative control: standing in a tests folder makes no call a test."""
    where = tmp_path / folder
    r = _walk(tmp_path, 300, _chain(argv, comm="bash", pwd=where.as_posix(), cwd=where))
    assert "RC=1" in r.stdout, r.stdout + r.stderr


@needs_proc
@pytest.mark.parametrize("leave", ["", "cd /\n"], ids=["stays", "leaves-its-folder"])
@pytest.mark.parametrize("call", ['"{bash}" test_probe.sh', "./test_probe.sh"], ids=["bash-name", "dot-slash"])
def test_a_real_script_started_from_inside_its_tests_folder_is_named(tmp_path, call, leave):
    """The same against the real /proc. The walk meets the script before it meets this pytest."""
    folder = tmp_path / "clone" / "core" / "scripts" / "tests"
    folder.mkdir(parents=True)
    probe = folder / "test_probe.sh"
    probe.write_text(
        "#!/usr/bin/env bash\nset -u\n" + leave +
        f'source "{UNDER_PYTEST_SH.as_posix()}"\n'
        'under_pytest\necho "RC=$? HOW=${_up_how}"\n', encoding="utf-8")
    probe.chmod(0o755)
    r = _bash(f'cd "{folder.as_posix()}" && ' + call.format(bash=BASH) + "\n:", _env(tmp_path), timeout=30)
    assert "RC=0" in r.stdout and "test script ancestor" in r.stdout, r.stdout + r.stderr


@needs_proc
@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps a folder that a process stands in")
def test_a_deleted_working_folder_prints_nothing(tmp_path):
    """Review of PR 802: pwd said "error retrieving current directory" on the caller's stderr."""
    gone = tmp_path / "gone"
    gone.mkdir()
    p = subprocess.Popen(["sleep", "30"], cwd=gone)
    try:
        gone.rmdir()
        r = _bash(f'. "{UNDER_PYTEST_SH.as_posix()}"; _up_started_in /proc/{p.pid}; printf "[%s]" "$_up_cwd"', _env(tmp_path))
    finally:
        p.kill()
        p.wait()
    assert (r.stdout, r.stderr) == ("[]", "")


def test_a_comm_with_spaces_and_parens_does_not_derail_the_walk(tmp_path):
    procs = _chain(["python3", "-m", "pytest"])
    procs[300] = ("a) b (c", 200, ["bash", "-c", "wrapper"])
    r = _walk(tmp_path, 300, procs)
    assert "RC=0" in r.stdout, r.stdout + r.stderr


def test_a_cycle_in_the_chain_ends_the_walk(tmp_path):
    procs = {300: ("bash", 301, ["bash"]), 301: ("bash", 300, ["bash"])}
    r = _walk(tmp_path, 300, procs)
    assert "RC=1" in r.stdout, r.stdout + r.stderr


def test_an_unreadable_chain_fails_open(tmp_path):
    procs = {300: ("bash", 7777, ["bash"])}          # 7777 has no entry
    r = _walk(tmp_path, 300, procs)
    assert "RC=1" in r.stdout, r.stdout + r.stderr
    r = _walk(tmp_path / "other", 4242, {})          # the start pid itself is absent
    assert "RC=1" in r.stdout, r.stdout + r.stderr


def test_the_env_var_alone_is_enough_and_is_reported(tmp_path):
    r = _walk(tmp_path, 300, {}, PYTEST_CURRENT_TEST="t.py::probe (call)")
    assert "RC=0" in r.stdout and "t.py::probe (call)" in r.stdout, r.stdout + r.stderr


# --- rt_ensure_running, below the real pytest ----------------------------------

def _ensure_harness() -> str:
    """The real rt_ensure_running with the daemon DOWN; every action beyond the decision is a stub."""
    return (
        "set -u\n"
        f'source "{RUNTIME_SH.as_posix()}"\n'
        "rt_is_up() { return 1; }\n"
        "rt_acquire_spawn_lock() { return 0; }\n"
        "rt_release_spawn_lock() { :; }\n"
        "rt_wait_for_ready() { echo WAITED; return 1; }\n"
        "rt_spawn() { echo SPAWN_CALLED; }\n"
        "rt_ensure_running\n"
        'echo "RC=$?"\n'
    )


def _pid1_is_pytest(tmp_path: Path) -> bool:
    script = f'source "{UNDER_PYTEST_SH.as_posix()}"; under_pytest 1; echo "RC=$?"'
    return "RC=0" in _bash(script, _env(tmp_path), timeout=30).stdout


@needs_proc
def test_the_real_pytest_ancestry_is_recognised_with_a_scrubbed_env(tmp_path):
    script = (
        "set -u\n"
        f'source "{UNDER_PYTEST_SH.as_posix()}"\n'
        "under_pytest\n"
        'echo "RC=$? HOW=${_up_how}"\n'
    )
    r = _bash(script, _env(tmp_path))
    argv = [a.decode(errors="replace") for a in Path("/proc/self/cmdline").read_bytes().split(b"\0") if a]
    assert "RC=0" in r.stdout, (
        f"a child of this pytest process with no PYTEST_CURRENT_TEST was not recognised as "
        f"under pytest. This process was launched as {argv!r}; teach _under_pytest.sh that shape. "
        f"stdout={r.stdout!r} stderr={r.stderr!r}"
    )


@needs_proc
def test_a_scrubbed_env_below_pytest_does_not_spawn_into_the_shared_dir(tmp_path):
    r = _bash(_ensure_harness(), _env(tmp_path))
    assert "SPAWN_CALLED" not in r.stdout, (
        f"a test with an env= dict started a daemon into the SHARED runtime dir. {r.stdout!r} {r.stderr!r}"
    )
    assert "WAITED" not in r.stdout, (
        "the refusal must come before the readiness wait, or every wrapper burns the whole window"
    )
    assert "RC=1" in r.stdout, r.stdout + r.stderr
    assert "auto-spawn suppressed" in r.stderr, r.stderr


@needs_proc
def test_control_the_allow_variable_lets_the_spawn_through(tmp_path):
    r = _bash(_ensure_harness(), _env(tmp_path, MIND_ALLOW_SHARED_DAEMON_FROM_TEST="1"))
    assert "SPAWN_CALLED" in r.stdout, r.stdout + r.stderr


@needs_proc
def test_control_an_isolated_runtime_dir_lets_the_spawn_through(tmp_path):
    r = _bash(_ensure_harness(), _env(tmp_path, RT_DIR=tmp_path / "rt"))
    assert "SPAWN_CALLED" in r.stdout, r.stdout + r.stderr


@needs_proc
def test_the_pin_still_suppresses_and_still_says_so(tmp_path):
    r = _bash(_ensure_harness(), _env(tmp_path, RT_NO_AUTOSPAWN="1"))
    assert "SPAWN_CALLED" not in r.stdout and "RC=1" in r.stdout, r.stdout + r.stderr
    assert "RT_NO_AUTOSPAWN=1" in r.stderr, r.stderr


@needs_proc
def test_control_a_process_outside_pytest_is_not_suppressed(tmp_path):
    """The same harness, orphaned: its parent exits at once, so the chain no longer ends in pytest."""
    if _pid1_is_pytest(tmp_path):
        pytest.skip("pid 1 is a pytest process (a container entrypoint): a detached process cannot leave it")
    harness = tmp_path / "harness.sh"
    harness.write_text(
        "set -u\n"
        f'source "{UNDER_PYTEST_SH.as_posix()}"\n'
        "under_pytest\n"
        'echo "UP_RC=$?"\n'
        + _ensure_harness()
        + "echo DONE\n",
        encoding="utf-8",
    )
    out = tmp_path / "orphan.out"
    subprocess.run(
        [BASH, "-c", f'"{BASH}" "{harness.as_posix()}" > "{out.as_posix()}" 2>&1 < /dev/null &'],
        env=_env(tmp_path), cwd=str(PROJECT_ROOT), timeout=30,
    )
    text = ""
    deadline = time.time() + 45
    while time.time() < deadline:
        text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
        if "DONE" in text:
            break
        time.sleep(0.2)
    assert "DONE" in text, f"the orphaned harness never finished: {text!r}"
    assert "UP_RC=1" in text, f"an orphaned process still read as under pytest: {text!r}"
    assert "SPAWN_CALLED" in text, f"a process outside pytest was refused the spawn: {text!r}"


# --- the real rt_spawn ---------------------------------------------------------

def _rt_spawn_script() -> str:
    return (
        "set -u\n"
        f'source "{RUNTIME_SH.as_posix()}"\n'
        "rt_python_launcher() { :; }\n"      # a regressed gate must not be able to start a real daemon
        "rt_spawn\n"
        'echo "RC=$?"\n'
    )


@needs_proc
def test_the_real_rt_spawn_refuses_a_scrubbed_env_claim(tmp_path):
    log = tmp_path / "spawn.log"
    env = _env(tmp_path, RT_SPAWN_LOG=log, RT_PID_FILE=tmp_path / "daemon.pid")
    r = _bash(_rt_spawn_script(), env)
    text = log.read_text(encoding="utf-8") if log.exists() else ""
    assert "RC=0" in r.stdout, r.stdout + r.stderr
    assert "REFUSED: pytest parent" in text, f"rt_spawn did not refuse. log={text!r}"
    assert "Set RT_DIR to a tmp dir" in text and "MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1" in text, text


@needs_proc
def test_control_the_real_rt_spawn_passes_the_gate_with_the_allow_variable(tmp_path):
    log = tmp_path / "spawn.log"
    env = _env(tmp_path, RT_SPAWN_LOG=log, RT_PID_FILE=tmp_path / "daemon.pid",
               MIND_ALLOW_SHARED_DAEMON_FROM_TEST="1")
    r = _bash(_rt_spawn_script(), env)
    text = log.read_text(encoding="utf-8") if log.exists() else ""
    assert "RC=0" in r.stdout, r.stdout + r.stderr
    assert "REFUSED" not in text, f"the allow variable did not lift the refusal. log={text!r}"


# --- the launcher, from a copy of itself ---------------------------------------

def _mini_tree(root: Path) -> Path:
    """A copy of the launcher and what it sources, whose own 'shared' runtime dir is tmp."""
    sourced = set(re.findall(r'source "$SCRIPT_DIR/([\w.-]+)"', START_SH.read_text(encoding="utf-8")))
    missing = sourced - set(LAUNCHER_FILES)
    assert not missing, f"mind-api-start.sh now sources {sorted(missing)}: add them to LAUNCHER_FILES"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in LAUNCHER_FILES:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    (root / "mind_api" / "state").mkdir(parents=True)
    return root


def _stop_stray_daemon(state: Path) -> None:
    """Never leave a daemon behind, even in a host where the copy could start one."""
    pid_file = state / "daemon.pid"
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text().strip()), 15)
        except (OSError, ValueError):
            pass


@needs_proc
def test_the_launcher_refuses_a_scrubbed_env_claim_of_the_shared_dir(tmp_path):
    tree = _mini_tree(tmp_path / "tree")
    state = tree / "mind_api" / "state"
    try:
        r = subprocess.run(
            [BASH, (tree / "core/scripts/mind-api-start.sh").as_posix(), "--restart"],
            capture_output=True, text=True, timeout=60, cwd=str(tree), env=_env(tmp_path),
        )
        log = (state / "spawn.log").read_text(encoding="utf-8") if (state / "spawn.log").exists() else ""
        assert r.returncode == 1, f"expected the refusal, rc={r.returncode} stderr={r.stderr!r}"
        assert "REFUSED" in r.stderr and "SHARED" in r.stderr, r.stderr
        assert "spawning daemon" not in log, f"the launcher went on to spawn. log={log!r}"
        assert not (state / "daemon.pid").exists() and not (state / "daemon.port").exists()
    finally:
        _stop_stray_daemon(state)


@needs_proc
def test_control_the_launcher_gets_past_the_gate_with_the_allow_variable(tmp_path):
    if shutil.which("timeout") is None:
        pytest.skip("needs coreutils timeout to cut the launcher off once it has started to spawn")
    tree = _mini_tree(tmp_path / "tree")
    state = tree / "mind_api" / "state"
    try:
        subprocess.run(
            ["timeout", "5", BASH, (tree / "core/scripts/mind-api-start.sh").as_posix(), "--restart"],
            capture_output=True, text=True, timeout=60, cwd=str(tree),
            env=_env(tmp_path, MIND_ALLOW_SHARED_DAEMON_FROM_TEST="1"),
        )
        log = (state / "spawn.log").read_text(encoding="utf-8") if (state / "spawn.log").exists() else ""
        assert "REFUSED shared-runtime claim" not in log, f"the allow variable did not lift the refusal: {log!r}"
        assert "spawning daemon" in log, f"the launcher never reached its spawn step: {log!r}"
    finally:
        _stop_stray_daemon(state)
