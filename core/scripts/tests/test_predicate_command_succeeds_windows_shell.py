"""command_succeeds on Windows runs the command under Git Bash, never cmd.exe ().

REGRESSION PIN. `subprocess.run(cmd, shell=True)` on Windows IS `cmd.exe /c cmd`. cmd.exe has no
`source`, no `VAR=value cmd` prefix and no single-quote quoting, so a stored command written for bash was
read by a different shell: a `|` inside '...' split the line into a pipeline, and
`source core/scripts/_paths.sh && ...` (an ALLOWED_COMMAND_PREFIXES entry) died on its first word with an
rc outside LAUNCH_FAILURE_RCS (126, 127), so the verdict was a plain "false", not a launch failure. Measured
over the stored corpus on 2026-11-25: 218 of 425 stored commands use a shape cmd.exe reads differently.

The fix hands the command to Git Bash as ONE `-c` argument, with no shell in between. guard-133's concern
(CreateProcess cannot launch the extensionless python3 shim) is untouched: Python launches bash.exe, a real
executable, and bash resolves the shim.

WHAT RUNS WHERE (stated, not implied):
  * Tests without `windows_only` run on any host. They SIMULATE the nt branch (`predicate.os.name == "nt"`
    plus a stub Git Bash path) and pin the argv the evaluator hands to subprocess.run, plus one run of a real
    bash on the simulated route. They cannot reproduce cmd.exe's own parsing: that is why the
    `windows_only` tests exist.
  * The `windows_only` tests evaluate a real predicate through the real evaluator and the real resolver.
    They are SKIPPED on a POSIX host, so a POSIX run never executes them.
"""

import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "core" / "scripts"))

import _runtime_bash  # noqa: E402
import predicate  # noqa: E402

windows_only = pytest.mark.skipif(
    os.name != "nt", reason="needs a real Windows host: cmd.exe and Git Bash exist nowhere else"
)
posix_only = pytest.mark.skipif(os.name != "posix", reason="asserts the POSIX route")

# A single-quoted argument holding a pipe: cmd.exe splits the line at it, bash does not. The inner pattern
# decides the verdict, so the PASSES/FAILS pair proves the exit code comes from bash's own parse.
QUOTED_PIPE_PASSES = """source core/scripts/_paths.sh && bash -c 'echo a | grep -qE "a|b"'"""
QUOTED_PIPE_FAILS = """source core/scripts/_paths.sh && bash -c 'echo a | grep -qE "x|y"'"""
# The python3 shim lives in a PATH dir that _paths.sh prepends; only bash can resolve it (guard-133).
SHIM_FORM = """source core/scripts/_paths.sh && bash -c 'python3 -c "import sys"'"""

# Every shape is one the allowlist accepts, so each reaches the branch production takes.
SHAPES = {
    "quoted-pipe": QUOTED_PIPE_PASSES,
    "script-with-quoted-pipe-arg": "bash core/scripts/widget-probe.sh --match 'a|b'",
    "source-prefixed": 'source core/scripts/_paths.sh && bash -c "exit 0"',
    "env-prefixed": "STORAGE_BACKEND=local python3 -m pytest core/scripts/tests -q -k 'alpha or beta'",
    "py-launcher": "py -3 -m pytest core/scripts/tests -k 'widget' -q",
}


class _NtOs:
    """The real os module, except that `name` reads "nt": the one attribute the branch tests."""

    name = "nt"

    def __getattr__(self, attr):
        return getattr(os, attr)


@pytest.fixture()
def recorded(monkeypatch):
    """Replace subprocess.run with a recorder that always exits 0; nothing is launched."""
    calls = []

    def fake_run(args, **kw):
        calls.append((args, kw))
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(predicate.subprocess, "run", fake_run)
    return calls


@pytest.fixture()
def windows(monkeypatch, tmp_path):
    """Present as Windows with a Git Bash at an absolute path; returns that path."""
    git_bash = str(tmp_path / "Git" / "bin" / "bash.exe")
    monkeypatch.setattr(predicate, "os", _NtOs())
    monkeypatch.setattr(_runtime_bash, "resolve_bash", lambda: git_bash)
    return git_bash


