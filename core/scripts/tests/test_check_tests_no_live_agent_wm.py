""" outcomes 4+5 — the live-agent-WM guard's scan surface and write vocabulary.

Outcome 4: the guard scans every DECLARED pytest testpath, not just
core/scripts/tests. Before this, 166 of 1,522 test files (11%) — everything
under mind_api/tests and core/tests/gates — were structurally invisible: not
scanned, not parsed, never reportable, while the guard printed PASS.

Outcome 5: the guard recognises the DAEMON HTTP write route (POST /v1/wm/set).
wm-set.sh and wm-append.sh are daemon-only, so that route is how production
writes working memory — and the guard's vocabulary knew only the two wrapper
basenames and the wm.py subprocess shape.

The two compose, which is the point. The files most likely to write WM through
the daemon are exactly the ones under mind_api/tests, so a test binding a live
agent and posting to the daemon was invisible on BOTH axes at once — the
original g-115-4887 incident's shape exactly.

WHY THE SAFE CASES ARE TESTED AS HARD AS THE BAD ONE. This guard's own header
says a check that "fails from the day it lands trains every reader to skim the
section it lives in". Recognising the HTTP route WITHOUT recognising the
isolation mechanisms did exactly that: measured on arrival, it flagged
test_wm_lock_spans_read_write_g115_8667.py and
test_wm_lost_update_no_stall_g115_8536.py, both of which run against a
DaemonFixture over a tmp project root and were correct. A false positive here is
not a lesser bug than a false negative — it is how the guard gets ignored.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CHECK = PROJECT_ROOT / "core" / "scripts" / "check-tests-no-live-agent-wm.py"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# The fixtures below bind "alpha". Inject it as the roster instead of deriving the
# live one: the derivation reads the daemon-backed team-state-read.sh, which a
# deployment's pytest run cannot reach (-a), and a test of the predicate
# should not depend on which agents happen to be live today.
ROSTER_ARGS = ["--roster", "alpha"]


def _run(scan_dir: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CHECK), str(scan_dir), *ROSTER_ARGS],
        capture_output=True, text=True, cwd=str(PROJECT_ROOT),
    )


def _run_argv(*argv: str) -> subprocess.CompletedProcess:
    """Run the check with an ARBITRARY argv, for the shapes _run cannot express."""
    return subprocess.run(
        [sys.executable, str(CHECK), *argv],
        capture_output=True, text=True, cwd=str(PROJECT_ROOT),
    )


# --- the KNOWN-BAD fixture (outcome 5) --------------------------------------
# A live-roster agent bound, a daemon WM write, and NOTHING pointing either
# away from the live agent. This is the shape the guard was blind to.
KNOWN_BAD = '''\
import os, urllib.request
def test_writes_live_agent_wm_over_http():
    env = dict(os.environ)
    env["MIND_AGENT"] = "alpha"
    urllib.request.urlopen("http://127.0.0.1:8899/v1/wm/set?slot=current_goal")
'''

# --- the SAFE caller that redirects (outcome 5's second half) ---------------
SAFE_AGENT_DIR_REDIRECT = '''\
import os, urllib.request
def test_writes_wm_over_http_but_redirected(tmp_path):
    env = dict(os.environ)
    env["MIND_AGENT"] = "alpha"
    env["MIND_AGENT_DIR"] = str(tmp_path)
    urllib.request.urlopen("http://127.0.0.1:8899/v1/wm/set?slot=current_goal")
'''

# --- the SAFE caller that uses the hermetic in-process daemon ---------------
SAFE_DAEMON_FIXTURE = '''\
import os, urllib.request
from _daemon_fixture import DaemonFixture
AGENT = "alpha"
def test_writes_wm_over_http_against_a_throwaway_daemon(tmp_path):
    with DaemonFixture(tmp_path / "world", agent=AGENT) as df:
        urllib.request.urlopen(f"http://127.0.0.1:{df.port}/v1/wm/set?slot=current_goal")
'''

# --- a live agent named, but NO write: must stay clean ----------------------
# The guard's deliberate narrowness — 59 test files bind a real agent name for
# path routing alone, and flagging those would make it red on arrival.
SAFE_NO_WRITE = '''\
import os
def test_binds_a_live_agent_for_path_routing_only():
    env = dict(os.environ)
    env["MIND_AGENT"] = "alpha"
    assert env["MIND_AGENT"] == "alpha"
'''

# --- a live agent named, the writer's NAME only inside an assertion: must stay clean
# A wrapper test that asserts a refusal message NAMES the writer holds the basename as
# a membership operand — a message check, never an invocation ('s
# test_wrapper_designated_minter.py was flagged on arrival though it writes nothing).
SAFE_WRITER_NAME_IN_ASSERTION = '''\
import os
def test_refusal_text_names_the_writer(refusal):
    env = dict(os.environ)
    env["MIND_AGENT"] = "alpha"
    assert "wm-append.sh" in refusal.stderr
'''

# --- the positive control for the fixture above: the SAME name as an argv element ---
KNOWN_BAD_WRITER_ARGV = '''\
import os, subprocess
def test_runs_the_writer_wrapper():
    env = dict(os.environ)
    env["MIND_AGENT"] = "alpha"
    subprocess.run(["bash", "core/scripts/wm-append.sh", "slot", "v"], env=env)
'''


def test_daemon_http_route_is_recognised_as_a_wm_write(tmp_path):
    """The outcome-5 property, against a known-bad fixture."""
    (tmp_path / "test_known_bad.py").write_text(KNOWN_BAD, encoding="utf-8")
    proc = _run(tmp_path)
    assert proc.returncode == 1, (
        "the guard did not flag a test that binds a LIVE agent and writes "
        f"working memory over the daemon HTTP route.\nstdout:\n{proc.stdout}"
    )
    assert "test_known_bad.py" in proc.stdout
    assert "alpha" in proc.stdout


def test_agent_dir_redirect_is_not_flagged(tmp_path):
    """The existing safe caller that redirects MIND_AGENT_DIR must still pass."""
    (tmp_path / "test_safe_redirect.py").write_text(SAFE_AGENT_DIR_REDIRECT, encoding="utf-8")
    proc = _run(tmp_path)
    assert proc.returncode == 0, (
        "the guard flagged a test that redirects MIND_AGENT_DIR to a throwaway "
        f"dir — a false positive is how this guard gets ignored.\nstdout:\n{proc.stdout}"
    )
    assert "MIND_AGENT_DIR=1" in proc.stdout, (
        "the exemption must be REPORTED, not silent — a suppression nobody can "
        f"see cannot be reviewed.\nstdout:\n{proc.stdout}"
    )


def test_hermetic_daemon_fixture_is_not_flagged(tmp_path):
    """A DaemonFixture over a tmp project root cannot reach the live agent."""
    (tmp_path / "test_safe_fixture.py").write_text(SAFE_DAEMON_FIXTURE, encoding="utf-8")
    proc = _run(tmp_path)
    assert proc.returncode == 0, (
        "the guard flagged a test running against a hermetic in-process daemon "
        f"over a tmp world.\nstdout:\n{proc.stdout}"
    )
    assert "DaemonFixture=1" in proc.stdout


def test_live_agent_without_a_write_is_not_flagged(tmp_path):
    """Both halves of the defect are required — the guard's founding narrowness."""
    (tmp_path / "test_safe_no_write.py").write_text(SAFE_NO_WRITE, encoding="utf-8")
    proc = _run(tmp_path)
    assert proc.returncode == 0, (
        f"binding a live agent without writing WM must not flag.\nstdout:\n{proc.stdout}"
    )


