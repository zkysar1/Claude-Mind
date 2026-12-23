"""Regression pins for core/scripts/run-full-suite.sh ().

Two independent defects, both of which made a run in which ZERO framework tests
executed look like a passing run:

1. ORDERING. The wrapper called `python3 run-full-suite.py` BEFORE sourcing
   _paths.sh, and _paths.sh is what puts core/scripts/.python-shim on PATH -- on
   Windows that shim IS `python3` (synthesized from `py`/`python` when
   `python3 -c pass` fails). Under any invocation the PreToolUse bash-agent-inject
   hook does not reach (nohup'd / backgrounded), the call died rc=127 and the
   whole framework half was skipped.

2. MISLEADING LOG. The exit code was already honest (127 propagates), but the
   framework error is line 1 of ~15 while the invisible-suite and domain halves
   still run below it and print green. A reader who reads the tail sees a green
   run. rb-5650 / looks-like-coverage-delivers-none.

The ordering test is STATIC because the failure is Windows-only (on Linux
`python3` is a real binary, so a behavioural test cannot reproduce it here) --
exactly the platform trap that let three defects in g-115-3820 survive a
Linux-only re-test. A static pin catches the regression on every box.

The banner tests are hermetic: the wrapper is copied to a tmp dir so SCRIPT_DIR
resolves there, with a stub run-full-suite.py, a stub _paths.sh, and no
tests/run-invisible-suites.sh / WORLD_PATH -- so no real suite runs.

The stub _paths.sh is load-bearing, not scaffolding. The wrapper hardcodes
`python3`, and the real _paths.sh is what makes that resolve on Windows Git Bash.
An earlier revision of this file omitted it, which left the child depending on
AMBIENT python3: correct on Linux, but on Windows every case returns 127, so the
two rc=127 tests would pass for the WRONG reason and the other four would fail.
Caught by fresh-eyes review of this file's own first commit -- the same
platform-asymmetry trap the ordering test above exists to defend against.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

# parents: [0]=tests [1]=core/scripts [2]=core [3]=repo root
REPO = Path(__file__).resolve().parents[3]
WRAPPER = REPO / "core" / "scripts" / "run-full-suite.sh"
SHIM_DIR = REPO / "core" / "scripts" / ".python-shim"
assert WRAPPER.is_file(), f"wrapper not found at {WRAPPER} -- REPO resolved to {REPO}"

sys.path.insert(0, str(REPO / "core" / "scripts"))
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])


def _lines():
    return WRAPPER.read_text(encoding="utf-8").splitlines()


def _index_of(pred, what):
    for i, line in enumerate(_lines()):
        if pred(line):
            return i
    raise AssertionError(f"could not locate {what} in {WRAPPER}")


# ---------------------------------------------------------------- ordering ---

def test_paths_sourced_before_framework_invocation():
    """_paths.sh must be sourced BEFORE the python3 call it makes resolvable.

    Stage 2 (g-115-12645) indented the framework call: the OFFLOAD leg ships
    `python3 core/scripts/run-full-suite.py` to the REMOTE host (it lives
    inside the _FRAMEWORK_JOB string, which the wrapper hands to batch-job.sh)
    where the local _paths.sh shim ordering is irrelevant. The invariant this
    test guards is about the LOCAL python3 invocation -- the fallback leg
    (pre-stage-1 / no domain tree) that runs on THIS box, where `python3` must
    resolve via the .python-shim that _paths.sh puts on PATH. That leg moved
    into the else-block and is indented, so match the stripped line (the same
    way the _paths.sh source pin below does). Matching `l.startswith("python3 ")`
    broke the pin when the indentation changed (A2 red, 2026-10-19) -- it was
    pinning indentation, not the ordering.
    """
    src = _index_of(
        lambda l: l.strip().startswith("source ") and "_paths.sh" in l,
        "the _paths.sh source",
    )
    call = _index_of(
        lambda l: l.strip().startswith("python3 ") and "run-full-suite.py" in l,
        "the local framework python3 invocation (the fallback leg)",
    )
    assert src < call, (
        f"_paths.sh sourced at line {src + 1} but the framework suite is invoked at "
        f"line {call + 1}. python3 is unresolvable on Windows until _paths.sh puts "
        f".python-shim on PATH, so this ordering skips the ENTIRE framework half "
        f"with rc=127 while the halves below still print green (g-115-3917)."
    )


def test_paths_sourced_after_cygpath_probe():
    """...and AFTER `command -v cygpath`, or the shim can shadow real cygpath.

    The shim dir is gitignored and per-box; on cc-02 it contains a `cygpath`
    passthrough. Sourcing _paths.sh first prepends that dir to PATH, so
    `command -v cygpath` could resolve to the passthrough and defeat the
    g-115-892 POSIX->Windows conversion. Placement is between the two.
    """
    probe = _index_of(
        lambda l: "command -v cygpath" in l, "the cygpath availability probe"
    )
    src = _index_of(
        lambda l: l.strip().startswith("source ") and "_paths.sh" in l,
        "the _paths.sh source",
    )
    assert probe < src, (
        f"cygpath probed at line {probe + 1} but _paths.sh sourced at line "
        f"{src + 1}. Sourcing first can put a .python-shim/cygpath passthrough "
        f"ahead of the real MSYS2 cygpath (g-115-3917)."
    )


def test_domain_block_does_not_re_source_paths():
    """The domain hook must reuse the hoisted source, not re-source it.

    Not cosmetic: two sources meant two chances to disagree about WORLD_PATH.
    """
    text = WRAPPER.read_text(encoding="utf-8")
    assert text.count('source "$SCRIPT_DIR/_paths.sh"') == 1, (
        "run-full-suite.sh should source _paths.sh exactly once (hoisted above the "
        "framework call); the domain block reuses WORLD_PATH from it."
    )


# ------------------------------------------------------------ tail banner ---

def _stage_wrapper(tmp_path, stub_exit_code):
    """Copy the wrapper into a hermetic tmp dir beside a stubbed framework suite.

    The stub leaves suite-ran.marker, so a test can tell "the suite ran" from "the
    wrapper refused before it" (g-115-15778).
    """
    shutil.copy(WRAPPER, tmp_path / "run-full-suite.sh")
    (tmp_path / "run-full-suite.py").write_text(
        "import pathlib, sys\n"
        "pathlib.Path(__file__).with_name('suite-ran.marker').write_text('ran')\n"
        f"sys.exit({stub_exit_code})\n",
        encoding="utf-8",
    )
    # Stub _paths.sh so `python3` resolves in the child on EVERY platform. The
    # wrapper hardcodes python3; the real _paths.sh is what makes it resolvable on
    # Windows Git Bash. Omitting this leaves the child on AMBIENT python3, which is
    # fine on Linux and returns 127 for every case on Windows. Mirrors the
    # established pattern in test_verified_wm_set.py. Sets ONLY PATH, so WORLD_PATH
    # stays unset and the domain block is still skipped.
    (tmp_path / "_paths.sh").write_text(
        'command -v python3 >/dev/null 2>&1 || export PATH="%s:$PATH"\n'
        % SHIM_DIR.as_posix(),
        encoding="utf-8",
    )
    return tmp_path / "run-full-suite.sh"


def _clean_env(**extra):
    """The child's environment. No tests/run-invisible-suites.sh and WORLD_PATH
    scrubbed -> both trailing halves are skipped, so a run is fast and hermetic.
    BODY_ROLE and the detach override are scrubbed too: a worker Body exports
    BODY_ROLE=worker on every Bash call, and the wrapper now reads it, so an ambient
    value must not change what a test measures (g-115-15778)."""
    env = dict(os.environ)
    for k in ("WORLD_PATH", "WORLD_DIR", "MIND_WORLD", "BODY_ROLE",
              "RUN_FULL_SUITE_ALLOW_WORKER_DETACH"):
        env.pop(k, None)
    env["STORAGE_BACKEND"] = "local"  # guard-955
    env.update(extra)
    return env


def _run_wrapper(tmp_path, stub_exit_code):
    """Run the wrapper in a hermetic tmp dir with a stubbed framework suite."""
    wrapper = _stage_wrapper(tmp_path, stub_exit_code)
    return subprocess.run(
        [BASH, str(wrapper)],
        capture_output=True, text=True, env=_clean_env(), cwd=str(tmp_path), timeout=120,
    )


def test_banner_names_did_not_run_on_127(tmp_path):
    """rc=127 means the suite never executed -- a setup failure, not a red."""
    r = _run_wrapper(tmp_path, 127)
    assert r.returncode == 127, f"exit contract changed: {r.returncode}"
    assert "FRAMEWORK HALF DID NOT RUN" in r.stdout, (
        f"no did-not-run banner for rc=127. stdout={r.stdout!r}"
    )
    assert "ZERO framework tests executed" in r.stdout
    # The distinction is the point: 127 must NOT read as a test failure.
    assert "DID NOT PASS" not in r.stdout


@pytest.mark.parametrize("rc", [1, 2, 3])
def test_banner_names_did_not_pass_on_other_failures(tmp_path, rc):
    """Non-127 failures keep their exit code AND get a tail banner."""
    r = _run_wrapper(tmp_path, rc)
    assert r.returncode == rc, (
        f"exit contract changed for rc={rc}: got {r.returncode}. "
        f"2 means INVALID/contended and must never be downgraded."
    )
    assert "FRAMEWORK HALF DID NOT PASS" in r.stdout, (
        f"no did-not-pass banner for rc={rc}. stdout={r.stdout!r}"
    )
    assert f"rc={rc}" in r.stdout


def test_no_banner_on_clean_run(tmp_path):
    """A clean framework half must stay silent -- a banner on green would train
    the reader to ignore it, which is the failure this banner exists to fix."""
    r = _run_wrapper(tmp_path, 0)
    assert r.returncode == 0, f"clean run should exit 0, got {r.returncode}"
    assert "FRAMEWORK HALF" not in r.stdout, (
        f"banner fired on a clean run. stdout={r.stdout!r}"
    )


def test_banner_is_last_thing_printed(tmp_path):
    """The banner must be at the TAIL -- that is the whole fix.

    The original error is line 1 of ~15; readers (and `| tail -40`) see the end.
    """
    r = _run_wrapper(tmp_path, 127)
    tail = [l for l in r.stdout.splitlines() if l.strip()][-4:]
    assert any("FRAMEWORK HALF DID NOT RUN" in l for l in tail), (
        f"banner is not in the last 4 non-empty stdout lines: {tail!r}"
    )


# ------------------------------------- worker detached-run refusal ---------
# : 10 of 15 suite launches by worker Bodies in 7 days were detached, and the
# Body's own next commit voids a detached run (suite-run-voided-by-loop-merge.md). These
# drive the REAL wrapper through the real launch shapes, the documented nohup recipe
# included, so they are behavioural. They are Linux-only: the predicate reads /proc and
# FAILS OPEN anywhere else, which is the designed posture, not a gap to test.

requires_proc = pytest.mark.skipif(
    not (Path("/proc/self/status").exists() and hasattr(signal, "SIGHUP")
         and shutil.which("nohup")),
    reason="the detach predicate reads /proc and the shapes need nohup; it fails open elsewhere",
)

# Every launch goes through this helper, which SETS the launching process's SIGHUP
# disposition instead of inheriting whoever started pytest: under a nohup'd pytest every
# "the launcher is not ignoring SIGHUP" arm would silently become the opposite arm.
# execv keeps the pid, so no process is added between the launcher and the wrapper.
_SIGHUP_EXEC = (
    "import os, signal, sys\n"
    "signal.signal(signal.SIGHUP, getattr(signal, sys.argv[1]))\n"
    "os.execv(sys.argv[2], sys.argv[2:])\n"
)

# How each shape reaches the wrapper ($0 is the wrapper path, "$@" its arguments).
_LAUNCHERS = {
    # The documented recipe, whole: nohup env ... > LOG 2>&1 < /dev/null &
    "recipe": (
        "nohup env MIND_AGENT=alpha MIND_SID=sid STORAGE_BACKEND=local "
        'bash "$0" "$@" > "$LAUNCH_LOG" 2>&1 < /dev/null & wait $!'
    ),
    "nohup": 'nohup bash "$0" "$@"; exit $?',
    # stderr discarded AND a pipe: the signal must still arrive (guard-5596).
    "piped": 'nohup bash "$0" "$@" 2>/dev/null | cat; exit $PIPESTATUS',
}


def _launch(tmp_path, shape, *, role="worker", override=None, args=(), stub_exit_code=0,
            parent_sighup="SIG_DFL"):
    """Run the staged wrapper the way `shape` launches it -> (rc, output, suite_ran).

    "foreground" and "setsid" exec the wrapper itself; the others go through a launcher
    shell (the wrapper's parent), whose SIGHUP disposition is parent_sighup.
    """
    wrapper = _stage_wrapper(tmp_path, stub_exit_code)
    log = tmp_path / "launch.log"
    extra = {"LAUNCH_LOG": str(log)}
    if role is not None:
        extra["BODY_ROLE"] = role
    if override is not None:
        extra["RUN_FULL_SUITE_ALLOW_WORKER_DETACH"] = override
    if shape in _LAUNCHERS:
        argv = [BASH, "-c", _LAUNCHERS[shape], str(wrapper), *args]
    else:
        argv = [BASH, str(wrapper), *args]
    r = subprocess.run(
        [sys.executable, "-I", "-c", _SIGHUP_EXEC, parent_sighup, *argv],
        capture_output=True, text=True, env=_clean_env(**extra), cwd=str(tmp_path),
        timeout=120, start_new_session=(shape == "setsid"),
    )
    out = r.stdout + (log.read_text(encoding="utf-8") if log.exists() else "")
    return r.returncode, out, (tmp_path / "suite-ran.marker").exists()


@requires_proc
def test_worker_foreground_launch_is_not_refused(tmp_path):
    """The in-turn route a worker is TOLD to use must keep working. This is the control
    arm of every refusal test below: same role, same helper, only the launch differs."""
    rc, out, ran = _launch(tmp_path, "foreground")
    assert rc == 0 and ran, f"a foreground worker run must reach the suite: rc={rc} out={out!r}"
    assert "REFUSED" not in out, out


@requires_proc
@pytest.mark.parametrize("shape,how", [
    ("recipe", "nohup"), ("nohup", "nohup"), ("piped", "nohup"), ("setsid", "setsid"),
])
def test_worker_detached_launch_is_refused(tmp_path, shape, how):
    rc, out, ran = _launch(tmp_path, shape)
    assert rc == 3, f"a detached worker launch must exit 3 (setup), got {rc}: {out!r}"
    assert "REFUSED" in out and how in out.splitlines()[0], out
    assert not ran, "the framework suite must not run behind a refusal"


@requires_proc
@pytest.mark.parametrize("shape", ["recipe", "setsid"])
@pytest.mark.parametrize("role", [None, "reducer"])
def test_a_non_worker_may_still_detach(tmp_path, shape, role):
    """The rule keeps the reducer wording (detach and poll): the gate is keyed on the
    ROLE, so refusing a non-worker here would be a regression for every other Body."""
    rc, out, ran = _launch(tmp_path, shape, role=role)
    assert rc == 0 and ran and "REFUSED" not in out, (rc, out)


@requires_proc
def test_override_lets_a_detached_worker_run_and_says_why(tmp_path):
    rc, out, ran = _launch(tmp_path, "recipe", override="quiet-box overnight run")
    assert rc == 0 and ran and "REFUSED" not in out, (rc, out)
    assert "ALLOWED: quiet-box overnight run" in out, out


@requires_proc
def test_an_empty_override_does_not_allow(tmp_path):
    rc, out, ran = _launch(tmp_path, "recipe", override="")
    assert rc == 3 and not ran and "REFUSED" in out, (rc, out)


@requires_proc
@pytest.mark.parametrize("arg,refused", [
    ("--triage", False),        # runs no suite: it re-reads chunk logs (the lock section skips it too)
    ("--print-out-dir", True),  # refused before the question-flag answer below: runs nothing either way
    ("--help", True),           # the same
])
def test_only_triage_is_exempt_from_the_refusal(tmp_path, arg, refused):
    rc, out, ran = _launch(tmp_path, "recipe", args=(arg,))
    if refused:
        assert rc == 3 and not ran and "REFUSED" in out, (rc, out)
    else:
        assert rc == 0 and ran and "REFUSED" not in out, (rc, out)


@requires_proc
def test_a_launcher_that_itself_ignores_sighup_is_not_read_as_a_choice(tmp_path):
    """nohup under a launching shell that ALREADY ignores SIGHUP: the wrapper cannot tell
    the caller's posture from the Body's choice, so it does not refuse. This is the
    documented exempt population, pinned so widening it is a deliberate edit."""
    rc, out, ran = _launch(tmp_path, "nohup", parent_sighup="SIG_IGN")
    assert rc == 0 and ran and "REFUSED" not in out, (rc, out)


def test_refusal_precedes_the_tree_lock_and_the_suite_call():
    """A refused launch must leave no trace: no lock taken, no suite call made."""
    refuse = _index_of(lambda l: "run-full-suite: REFUSED --" in l, "the refusal banner")
    lock = _index_of(lambda l: 'tree-lock.sh" acquire' in l, "the working-tree lock acquire")
    call = _index_of(
        lambda l: l.strip().startswith("python3 ") and "run-full-suite.py" in l,
        "the local framework python3 invocation",
    )
    assert refuse < lock < call, (
        f"refusal banner at line {refuse + 1}, tree-lock acquire at line {lock + 1}, "
        f"framework call at line {call + 1}: the refusal must come first."
    )


# ------------------------------------------------- question flags answered ---
# -h/--help and --print-out-dir are questions the .py answers and exits on. The wrapper used
# to carry on into the tree lock and every half, so asking one started a run (guard-4771,
# guard-5459): 28 such calls by worker Bodies in 7 days, 18 holding the Body 60 s or more
# (fleet census, 2026-11-25). The stand-ins below LOG when a launch reaches them, and the
# bare-run control proves each one is reachable, so an absence is a measurement.

def _stage_observed(tmp_path):
    """The staged wrapper with a stub .py that logs its argv and answers the question flags
    the way the real one does, plus stand-ins for the tree lock and the invisible half that
    log when they run. Returns (wrapper, calls_log)."""
    wrapper = _stage_wrapper(tmp_path, 0)
    calls = tmp_path / "calls.log"
    out_dir = tmp_path / "out"
    (tmp_path / "run-full-suite.py").write_text(
        "import pathlib, sys\n"
        "a = sys.argv[1:]\n"
        f"open({str(calls)!r}, 'a', encoding='utf-8').write('py ' + ' '.join(a) + '\\n')\n"
        "if '-h' in a or '--help' in a:\n"
        "    print('usage: run-full-suite.py [-h] (stub)'); sys.exit(0)\n"
        "if '--print-out-dir' in a:\n"
        f"    pathlib.Path({str(out_dir)!r}).mkdir(exist_ok=True); print({str(out_dir)!r}); sys.exit(0)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    (tmp_path / "tree-lock.sh").write_text(
        f'echo "lock $1" >> "{calls.as_posix()}"\n', encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "run-invisible-suites.sh").write_text(
        f'echo "invisible" >> "{calls.as_posix()}"\n'
        'echo "invisible-suites: 1/1 files passed, 0 quarantined"\n',
        encoding="utf-8",
    )
    return wrapper, calls


@pytest.mark.parametrize("args", [
    ("--help",), ("-h",), ("--print-out-dir",),
    ("--chunks", "8", "--help"),               # anywhere in argv, as argparse reads it
    ("--print-out-dir", "--out", "elsewhere"),
])
def test_a_question_is_answered_and_nothing_else_runs(tmp_path, args):
    wrapper, calls = _stage_observed(tmp_path)
    r = subprocess.run([BASH, str(wrapper), *args], capture_output=True, text=True,
                       env=_clean_env(), cwd=str(tmp_path), timeout=120)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    assert calls.read_text(encoding="utf-8").splitlines() == ["py " + " ".join(args)], (
        "the .py must answer once, with the caller's argv, and no lock, run or half may start")
    assert ("usage:" in r.stdout) == ("--help" in args or "-h" in args), r.stdout


def test_a_bare_run_reaches_the_lock_and_every_half(tmp_path):
    """The control for the test above: the same stand-ins DO log when a run reaches them."""
    wrapper, calls = _stage_observed(tmp_path)
    r = subprocess.run([BASH, str(wrapper)], capture_output=True, text=True,
                       env=_clean_env(TREE_LOCK_REFRESH_SECONDS="1"), cwd=str(tmp_path),
                       timeout=120)
    seen = calls.read_text(encoding="utf-8").splitlines()
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    for step in ("lock acquire", "py ", "py --print-out-dir", "invisible", "lock release"):
        assert step in seen, (step, seen)


# ------------------------------------------------------- --halves-only () ---
# A REPL-launched full run is capped at 2 h and the chunked framework half alone
# measures ~3.5-4 h, so a capped run records NOTHING for the framework half and
# never reaches the three halves below it. --halves-only is the split: it runs
# the invisible/deferred/domain halves only, skips the chunked half loudly, and
# still records it ran=false. These drive the REAL wrapper through the staged
# stand-ins, so the absence of the framework .py call is a measurement.

def test_halves_only_skips_the_chunked_half_and_still_runs_the_three(tmp_path):
    """--halves-only: the framework .py is NEVER called, the lock and the
    invisible half still run, and the framework half is recorded ran=false."""
    wrapper, calls = _stage_observed(tmp_path)
    r = subprocess.run([BASH, str(wrapper), "--halves-only"], capture_output=True,
                       text=True, env=_clean_env(TREE_LOCK_REFRESH_SECONDS="1"),
                       cwd=str(tmp_path), timeout=120)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    seen = calls.read_text(encoding="utf-8").splitlines()
    # The chunked framework half is the `py ` call that runs run-full-suite.py
    # WITHOUT --print-out-dir and WITHOUT being a record heredoc. In halves-only
    # mode it must be absent. The two legitimate .py calls remain: the
    # --print-out-dir record forward (carries the flag through) and the
    # _record_half heredoc (`python3 - <halves.jsonl> <half> ...`, whose argv[0]
    # is the halves.jsonl path, not a flag).
    def _is_framework_call(line):
        # The chunked framework half is the .py call whose argv[0] is
        # run-full-suite.py. The two legitimate .py calls are distinguishable:
        # the --print-out-dir record forward carries that flag, and _record_half's
        # heredoc (`python3 - <halves.jsonl> ...`) has the halves.jsonl path as
        # argv[0], not the script. Match on run-full-suite.py in argv[0] so the
        # summary text (which mentions --halves-only) cannot confuse the filter.
        if not line.startswith("py "):
            return False
        first_arg = line[len("py "):].split(" ", 1)[0]
        return first_arg.endswith("run-full-suite.py")
    framework_calls = [l for l in seen if _is_framework_call(l)]
    assert framework_calls == [], (
        f"the chunked framework half ran under --halves-only: {framework_calls}. "
        f"calls={seen}")
    # The record forward still happens (with the flag forwarded, so the real .py
    # must accept it -- asserted separately in test_run_full_suite.py).
    assert "py --print-out-dir --halves-only" in seen, seen
    # The lock and the invisible half still run: this mode is a SPLIT of the run,
    # not a refusal of it.
    for step in ("lock acquire", "invisible", "lock release"):
        assert step in seen, (step, seen)
    # The skip is loud, and the framework half is recorded as not run.
    assert "framework half: SKIPPED (--halves-only" in r.stdout, r.stdout
    halves = tmp_path / "out" / "halves.jsonl"
    assert halves.is_file(), "halves.jsonl was not written"
    rows = [json.loads(l) for l in halves.read_text(encoding="utf-8").splitlines() if l.strip()]
    fw = [row for row in rows if row["half"] == "framework"]
    assert fw and fw[0]["ran"] is False, (
        f"framework half not recorded ran=false: {fw}")
    inv = [row for row in rows if row["half"] == "invisible"]
    assert inv and inv[0]["ran"] is True, f"invisible half not recorded as run: {inv}"


def test_halves_only_with_triage_is_refused(tmp_path):
    """--halves-only and --triage contradict: triage reads the chunk logs of a
    half this mode does not run. The runner refuses the combination, rc=3, and
    runs NOTHING (no lock, no half)."""
    wrapper, calls = _stage_observed(tmp_path)
    r = subprocess.run([BASH, str(wrapper), "--halves-only", "--triage"],
                       capture_output=True, text=True, env=_clean_env(),
                       cwd=str(tmp_path), timeout=120)
    assert r.returncode == 3, (r.returncode, r.stdout, r.stderr)
    assert "contradict" in r.stderr, r.stderr
    seen = calls.read_text(encoding="utf-8").splitlines() if calls.is_file() else []
    assert seen == [], f"the refused combination ran something: {seen}"


def test_the_answer_comes_after_paths_and_before_the_lock():
    """STATIC, like the ordering pins above: on Windows python3 resolves only once _paths.sh
    has put .python-shim on PATH, which a Linux box cannot show behaviourally."""
    src = _index_of(lambda l: l.strip().startswith("source ") and "_paths.sh" in l,
                    "the _paths.sh source")
    answer = _index_of(lambda l: "-h|--help|--print-out-dir)" in l, "the question-flag answer")
    lock = _index_of(lambda l: 'tree-lock.sh" acquire' in l, "the working-tree lock acquire")
    assert src < answer < lock, (src + 1, answer + 1, lock + 1)