def _eval(pid, command, timeout=30):
    return predicate._eval_command_succeeds({"id": pid, "command": command, "timeout_seconds": timeout})


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_windows_hands_the_whole_command_to_git_bash_as_one_dash_c_argument(name, windows, recorded, monkeypatch):
    monkeypatch.delenv("MSYS_NO_PATHCONV", raising=False)  # the one variable the evaluator drops; see below
    command = SHAPES[name]
    assert predicate._command_allowed(command), "the shape must be one a goal can store"
    assert predicate._resolve_run_command(command) == command, (
        "no rewrite applies to this shape, so the -c argument must be the stored text verbatim"
    )
    res = _eval(f"win-{name}", command)
    assert res.passed is True, res.reason
    (args, kw), = recorded
    assert args == [windows, "-c", command]
    assert "shell" not in kw, "shell=True on Windows is cmd.exe, which is the bug"
    assert "executable" not in kw
    assert "env" not in kw, "the child must inherit the caller's PATH (the python3 shim dir, guard-133)"
    assert kw["cwd"] == str(PROJECT_ROOT)
    assert kw["capture_output"] is True and kw["timeout"] == 30


@pytest.mark.parametrize(
    "command",
    # The .py target must exist: a missing one is left to bash, which reports rc 127, a launch failure
    # (fresh-eyes review, 2026-12-06; test_predicate_launch_failure.py pins that half).
    ["bash world/scripts/widget-probe.sh --match 'a|b'", "bash core/scripts/predicate.py --match 'a|b'"],
)
def test_windows_hands_over_the_resolved_command_not_the_stored_text(command, windows, recorded, monkeypatch, tmp_path):
    """`bash world/X` and `bash X.py` are rewritten before any shell sees them; bash must get the rewrite."""
    world = tmp_path / "a world"
    monkeypatch.setattr(predicate, "WORLD_DIR", world)
    resolved = predicate._resolve_run_command(command)
    assert resolved != command, "the control: the rewrite must really apply to this shape"
    if "world/" in command:
        assert str(world) in resolved
    _eval("win-resolved", command)
    (args, kw), = recorded
    assert args == [windows, "-c", resolved]


def test_windows_runs_a_stored_command_without_msys_no_pathconv(windows, recorded, monkeypatch):
    """: the selector and predicate-eval export MSYS_NO_PATHCONV=1, and a gate script run under it
    hands native python its own /c/... directory. Only that variable is dropped; the rest is inherited."""
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    monkeypatch.setenv("WIDGET_PROBE_MARK", "kept")
    _eval("win-msys", SHAPES["quoted-pipe"])
    (args, kw), = recorded
    assert args == [windows, "-c", SHAPES["quoted-pipe"]]
    assert "MSYS_NO_PATHCONV" not in kw["env"]
    assert kw["env"]["WIDGET_PROBE_MARK"] == "kept"
    assert kw["env"]["PATH"] == os.environ["PATH"], "the python3 shim dir must still be on PATH (guard-133)"