def test_writer_name_inside_an_assertion_is_not_a_write(tmp_path):
    """A membership operand names the writer to check a message; it cannot invoke it."""
    (tmp_path / "test_safe_assertion.py").write_text(
        SAFE_WRITER_NAME_IN_ASSERTION, encoding="utf-8")
    proc = _run(tmp_path)
    assert proc.returncode == 0, (
        "the guard flagged a test whose only mention of the writer is an assertion "
        f"operand — a false positive is how this guard gets ignored.\nstdout:\n{proc.stdout}"
    )


def test_writer_name_as_an_argv_element_is_still_a_write(tmp_path):
    """The positive control for the test above: same name, same agent, as an argv element."""
    (tmp_path / "test_known_bad_argv.py").write_text(KNOWN_BAD_WRITER_ARGV, encoding="utf-8")
    proc = _run(tmp_path)
    assert proc.returncode == 1, (
        "the guard did not flag a test that binds a LIVE agent and runs the writer "
        f"wrapper as a subprocess argv element.\nstdout:\n{proc.stdout}"
    )
    assert "test_known_bad_argv.py" in proc.stdout


def test_declared_testpaths_are_all_scanned(tmp_path):
    """Outcome 4: the default scan covers every testpath pytest.ini declares."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("_check_wm_guard", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    declared = mod.declared_testpaths()
    names = {p.relative_to(PROJECT_ROOT).as_posix() for p in declared}
    assert "core/scripts/tests" in names
    assert "mind_api/tests" in names, (
        "mind_api/tests is declared in pytest.ini but not in the guard's scan "
        "surface — the daemon-route writers live there"
    )
    assert "core/tests/gates" in names


def test_default_run_reports_the_newly_scanned_count():
    """The widening must be REPORTED as a number, not asserted (guard-1562)."""
    proc = subprocess.run(
        [sys.executable, str(CHECK), *ROSTER_ARGS],
        capture_output=True, text=True, cwd=str(PROJECT_ROOT),
    )
    assert "declared testpath(s)" in proc.stdout, proc.stdout
    assert "newly-scanned" in proc.stdout, proc.stdout
    assert "isolation-exempted" in proc.stdout, proc.stdout
    # The transitive-writer census is a number too (): counted, never silent.
    assert "transitive-scanned:" in proc.stdout, proc.stdout
    assert "writer script(s) derived at check time" in proc.stdout, proc.stdout


def test_unparseable_testpaths_fail_loud_rather_than_narrowing(tmp_path, monkeypatch):
    """A guard that cannot see its scan surface must not report success.

    Same fail-loud contract the roster and the write vocabulary already carry:
    exit 2, never a PASS over directories nobody opened.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("_check_wm_guard2", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    empty_ini = tmp_path / "pytest.ini"
    empty_ini.write_text("[pytest]\n", encoding="utf-8")
    monkeypatch.setattr(mod, "PYTEST_INI", empty_ini)
    try:
        mod.declared_testpaths()
    except RuntimeError as exc:
        assert "underivable" in str(exc)
    else:
        raise AssertionError(
            "declared_testpaths() returned normally for a pytest.ini with no "
            "testpaths — it must raise so main() can exit 2"
        )


def test_roster_seam_is_explicit_and_the_default_still_fails_closed(tmp_path, monkeypatch, capsys):
    """--roster makes a daemon-free run possible; WITHOUT it a roster that cannot be derived still exits 2.

    The seam exists so the predicate tests above need no daemon (g-374-628-a). It must
    not weaken the contract in the guard's header: a check that cannot see its roster
    has no opinion and must not report success. Pinned in-process against a
    live_roster() that cannot derive, so the test needs no daemon either way.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("_check_wm_guard3", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def _cannot_derive():
        raise RuntimeError("no daemon (simulated)")

    monkeypatch.setattr(mod, "live_roster", _cannot_derive)
    (tmp_path / "test_clean.py").write_text(SAFE_NO_WRITE, encoding="utf-8")

    assert mod.main(["check", str(tmp_path)]) == 2
    assert "could not derive the live roster" in capsys.readouterr().out

    assert mod.main(["check", str(tmp_path), "--roster", "alpha"]) == 0
    assert "INJECTED" in capsys.readouterr().out

    assert mod.main(["check", str(tmp_path), "--roster", ""]) == 2


def test_live_roster_derivation_is_pinned_without_a_daemon(monkeypatch):
    """The layer the --roster seam steps over: live_roster() itself.

    The predicate tests inject their roster, so nothing above exercises how the live
    one is DERIVED -- a seam's placement is a silent scope declaration (guard-1462) and
    the derivation of an injected value is covered by nothing unless it is pinned
    (rb-6003). Pinned here against a faked team-state-read.sh run, so it needs no
    daemon: the agent_status keys are the roster, and every shape that is not a
    non-empty mapping raises, which main() turns into exit 2. The real end-to-end
    derivation is the default (no --roster) run the precheck lane makes every cycle.
    """
    import importlib.util
    import subprocess as sp
    import types

    spec = importlib.util.spec_from_file_location("_check_wm_guard4", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def fake_run(rc, out, err=""):
        return types.SimpleNamespace(
            run=lambda cmd, **kw: sp.CompletedProcess(cmd, rc, out, err))

    monkeypatch.setattr(mod, "subprocess", fake_run(0, '{"alpha": {}, "zeta": {"last_active": "x"}}'))
    assert mod.live_roster() == {"alpha", "zeta"}

    # rc 1 WITH a valid payload: a failed wrapper must not read as a roster.
    for rc, out in ((1, '{"alpha": {}}'), (0, ""), (0, "{}"), (0, "[]"), (0, '"alpha"')):
        monkeypatch.setattr(mod, "subprocess", fake_run(rc, out, "no daemon"))
        try:
            mod.live_roster()
        except RuntimeError:
            continue
        raise AssertionError(f"live_roster() returned normally for rc={rc} stdout={out!r}")


# --- argv and scan-surface refusals (-a fresh-eyes follow-through) ---
# Each shape below used to exit 0 with a PASS, or crash, because the check hand-parses
# argv and trusted whatever population it was handed. A check that cannot see its
# population must not report success (the header's own contract). Each is pinned by
# its SPECIFIC refusal text and not by the rc alone: exit 2 is also what an
# underivable roster returns, so a bare rc would pass for the wrong reason on a box
# with no daemon.

_UNRECOGNISED = ("unrecognised argument", "usage: check-tests-no-live-agent-wm.py")
_VERDICT_PASS = "PASS: no test writes working memory"


def test_unparseable_file_is_scanned_not_a_crash(tmp_path):
    """One file that does not parse must not take the whole check down.

    analyze() returned a bare `[]` on SyntaxError where main() unpacks a pair, so a
    single unparseable file anywhere in the scan raised ValueError: rc 1 with an empty
    stdout, which the precheck lane's battery table (rcs=(1,)) reads as an OFFENDER.
    The clean sibling proves the scan went on past it.
    """
    (tmp_path / "test_broken.py").write_text("def (:\n", encoding="utf-8")
    (tmp_path / "test_clean.py").write_text(SAFE_NO_WRITE, encoding="utf-8")
    proc = _run(tmp_path)
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "scanned: 2 python file(s)" in proc.stdout, proc.stdout
    assert "Traceback" not in proc.stderr, proc.stderr


@pytest.mark.parametrize("make_argv, expected", [
    pytest.param(lambda d: [str(d / "nope"), *ROSTER_ARGS],
                 ("is not a directory",), id="missing-directory"),
    pytest.param(lambda d: ["--rostr", "alpha", *ROSTER_ARGS],
                 _UNRECOGNISED, id="mistyped-flag"),
    pytest.param(lambda d: [str(d), *ROSTER_ARGS, "--roster=alpha"],
                 _UNRECOGNISED, id="equals-form-beside-the-real-flag"),
    pytest.param(lambda d: [str(d), str(d), *ROSTER_ARGS],
                 _UNRECOGNISED, id="second-directory"),
    pytest.param(lambda d: ["--roster", str(d)],
                 ("do not look like agent names",), id="roster-took-the-directory"),
])
def test_bad_argv_is_refused_rather_than_scanned_as_nothing(tmp_path, make_argv, expected):
    """A mistyped flag, the `=` form, a missing or doubled directory, or a roster
    that swallowed the directory must exit 2 with a FAIL, never `scanned: 0` + PASS.

    The old hand-parse took args[0] as the directory and dropped the rest, so the
    mistyped flag BECAME the scan directory (a glob over nothing), and `--roster <dir>`
    made the directory the roster and ran the full default scan against nobody.
    """
    (tmp_path / "test_clean.py").write_text(SAFE_NO_WRITE, encoding="utf-8")
    proc = _run_argv(*make_argv(tmp_path))
    assert proc.returncode == 2, f"rc={proc.returncode}\nstdout:\n{proc.stdout}"
    for text in expected:
        assert text in proc.stdout, f"{text!r} missing from:\n{proc.stdout}"
    assert _VERDICT_PASS not in proc.stdout, proc.stdout


def test_empty_scan_surface_is_refused_not_passed(tmp_path):
    """A directory with no test file is an empty population, not a clean one."""
    proc = _run(tmp_path)
    assert proc.returncode == 2, f"rc={proc.returncode}\nstdout:\n{proc.stdout}"
    assert "the scan opened no file" in proc.stdout, proc.stdout
    assert _VERDICT_PASS not in proc.stdout, proc.stdout


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_still_works_beside_the_refusal(flag):
    """guard-2680: the arm that now refuses every unknown flag must not catch --help.

    It prints the accepted arguments and exits 0 without scanning anything.
    """
    proc = _run_argv(flag)
    assert proc.returncode == 0, f"rc={proc.returncode}\nstdout:\n{proc.stdout}"
    assert proc.stdout.startswith("usage: check-tests-no-live-agent-wm.py"), proc.stdout
    assert "scanned:" not in proc.stdout, proc.stdout


def test_agent_shaped_roster_names_are_still_accepted(tmp_path):
    """The accepting side of the name check: real agent names, several at once."""
    (tmp_path / "test_clean.py").write_text(SAFE_NO_WRITE, encoding="utf-8")
    proc = _run_argv(str(tmp_path), "--roster", "alpha,test-agent_2")
    assert proc.returncode == 0, f"rc={proc.returncode}\nstdout:\n{proc.stdout}"
    assert "['alpha', 'test-agent_2']" in proc.stdout, proc.stdout
    assert "INJECTED" in proc.stdout, proc.stdout


# --- : the TRANSITIVE writer (guard-6431) --------------------------
# The shape this check reported PASS over: a test that names no writer and no agent, launches a
# script whose own code pipes to wm-set.sh, inherits its agent through dict(os.environ), and
# "isolates" with BODY_WM_PATH, which the daemon behind the hop never reads. The reduction below
# is of test_fresh_eyes_record_tick_unknown_flag.py as it stood at 3789366f6a, a file observed
# to advance the live cadence slots on every run (a canary seeded, one file run, the canary gone;
# two boxes). It is a REDUCTION held as text, never a collectable test file: a copy would be the
# polluter, and every suite would run it.
SPECIMEN = '''\
import os, subprocess, sys
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = PROJECT_ROOT / "core" / "scripts" / "fresh-eyes-record-tick.sh"
def _run(args, wm_path):
    env = dict(os.environ)
    env["BODY_WM_PATH"] = str(wm_path)
    env["STORAGE_BACKEND"] = "local"
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env)
def test_real_call_shape(tmp_path):
    assert "unknown arg" not in _run([], tmp_path / "wm.yaml").stderr
'''

# The same file once the daemon hop is redirected to a tmp dir (what the fix did).
SPECIMEN_REDIRECTED = SPECIMEN.replace(
    '    env["STORAGE_BACKEND"] = "local"\n',
    '    env["STORAGE_BACKEND"] = "local"\n    env["RT_DIR"] = str(wm_path.parent)\n',
)

SPECIMEN_DAEMON_FIXTURE = '''\
import os, subprocess
from _daemon_fixture import DaemonFixture
def test_runs_against_a_throwaway_daemon(tmp_path):
    with DaemonFixture(tmp_path / "world", agent="probe-agent") as df:
        env = dict(os.environ, BODY_WM_PATH=str(tmp_path / "wm.yaml"))
        subprocess.run(["bash", "core/scripts/fresh-eyes-record-tick.sh"], env=env)
'''


def _fixture(env_setup: str, launch: str, header: str = "") -> str:
    """A test file that builds an environment, then launches a script with it."""
    return (
        "import os, subprocess\n"
        f"{header}"
        "def test_runs_the_script(tmp_path, monkeypatch):\n"
        f"{env_setup}"
        f"    {launch}\n"
    )


DECOY_SUBSCRIPT = '    env = dict(os.environ)\n    env["BODY_WM_PATH"] = str(tmp_path)\n'
DECOY_DICT = '    env = {**os.environ, "BODY_WM_PATH": str(tmp_path)}\n'
DECOY_SETENV = '    monkeypatch.setenv("BODY_WM_PATH", str(tmp_path))\n    env = dict(os.environ)\n'
DECOY_KEYWORD = '    env = dict(os.environ, BODY_WM_PATH=str(tmp_path))\n'
DECOY_UPDATE_KEYWORD = '    env = dict(os.environ)\n    env.update(BODY_WM_PATH=str(tmp_path))\n'
NO_CLAIM = '    env = dict(os.environ)\n'

WRITER = "core/scripts/fresh-eyes-record-tick.sh"
LAUNCH_ARGV = f'subprocess.run(["bash", "{WRITER}"], env=env)'


_FAST = {}


def _fast_check():
    """The detector loaded ONCE, with its writer derivation memoised: the REAL derivation runs once.

    Every scan below needs the derived writer set, and deriving it reads every script under
    core/scripts (about two seconds); a subprocess per case would pay that thirty-odd times. The
    derivation itself is pinned by test_the_writer_set_is_derived_directly_and_through_callers
    and test_the_real_polluter_script_is_a_derived_writer, and the CLI end to end by the two
    e2e cases (test_the_specimen_is_hit, test_the_unfixed_specimen_blob_is_hit).
    """
    if "mod" not in _FAST:
        mod = _load_check("_check_wm_guard_fast")
        real, memo = mod.transitive_wm_writers, {}

        def memoised(scripts_dir, subcommands):
            key = (str(scripts_dir), frozenset(subcommands))
            if key not in memo:
                memo[key] = real(scripts_dir, subcommands)
            return memo[key]

        mod.transitive_wm_writers = memoised
        _FAST["mod"] = mod
    return _FAST["mod"]


def _scan(tmp_path, source: str, name: str = "test_probe.py", e2e: bool = False):
    """Scan one fixture file; returns an object with .returncode and .stdout.

    In-process by default; e2e=True runs the real CLI as a subprocess, the call shape the
    precheck lane makes.
    """
    import contextlib
    import io
    import types

    (tmp_path / name).write_text(source, encoding="utf-8")
    if e2e:
        return _run(tmp_path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = _fast_check().main(["check", str(tmp_path), *ROSTER_ARGS])
    return types.SimpleNamespace(returncode=rc, stdout=buf.getvalue())


def _census(stdout: str) -> tuple[int, int, int, int]:
    """(launching, hop-isolated, claimed, unverified) from the transitive-scanned line."""
    import re

    m = re.search(
        r"(\d+) file\(s\) launch one: (\d+) hop-isolated, (\d+) claim isolation they lack, "
        r"(\d+) unverified", stdout)
    assert m, f"no transitive-scanned census in:\n{stdout}"
    return tuple(int(g) for g in m.groups())


def _load_check(name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_specimen_is_hit(tmp_path):
    """guard-6431's cheap test: a measured-positive specimen must produce a hit.

    The check printed PASS over this shape for months. Asserted on the exit code, the file
    named, the script it launches and the census, so a regression shows which half moved.
    """
    proc = _scan(tmp_path, SPECIMEN, "test_specimen.py", e2e=True)
    assert proc.returncode == 1, (
        "the guard passed the shape it exists to catch: a test that launches a script "
        f"writing WM through the daemon and isolates with BODY_WM_PATH.\nstdout:\n{proc.stdout}"
    )
    assert "test_specimen.py -> launches fresh-eyes-record-tick.sh" in proc.stdout, proc.stdout
    assert "BODY_WM_PATH" in proc.stdout and "RT_DIR" in proc.stdout, proc.stdout
    assert _census(proc.stdout) == (1, 0, 1, 0), proc.stdout


def test_the_unfixed_specimen_blob_is_hit(tmp_path):
    """The same cheap test on the REAL file, not only its reduction.

    Skipped, loudly, when the object is not in this checkout (a shallow clone): the reduction
    above is what always runs.
    """
    blob = "3789366f6a"
    shown = subprocess.run(
        ["git", "show", f"{blob}:core/scripts/tests/test_fresh_eyes_record_tick_unknown_flag.py"],
        capture_output=True, text=True, cwd=str(PROJECT_ROOT),
    )
    if shown.returncode != 0 or not shown.stdout.strip():
        pytest.skip(f"git object {blob} is not in this checkout: {shown.stderr.strip()[:120]}")
    proc = _scan(tmp_path, shown.stdout, "test_specimen_blob.py", e2e=True)
    assert proc.returncode == 1, proc.stdout
    assert "launches fresh-eyes-record-tick.sh" in proc.stdout, proc.stdout


@pytest.mark.parametrize("env_setup", [
    pytest.param(DECOY_SUBSCRIPT, id="subscript"),
    pytest.param(DECOY_DICT, id="dict-literal"),
    pytest.param(DECOY_SETENV, id="monkeypatch-setenv"),
    pytest.param(DECOY_KEYWORD, id="dict-keyword"),
    pytest.param(DECOY_UPDATE_KEYWORD, id="update-keyword"),
])
def test_every_spelling_of_the_decoy_claim_is_seen(tmp_path, env_setup):
    proc = _scan(tmp_path, _fixture(env_setup, LAUNCH_ARGV))
    assert proc.returncode == 1, f"a spelling of the BODY_WM_PATH claim was missed:\n{proc.stdout}"
    assert _census(proc.stdout) == (1, 0, 1, 0), proc.stdout


@pytest.mark.parametrize("launch, header", [
    pytest.param(f'subprocess.run(["bash", "/repo/{WRITER}", "--claim"], env=env)', "",
                 id="argv-path-qualified"),
    pytest.param(f'subprocess.run("bash {WRITER} --claim", shell=True, env=env)', "",
                 id="shell-string"),
    pytest.param('subprocess.run("echo v | bash core/scripts/wm-set.sh slot", shell=True, env=env)',
                 "", id="pipeline-into-the-wrapper"),
    pytest.param(f'subprocess.run("MIND_AGENT=x bash {WRITER}", shell=True, env=env)', "",
                 id="env-prefix"),
    pytest.param('subprocess.run(["bash", SCRIPT], env=env)', f'SCRIPT = "{WRITER}"\n',
                 id="through-a-variable"),
    pytest.param('subprocess.run(["bash", str(SCRIPT_DIR / "fresh-eyes-record-tick.sh")], env=env)',
                 'from pathlib import Path\nSCRIPT_DIR = Path("core/scripts")\n', id="path-join"),
    pytest.param("for s in ('fresh-eyes-record-tick.sh',):\n        subprocess.run(['bash', s], env=env)",
                 "", id="for-loop"),
    pytest.param(f'subprocess.Popen(["bash", "{WRITER}"], env=env)', "", id="popen"),
    pytest.param(f'subprocess.check_output(["bash", "{WRITER}"], env=env)', "", id="check-output"),
    pytest.param(f'subprocess.check_call(["bash", "{WRITER}"], env=env)', "", id="check-call"),
    pytest.param(f'subprocess.call(["bash", "{WRITER}"], env=env)', "", id="call"),
    pytest.param(f'subprocess.run(args=["bash", "{WRITER}"], env=env)', "", id="args-keyword"),
])
def test_every_way_of_launching_a_writer_script_is_seen(tmp_path, launch, header):
    proc = _scan(tmp_path, _fixture(DECOY_SUBSCRIPT, launch, header))
    assert proc.returncode == 1, f"a launch shape was missed:\n{proc.stdout}"
    assert _census(proc.stdout)[2] == 1, proc.stdout


def test_a_parametrized_script_name_is_a_launch(tmp_path):
    source = (
        "import os, subprocess\nimport pytest\n"
        '@pytest.mark.parametrize("script", ["fresh-eyes-record-tick.sh"])\n'
        "def test_runs(script, tmp_path):\n"
        "    env = dict(os.environ, BODY_WM_PATH=str(tmp_path))\n"
        '    subprocess.run(["bash", script], env=env)\n'
    )
    proc = _scan(tmp_path, source)
    assert proc.returncode == 1, proc.stdout
    assert _census(proc.stdout)[2] == 1, proc.stdout


@pytest.mark.parametrize("source", [
    pytest.param(SPECIMEN_REDIRECTED, id="rt-dir"),
    pytest.param(SPECIMEN_DAEMON_FIXTURE, id="daemon-fixture"),
])
def test_a_redirected_daemon_hop_is_not_flagged(tmp_path, source):
    """The shape the fix took: RT_DIR at a tmp dir (or an in-process daemon) is the lever."""
    proc = _scan(tmp_path, source)
    assert proc.returncode == 0, (
        f"the guard flagged a launch whose daemon hop is redirected.\nstdout:\n{proc.stdout}")
    assert _census(proc.stdout) == (1, 1, 0, 0), proc.stdout


def test_agent_dir_alone_does_not_redirect_the_daemon_hop(tmp_path):
    """MIND_AGENT_DIR and BODY_WM_PATH are read by the client; the daemon is handed neither.

    The existing exemption counts MIND_AGENT_DIR for the live-agent conjunction, and that is
    left as it was. For a daemon-routed writer it isolates nothing (rb-1928), so it must not
    count as redirecting the hop.
    """
    env_setup = DECOY_SUBSCRIPT + '    env["MIND_AGENT_DIR"] = str(tmp_path)\n'
    proc = _scan(tmp_path, _fixture(env_setup, LAUNCH_ARGV))
    assert proc.returncode == 1, proc.stdout
    assert _census(proc.stdout) == (1, 0, 1, 0), proc.stdout


@pytest.mark.parametrize("source", [
    pytest.param(
        "import os, subprocess\nfrom pathlib import Path\n"
        'SCRIPT = Path("core/scripts") / "fresh-eyes-record-tick.sh"\n'
        "def test_runs_text_taken_from_the_script(tmp_path):\n"
        '    env = dict(os.environ, BODY_WM_PATH=str(tmp_path))\n'
        '    body = SCRIPT.read_text()\n'
        '    subprocess.run(["bash", "-c", body], env=env)\n',
        id="reads-the-source"),
    pytest.param(_fixture(DECOY_SUBSCRIPT, f'subprocess.run(["bash", "-n", "{WRITER}"], env=env)'),
                 id="bash-n-list"),
    pytest.param(_fixture(DECOY_SUBSCRIPT, f'subprocess.run("bash -n {WRITER}", shell=True, env=env)'),
                 id="bash-n-string"),
    pytest.param(
        "import os, subprocess\n"
        "def test_runs_a_stand_in(tmp_path):\n"
        '    stand_in = tmp_path / "fresh-eyes-record-tick.sh"\n'
        '    stand_in.write_text("exit 0\\n")\n'
        '    env = dict(os.environ, BODY_WM_PATH=str(tmp_path))\n'
        '    subprocess.run(["bash", str(stand_in)], env=env)\n',
        id="installs-a-stand-in"),
    pytest.param(
        "import os, subprocess\n"
        "def test_feeds_command_text_to_a_hook(tmp_path):\n"
        '    env = dict(os.environ, BODY_WM_PATH=str(tmp_path))\n'
        f'    payload = "bash {WRITER}"\n'
        '    subprocess.run(["python3", "hook.py"], input=payload, env=env)\n',
        id="command-text-on-stdin"),
    pytest.param(_fixture(DECOY_SUBSCRIPT, 'subprocess.run(["echo", "see fresh-eyes-record-tick.sh for details"], env=env)'),
                 id="prose-mention"),
    pytest.param(
        "import os, subprocess\n"
        "def test_asserts_a_message(tmp_path):\n"
        '    env = dict(os.environ, BODY_WM_PATH=str(tmp_path))\n'
        '    r = subprocess.run(["git", "status"], env=env, capture_output=True, text=True)\n'
        '    assert "fresh-eyes-record-tick.sh" in r.stderr\n',
        id="assertion-operand"),
])
def test_naming_a_writer_script_without_launching_it_is_not_flagged(tmp_path, source):
    """The measured sources of false launches: reading a script, parsing it, installing a
    stand-in for it, handing its command text to a hook, and prose or assertions that name it."""
    proc = _scan(tmp_path, source)
    assert proc.returncode == 0, (
        f"the guard flagged a file that only names a writer script.\nstdout:\n{proc.stdout}")
    assert _census(proc.stdout) == (0, 0, 0, 0), proc.stdout


def test_a_launch_that_claims_nothing_is_counted_not_gated(tmp_path):
    """The unmeasured population: counted so it is visible, never a FAIL (red on arrival)."""
    proc = _scan(tmp_path, _fixture(NO_CLAIM, LAUNCH_ARGV))
    assert proc.returncode == 0, proc.stdout
    assert _census(proc.stdout) == (1, 0, 0, 1), proc.stdout


def test_the_decoy_named_only_in_an_assertion_is_not_a_claim(tmp_path):
    source = (
        "import os, subprocess\n"
        "def test_runs(tmp_path):\n"
        '    rec = {"command": "x"}\n'
        '    assert "BODY_WM_PATH" not in rec["command"]\n'
        f'    subprocess.run(["bash", "{WRITER}"], env=dict(os.environ))\n'
    )
    proc = _scan(tmp_path, source)
    assert proc.returncode == 0, proc.stdout
    assert _census(proc.stdout) == (1, 0, 0, 1), proc.stdout


# --- the writer set: derived, direct and transitive ----------------------------
def test_the_writer_set_is_derived_directly_and_through_callers(tmp_path):
    mod = _load_check("_check_wm_guard_writers")
    (tmp_path / "direct-by-name.sh").write_text('echo v | bash "$SCRIPT_DIR/wm-set.sh" slot\n')
    (tmp_path / "direct-by-route.sh").write_text("rt_call POST /v1/wm/append --body-string x\n")
    (tmp_path / "direct-by-wm-py.sh").write_text("python wm.py set slot\n")
    (tmp_path / "one-hop.sh").write_text('bash "$SCRIPT_DIR/direct-by-name.sh"\n')
    (tmp_path / "two-hops.sh").write_text("bash one-hop.sh\n")
    (tmp_path / "comment-only.sh").write_text("# calls wm-set.sh later\necho hi\n")
    (tmp_path / "read-route.sh").write_text("rt_call GET /v1/wm/ages\n")
    (tmp_path / "lookalike.sh").write_text("bash my-wm-set.sh\n")
    (tmp_path / "lookalike-callee.sh").write_text("bash my-direct-by-name.sh\n")
    (tmp_path / "unrelated.sh").write_text("echo nothing\n")
    writers = mod.transitive_wm_writers(tmp_path, {"set", "append"})
    assert set(writers) == {"direct-by-name.sh", "direct-by-route.sh", "direct-by-wm-py.sh",
                            "one-hop.sh", "two-hops.sh"}, sorted(writers)
    assert writers["two-hops.sh"] == "calls one-hop.sh", writers


def test_a_script_named_only_in_printed_help_is_not_a_caller(tmp_path):
    """: one usage line that named a script made its host a writer, and so every script
    that names the host after it. A heredoc that a bare cat prints is text. A piped one runs, and
    an unquoted one still runs its command substitutions, so both keep counting."""
    mod = _load_check("_check_wm_guard_help_text")
    (tmp_path / "wm-set.sh").write_text("rt_call POST /v1/wm/set\n")
    (tmp_path / "help-quoted.sh").write_text(
        "usage() {\n  cat <<'EOF'\n  run by wm-set.sh at every close\nEOF\n}\n")
    (tmp_path / "help-stderr.sh").write_text("cat >&2 <<USAGE\n  see wm-set.sh\nUSAGE\n")
    (tmp_path / "help-tabbed.sh").write_text("\tcat <<-END\n\tsee wm-set.sh\n\tEND\n")
    (tmp_path / "piped.sh").write_text("cat <<EOF | bash\nbash wm-set.sh slot\nEOF\n")
    (tmp_path / "substituted.sh").write_text("cat <<EOF\n$(bash wm-set.sh slot)\nEOF\n")
    (tmp_path / "after-help.sh").write_text("cat <<'EOF'\n  help\nEOF\nbash wm-set.sh slot\n")
    (tmp_path / "unterminated.sh").write_text("cat <<'EOF'\nbash wm-set.sh slot\n")
    writers = mod.transitive_wm_writers(tmp_path, {"set"})
    assert set(writers) == {"wm-set.sh", "piped.sh", "substituted.sh", "after-help.sh",
                            "unterminated.sh"}, sorted(writers)


def test_a_writer_set_that_cannot_be_derived_raises(tmp_path):
    mod = _load_check("_check_wm_guard_writers_empty")
    (tmp_path / "unrelated.sh").write_text("echo nothing\n")
    with pytest.raises(RuntimeError, match="underivable"):
        mod.transitive_wm_writers(tmp_path, {"set"})


def test_main_exits_2_when_the_writer_set_cannot_be_derived(tmp_path, monkeypatch, capsys):
    """Fail LOUD, like the roster and the wm.py vocabulary: no opinion is not a PASS."""
    mod = _load_check("_check_wm_guard_writers_main")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    monkeypatch.setattr(mod, "SCRIPTS_DIR", scripts)
    scan = tmp_path / "tests"
    scan.mkdir()
    (scan / "test_clean.py").write_text(SAFE_NO_WRITE, encoding="utf-8")
    assert mod.main(["check", str(scan), "--roster", "alpha"]) == 2
    out = capsys.readouterr().out
    assert "could not derive the transitive WM writers" in out, out
    assert _VERDICT_PASS not in out, out


def test_the_real_polluter_script_is_a_derived_writer():
    """Pins the real chain the specimen exercises: fresh-eyes-record-tick.sh -> wm-set.sh.

    If that script stops reaching a writer this fails and says so, instead of the specimen
    tests quietly changing meaning.
    """
    mod = _load_check("_check_wm_guard_real_writers")
    writers = mod.transitive_wm_writers(mod.SCRIPTS_DIR, mod.wm_write_subcommands())
    assert "fresh-eyes-record-tick.sh" in writers, sorted(writers)
    assert "wm-set.sh" in writers, sorted(writers)


# --- the text decides which files are parsed ----------------------------------
# The check was cut off at its lane's time limit because it parsed and walked every test
# file. It now parses only files whose text can hold a finding. These cases pin that the
# choice loses no finding, one per route, and that it is really made.

BIND = 'AGENT = "alpha"\n'


@pytest.mark.parametrize("source", [
    BIND + 'cmd = [WM_SET_SH, "slot"]\n',
    BIND + 'cmd = [WM_APPEND_SH, "slot"]\n',
    BIND + 'cmd = ["bash", "core/scripts/wm-set.sh"]\n',
    BIND + 'cmd = ["python3", "core/scripts/wm.py", "set", "slot"]\n',
    BIND + 'WM = ROOT / "wm.py"\ncmd = [PY, str(WM), "set", "slot"]\n',
    BIND + 'url = "http://127.0.0.1/v1/wm/set"\n',
    BIND + 'cmd = ["bash", "core/scripts/wm-" "set.sh"]\n',
    BIND + "cmd = ['bash', ('core/scripts/wm-'  # split\n    r\"append.sh\")]\n",
    BIND + 'cmd = ["bash", "core/scripts/wm-\\\nset.sh"]\n',
    'env = {"MIND_AG" "ENT": "alpha"}\ncmd = ["bash", "wm-set.sh"]\n',
], ids=["name-set", "name-append", "wrapper", "wm-py", "wm-py-variable", "http",
        "split-literal", "split-over-lines", "continued-literal", "split-key"])
def test_a_direct_writer_is_found_whatever_way_it_is_spelled(tmp_path, source):
    r = _scan(tmp_path, source)
    assert r.returncode == 1, r.stdout
    assert "test_probe.py -> ['alpha']" in r.stdout


def test_only_a_file_that_can_be_reported_is_parsed(tmp_path, monkeypatch):
    """Parsing every file is what cost the check its verdict; the count still covers them all."""
    (tmp_path / "test_plain.py").write_text("def test_x():\n    assert 1\n", encoding="utf-8")
    (tmp_path / "test_agent_only.py").write_text(BIND, encoding="utf-8")
    (tmp_path / "test_spawn_only.py").write_text("import subprocess\n", encoding="utf-8")
    mod = _fast_check()
    parsed = []
    real = mod._docstring_nodes
    monkeypatch.setattr(mod, "_docstring_nodes", lambda tree: parsed.append(1) or real(tree))
    r = _scan(tmp_path, BIND + 'cmd = ["bash", "wm-set.sh"]\n')
    assert r.returncode == 1, r.stdout
    assert "scanned: 4 python file(s)" in r.stdout
    assert len(parsed) == 1