@windows_only
def test_a_gate_script_opens_its_own_directory_under_msys_no_pathconv(monkeypatch, tmp_path):
    """The real route: a stored command runs a script that hands its `pwd` directory to native python."""
    (tmp_path / "stub.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
    (tmp_path / "gate.sh").write_text(
        'HERE="$(cd "$(dirname "$0")" && pwd)"\npython3 "$HERE/stub.py"\n[ $? -eq 7 ]\n', encoding="utf-8", newline="\n")
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    res = _eval("win-here", f'source core/scripts/_paths.sh && bash "{(tmp_path / "gate.sh").as_posix()}"', timeout=120)
    assert res.passed is True, f"{res.observed_value}: {res.reason}"


def test_windows_without_a_git_bash_keeps_the_previous_route(monkeypatch, recorded):
    """A bare 'bash' is resolve_bash's own last resort, never a path to trust."""
    monkeypatch.setattr(predicate, "os", _NtOs())
    monkeypatch.setattr(_runtime_bash, "resolve_bash", lambda: "bash")
    assert predicate._windows_git_bash() is None
    command = SHAPES["quoted-pipe"]
    _eval("win-no-git-bash", command)
    (args, kw), = recorded
    assert args == command, "the previous behaviour hands the str to the platform shell"
    assert kw["shell"] is True
    assert "executable" not in kw


@pytest.mark.parametrize(
    "spelling",
    ["Windows/System32/bash.exe", "WINDOWS/SYSTEM32/bash.exe", "Windows/system32/bash.exe"],
)
def test_the_system32_wsl_launcher_is_never_used(spelling, monkeypatch, tmp_path, recorded):
    """That bash runs the command in a different filesystem and hangs on a Windows-side script (guard-528)."""
    stub = str(tmp_path / spelling)
    monkeypatch.setattr(predicate, "os", _NtOs())
    monkeypatch.setattr(_runtime_bash, "resolve_bash", lambda: stub)
    assert os.path.isabs(stub), "the control: only the System32 spelling can be what rejects it"
    assert predicate._windows_git_bash() is None
    _eval("win-system32", SHAPES["quoted-pipe"])
    (args, kw), = recorded
    assert args == SHAPES["quoted-pipe"] and kw["shell"] is True


@posix_only
def test_posix_route_is_unchanged_and_never_consults_the_windows_resolver(monkeypatch, recorded):
    def refuse():
        raise AssertionError("POSIX must not consult the Windows bash resolver")

    monkeypatch.setattr(_runtime_bash, "resolve_bash", refuse)
    bash = shutil.which("bash")
    assert bash, "needs a bash on PATH"
    monkeypatch.setenv("MIND_SHELL", bash)
    command = SHAPES["quoted-pipe"]
    res = _eval("posix-unchanged", command)
    assert res.passed is True, res.reason
    (args, kw), = recorded
    assert args == command, "POSIX still hands the str to the shell"
    assert kw["shell"] is True and kw["executable"] == bash
    assert kw["cwd"] == str(PROJECT_ROOT)


@posix_only
def test_quoted_pipe_gets_bashs_own_verdict_on_the_windows_route(monkeypatch):
    """A real bash runs the command on the simulated route: the exit code is bash's, in both directions."""
    bash = shutil.which("bash")
    assert bash, "needs a bash on PATH"
    monkeypatch.setattr(predicate, "os", _NtOs())
    monkeypatch.setattr(_runtime_bash, "resolve_bash", lambda: bash)
    ok = _eval("win-e2e-pass", QUOTED_PIPE_PASSES)
    no = _eval("win-e2e-fail", QUOTED_PIPE_FAILS)
    assert ok.passed is True and ok.observed_value == 0, f"{ok.observed_value}: {ok.reason}"
    assert no.passed is False and no.observed_value == 1, f"{no.observed_value}: {no.reason}"


@windows_only
def test_quoted_pipe_evaluates_under_git_bash_on_windows():
    """Outcome 1 of  on a real host: this was a false under cmd.exe, which has no `source`."""
    # 120 s is the evaluator's cap: sourcing _paths.sh under Git Bash is far slower than on POSIX.
    ok = _eval("win-real-pass", QUOTED_PIPE_PASSES, timeout=120)
    no = _eval("win-real-fail", QUOTED_PIPE_FAILS, timeout=120)
    assert ok.passed is True and ok.observed_value == 0, f"{ok.observed_value}: {ok.reason}"
    assert no.passed is False and no.observed_value == 1, f"{no.observed_value}: {no.reason}"


@windows_only
def test_the_python3_shim_still_resolves_on_windows():
    """Outcome 2 of  on a real host: bash, not CreateProcess, resolves the shim (guard-133)."""
    res = _eval("win-real-shim", SHIM_FORM, timeout=120)
    assert res.passed is True, f"{res.observed_value}: {res.reason}"
