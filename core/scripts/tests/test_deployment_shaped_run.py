"""deployment-shaped-run.py: the reshape, the failure classifier and the seeded control ().

The control is two-sided on purpose. The probe tests must be GREEN in a dev-like tree and
RED, each for its own reason, in a reshaped one: a probe that is red everywhere proves
nothing, and one that is green in the shape means the harness is blind to that factor.
"""
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deployment-shaped-run.py"
_spec = importlib.util.spec_from_file_location("deployment_shaped_run", SCRIPT)
dsr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dsr)

DEV_AGENT, DEV_GOAL = "alpha", "g-115-1"

HAVE_PSUTIL = importlib.util.find_spec("psutil") is not None
needs_psutil = pytest.mark.skipif(not HAVE_PSUTIL, reason="stop_daemons identifies a daemon through psutil")
psutil = dsr.psutil  # the harness's own import, held here clear of any monkeypatching of dsr

SLEEP = "import time; time.sleep(60)"
SLEEPER = [sys.executable, "-c", SLEEP]
# Whatever follows -c's code is only argv to the stand-in, and "-m mind_api.src" in argv is all the harness reads.
DAEMON_LIKE = [sys.executable, "-c", SLEEP, "-m", "mind_api.src"]
# A process tree: depth 2 is the launcher, 1 the daemon it starts, 0 the daemon's own child. Each logs its pid,
# and a parent polls its child so that a stopped child is reaped rather than left a zombie.
TREE = "\n".join([
    "import os, subprocess, sys, time",
    "depth, log = int(sys.argv[1]), sys.argv[2]",
    "f = open(log, 'a'); f.write(str(os.getpid()) + chr(10)); f.close()",
    "mark = ['-m', 'mind_api.src'] if depth > 1 else []",
    "kid = subprocess.Popen([sys.executable, __file__, str(depth - 1), log] + mark) if depth else None",
    "end = time.time() + 60",
    "while time.time() < end:",
    "    kid and kid.poll()",
    "    time.sleep(0.1)",
])


def _spawn(argv, rt=None, cwd=None):
    """Start a stand-in. It carries RUNTIME_DIR only when rt names it, never the pytest run's own."""
    env = {k: v for k, v in os.environ.items() if k != "RUNTIME_DIR"}
    if rt is not None:
        env["RUNTIME_DIR"] = str(rt)
    proc = subprocess.Popen(argv, env=env, cwd=cwd)
    # Popen returns before the child has exec'd, and until then its cmdline and environ are the parent's: under load a
    # find_daemons that ran in that window named one stand-in of two.
    # A bound, not an assert: a platform whose process table spells the argv differently only loses this wait.
    deadline = time.time() + 5
    while proc.poll() is None and _cmdline(proc.pid)[1:] != [str(a) for a in argv[1:]] and time.time() < deadline:
        time.sleep(0.02)
    return proc


def _cmdline(pid):
    try:
        return psutil.Process(pid).cmdline()
    except psutil.Error:
        return []


def _alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _wait_for(ready, timeout=20):
    deadline = time.time() + timeout
    while not ready():
        assert time.time() < deadline, "timed out waiting for the stand-in processes"
        time.sleep(0.05)


def _reap(*procs):
    for p in procs:
        p.kill()
        p.wait()


def _dev_tree(root):
    """A linked-worktree look-alike that holds every dev-origin fact the probes assert on."""
    root.mkdir(parents=True)
    (root / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    (root / "agents" / DEV_AGENT).mkdir(parents=True)
    (root / ".gitignore").write_text(
        "a\ncore/scripts/.platform-memo.sh\n# Same memo as core/scripts/.platform-memo.sh, but it can\n"
        "/.platform-memo.sh\n# Same remedy as /.platform-memo.sh above.\nb\n", encoding="utf-8")
    (root / "core" / "scripts" / "tests").mkdir(parents=True)
    world, meta = root / "devworld", root / "devmeta"
    world.mkdir()
    meta.mkdir()
    (world / "aspirations.jsonl").write_text('{"id": "%s"}\n' % DEV_GOAL, encoding="utf-8")
    strategy = meta / "goal-selection-strategy.yaml"
    strategy.write_text("weights:\n  per_goal_saturation: 0.8\n  other: 1\n", encoding="utf-8")
    (root / "agents" / DEV_AGENT / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (world, meta), encoding="utf-8")
    return strategy


def _probe_verdicts(tree):
    probe = tree / dsr.PROBE_REL
    probe.write_text(dsr.probe_source(DEV_AGENT, DEV_GOAL), encoding="utf-8")
    xml = tree / "probe.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--no-header", "-q",
                    "--junitxml=%s" % xml, dsr.PROBE_REL], cwd=tree, capture_output=True, text=True)
    return dsr.summarize(xml)["probes"]


def test_reshape_applies_every_factor(tmp_path):
    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    assert dsr.reshape(wt, tmp_path / "skel", strategy) == list(dsr.FACTORS)
    assert not (wt / "agents" / DEV_AGENT).exists()
    conf = (wt / "agents" / dsr.HUSK / "local-paths.conf").read_text(encoding="utf-8")
    # as_posix: the product writes forward slashes on purpose (a backslash path is mangled when bash sources it).
    assert (tmp_path / "skel" / "world").as_posix() in conf and (tmp_path / "skel" / "meta").as_posix() in conf
    ignore = (wt / ".gitignore").read_text(encoding="utf-8")
    assert not any(dsr.is_memo_ignore(ln) for ln in ignore.splitlines())
    assert "# Same remedy as /.platform-memo.sh above." in ignore and "a\n" in ignore and "b\n" in ignore
    compat = tmp_path / "skel" / "world" / "config" / "compatibility.yaml"
    assert compat.read_text(encoding="utf-8") == "self_role: downstream\n"
    meta = (tmp_path / "skel" / "meta" / "goal-selection-strategy.yaml").read_text(encoding="utf-8")
    assert "per_goal_saturation" not in meta and "other: 1" in meta


def test_reshape_leaves_the_husk_with_the_temp_dirs_init_agent_creates(tmp_path):
    """: the L1 cruft check refuses a write that creates a NEW top-level entry under the
    agent dir, so a husk without temp/ reads every temp-writing test red in the shape."""
    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    dsr.reshape(wt, tmp_path / "skel", strategy)
    husk = wt / "agents" / dsr.HUSK
    assert (husk / "temp").is_dir() and (husk / "temp" / "drained").is_dir()
    assert (husk / "temp" / ".gitkeep").is_file() and (husk / "temp" / "drained" / ".gitkeep").is_file()


def test_husk_dirs_cover_every_dir_init_agent_creates_under_temp():
    """The shape cannot drift from init-agent.sh: every temp/ dir its mkdir block makes is in HUSK_DIRS."""
    init = (Path(__file__).resolve().parents[1] / "init-agent.sh").read_text(encoding="utf-8")
    made = set(re.findall(r'^\s*"\$AGENT/(temp[^"]*)"', init, flags=re.M))
    assert made, "init-agent.sh no longer lists a $AGENT/temp dir: the probe is broken"
    assert made <= set(dsr.HUSK_DIRS), (made, dsr.HUSK_DIRS)


def test_husk_conf_paths_are_forward_slash_so_bash_sourcing_keeps_them(tmp_path):
    """ (second defect): str(Path) on Windows writes C:\\a\\b, which bash strips to C:ab."""
    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    skel = tmp_path / "skel"
    dsr.reshape(wt, skel, strategy)
    conf = (wt / "agents" / dsr.HUSK / "local-paths.conf").read_text(encoding="utf-8")
    assert "\\" not in conf
    assert "WORLD_PATH=%s\n" % (skel / "world").as_posix() in conf


def test_reshape_refuses_a_main_checkout(tmp_path):
    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    (wt / ".git").unlink()
    (wt / ".git").mkdir()
    with pytest.raises(SystemExit):
        dsr.reshape(wt, tmp_path / "skel", strategy)
    assert (wt / "agents" / DEV_AGENT).is_dir()


@pytest.mark.skipif(os.name != "nt", reason="MAX_PATH is a Windows limit")
def test_reshape_removes_an_agent_file_past_max_path(tmp_path):
    """Tracked agent files run to 223 characters, so a worktree under the session-scratch --out
    holds agent paths past 260 (MAX_PATH). Measured 2026-11-10 (desktop-host, LongPathsEnabled 0):
    a plain-rooted rmtree of such a dir fails with WinError 3 and the reshape never finishes."""
    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    deep = wt / "agents" / "foxtrot" / "experience"
    xp = "\\\\?\\" + str(deep)
    os.makedirs(xp)
    name = "x" * (270 - len(str(deep))) + ".md"
    Path(xp, name).write_text("hi", encoding="utf-8")
    if (deep / name).exists():
        pytest.skip("long paths are enabled on this box, so the plain path is not past the limit")
    try:
        dsr.reshape(wt, tmp_path / "skel", strategy)
        assert sorted(p.name for p in (wt / "agents").iterdir()) == [dsr.HUSK]
    finally:
        shutil.rmtree("\\\\?\\" + str(wt / "agents"), ignore_errors=True)


def test_summarize_classifies_failures_and_reads_probe_verdicts(tmp_path):
    probe = "core.scripts.tests." + dsr.PROBE_NAME
    xml = tmp_path / "r.xml"
    xml.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="core.scripts.tests.test_promote" name="t1">'
        '<failure message="assert 1 == 0">promote: working tree is dirty</failure></testcase>'
        '<testcase classname="core.scripts.tests.test_promote" name="t2"/>'
        '<testcase classname="core.scripts.tests.test_promote" name="t4"><skipped message="why"/></testcase>'
        '<testcase classname="core.scripts.tests.test_notify_dispatch.TestX" name="t3">'
        '<failure message="WARN agents/alpha/local-paths.conf"/></testcase>'
        '<testcase classname="%(p)s" name="test_probe_agents"><failure message="PROBE-FACTOR:agents"/></testcase>'
        '<testcase classname="%(p)s" name="test_probe_gitignore"/>'
        '<testcase classname="%(p)s" name="test_probe_world"><failure message="FileNotFoundError"/></testcase>'
        '<testcase classname="%(p)s" name="test_probe_meta"><failure message="PROBE-FACTOR:meta"/></testcase>'
        '</testsuite></testsuites>' % {"p": probe}, encoding="utf-8")
    res = dsr.summarize(xml)
    assert res["files"] == {"test_promote.py": {"tests": 3, "red": 1, "skipped": 1},
                            "test_notify_dispatch.py": {"tests": 1, "red": 1, "skipped": 0}}
    assert res["classes"] == {"dirty-tree": 1, "agent-conf": 1}
    assert res["probes"] == {"agents": "red", "gitignore": "green", "world": "broken", "meta": "red"}
    assert dsr.control_verdict(res["probes"]) == (False, {"gitignore": "green", "world": "broken"})
    assert dsr.control_verdict({}) == (False, {f: "missing" for f in dsr.FACTORS})
    assert dsr.control_verdict({f: "red" for f in dsr.FACTORS}) == (True, {})


@needs_psutil
def test_stop_daemons_stops_only_a_process_that_carries_this_runtime_dir(tmp_path):
    """A pid file alone is never trusted: the process must be VERIFIABLE as carrying this RUNTIME_DIR.

    In a PID namespace without its own /proc (the "unshare --fork --pid --net" launch shape, g-358-244
    rerun-3) the pids this test knows are not the numbers /proc lists, so the harness's only safe move is to
    refuse (kill nothing it cannot verify): that refusal IS the contract, and this test pins it. Kill the
    verified owner, kill no stranger (one with no RUNTIME_DIR, one carrying another leg's), and when it cannot
    verify, kill none of them."""
    rt = tmp_path / "rt"
    rt.mkdir()
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    mine = subprocess.Popen(sleeper, env={**os.environ, "RUNTIME_DIR": str(rt)})
    other = subprocess.Popen(sleeper, env={k: v for k, v in os.environ.items() if k != "RUNTIME_DIR"})
    rival = subprocess.Popen(sleeper, env={**os.environ, "RUNTIME_DIR": str(tmp_path / "another-leg")})
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    try:
        for stranger in (other, rival):
            (rt / "daemon.pid").write_text(str(stranger.pid), encoding="utf-8")
            assert dsr.stop_daemons(rt) == [] and stranger.poll() is None, "a stale pid file must not kill a stranger"
        for junk in ("not-a-pid", str(done.pid)):  # a stale pid file is refused quietly: this runs in a finally
            (rt / "daemon.pid").write_text(junk, encoding="utf-8")
            assert dsr.stop_daemons(rt) == []
        (rt / "daemon.pid").write_text(str(mine.pid), encoding="utf-8")
        blind = not dsr.own_proc_view()
        assert dsr.stop_daemons(rt) == ([] if blind else [mine.pid]), (
            "blind /proc: unverifiable pid must be refused, not killed" if blind
            else "verifiable owner with this RUNTIME_DIR must be stopped")
        if blind:
            assert mine.poll() is None, "the refused process must still be alive"
        else:
            assert mine.wait(timeout=10) is not None
    finally:
        for proc in (mine, other, rival):
            proc.kill()
            proc.wait()


@needs_psutil
def test_stop_daemons_does_not_depend_on_proc(tmp_path, monkeypatch):
    """Native Windows has no /proc: the old read raised OSError, so 40 of 40 shaped legs measured on a Windows
    box reported an empty list and every daemon a test spawned outlived its leg (g-115-14797).

    The harness's own reads of /proc are made to fail the way Windows fails them, while psutil keeps reading
    the platform's real process table. Restoring a /proc-only read turns this red."""
    def deny(path):
        if str(path).replace("\\", "/").startswith("/proc"):
            raise FileNotFoundError(2, "No such file or directory", str(path))

    class NoProcPath(type(Path())):
        def read_bytes(self):
            deny(self)
            return super().read_bytes()

        def read_text(self, *args, **kwargs):
            deny(self)
            return super().read_text(*args, **kwargs)

    real_open = open

    def no_proc_open(path, *args, **kwargs):
        deny(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(dsr, "Path", NoProcPath)
    monkeypatch.setattr(dsr, "open", no_proc_open, raising=False)
    for read in (lambda: dsr.Path("/proc/%d/environ" % os.getpid()).read_bytes(),
                 lambda: dsr.open("/proc/%d/environ" % os.getpid(), "rb")):
        with pytest.raises(OSError):  # the control: this simulation does blind the harness
            read()
    rt = tmp_path / "rt"
    rt.mkdir()
    mine = _spawn(SLEEPER, rt=rt)
    try:
        (rt / "daemon.pid").write_text(str(mine.pid), encoding="utf-8")
        assert dsr.stop_daemons(rt) == [mine.pid]
        assert mine.wait(timeout=10) is not None
    finally:
        _reap(mine)


def _stop_a_tree(tmp_path, tag, launcher_argv):
    """Start the TREE stand-in, point daemon.pid at its depth-1 process and stop; returns (pids, stopped, alive)."""
    script = tmp_path / "tree.py"
    script.write_text(TREE, encoding="utf-8")
    rt, log = tmp_path / ("rt-" + tag), tmp_path / ("pids-" + tag + ".txt")
    rt.mkdir()
    launcher = _spawn([sys.executable, str(script), "3", str(log)] + launcher_argv, rt=rt)
    pids = []
    try:
        _wait_for(lambda: log.exists() and len(log.read_text().split()) == 4)
        pids = [int(p) for p in log.read_text().split()]  # two launchers, the daemon, the daemon's child
        (rt / "daemon.pid").write_text(str(pids[2]), encoding="utf-8")
        stopped = dsr.stop_daemons(rt)
        return pids, stopped, [_alive(p) for p in pids]
    finally:
        for pid in pids:
            try:
                psutil.Process(pid).kill()
            except psutil.Error:
                pass
        _reap(launcher)


@needs_psutil
def test_stop_daemons_takes_the_launchers_and_the_children_down_with_the_daemon(tmp_path):
    """daemon.pid names the python.exe child of a py.exe launcher (two launchers deep when python runs from a venv),
    and nothing cascades from a killed child to them (rb-953): stopping the pid alone left the launchers, and the
    daemon's own children, running. The climb stops at the first parent that is not an "-m mind_api.src" launcher
    (the pytest runner, in a real leg), which is left alone."""
    pids, stopped, alive = _stop_a_tree(tmp_path, "launcher", ["-m", "mind_api.src"])
    assert stopped == sorted(pids) and alive == [False] * 4
    pids, stopped, alive = _stop_a_tree(tmp_path, "plain", [])
    assert stopped == sorted(pids[1:]) and alive == [True, False, False, False], "only launchers go down with a daemon"


@needs_psutil
def test_stop_daemons_refuses_a_pid_that_another_host_published(tmp_path):
    """guard-7625: daemon.host names the host that published daemon.pid. A pid that is another host's is never
    signalled from here, whether its heartbeat is fresh or has lapsed; this host's own marker changes nothing."""
    rt = tmp_path / "rt"
    rt.mkdir()
    mine = _spawn(SLEEPER, rt=rt)
    try:
        (rt / "daemon.pid").write_text(str(mine.pid), encoding="utf-8")
        marker = rt / "daemon.host"
        marker.write_text("some-other-host\n", encoding="utf-8")
        assert dsr.stop_daemons(rt) == [] and mine.poll() is None, "a fresh foreign marker holds the pid"
        long_ago = time.time() - 3600
        os.utime(marker, (long_ago, long_ago))
        assert dsr.stop_daemons(rt) == [] and mine.poll() is None, "a lapsed heartbeat does not make the pid ours"
        marker.write_text(socket.gethostname().upper() + "\n", encoding="utf-8")
        assert dsr.stop_daemons(rt) == [mine.pid], "the control: this host's own marker stops it"
        assert mine.wait(timeout=10) is not None
    finally:
        _reap(mine)


@needs_psutil
def test_stop_daemons_sweeps_a_daemon_by_the_leg_worktree(tmp_path):
    """A test can start its daemon with a RUNTIME_DIR of its own, so daemon.pid never names it: three such daemons
    outlived one leg of the v2.12.115 cut. Given the worktree, an "-m mind_api.src" process whose cwd is under it
    is stopped. The controls survive: the same process in a directory that shares the worktree's name as a
    prefix, and a process under the worktree that is no daemon."""
    rt, wt, sibling = tmp_path / "rt", tmp_path / "wt", tmp_path / "wt-sibling"
    for d in (rt, wt / "sub", sibling):
        d.mkdir(parents=True)
    inside = _spawn(DAEMON_LIKE, cwd=wt / "sub")
    outside = _spawn(DAEMON_LIKE, cwd=sibling)
    bystander = _spawn(SLEEPER, cwd=wt / "sub")
    try:
        assert dsr.stop_daemons(rt) == [] and inside.poll() is None, "no worktree given, no sweep"
        assert dsr.stop_daemons(rt, wt) == [inside.pid]
        assert inside.wait(timeout=10) is not None
        assert outside.poll() is None and bystander.poll() is None
    finally:
        _reap(inside, outside, bystander)


@needs_psutil
def test_stop_daemons_kills_what_ignores_the_request_to_stop(tmp_path, monkeypatch):
    """A daemon that does not exit on terminate() must not be left holding the leg's worktree: it is killed once
    DAEMON_STOP_GRACE has run out, and stop_daemons returns only after it is gone."""
    monkeypatch.setattr(dsr, "DAEMON_STOP_GRACE", 0.5)
    rt, wt, ready = tmp_path / "rt", tmp_path / "wt", tmp_path / "ready"
    rt.mkdir()
    wt.mkdir()
    code = ("import pathlib, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "pathlib.Path(sys.argv[1]).write_text('ready'); time.sleep(60)")
    stubborn = _spawn([sys.executable, "-c", code, str(ready), "-m", "mind_api.src"], cwd=wt)
    try:
        _wait_for(ready.exists)  # the request to stop is ignored only once the handler is installed
        assert dsr.stop_daemons(rt, wt) == [stubborn.pid]
        assert not _alive(stubborn.pid)
    finally:
        _reap(stubborn)


@needs_psutil
@pytest.mark.skipif(os.name == "nt", reason="terminate() is TerminateProcess on Windows: no shutdown handler runs")
def test_stop_daemons_lets_a_daemon_exit_on_its_own_before_it_kills_it(tmp_path):
    """A daemon's own shutdown (it clears its runtime files when asked to stop) gets DAEMON_STOP_GRACE before kill()."""
    wt, ready, goodbye = tmp_path / "wt", tmp_path / "ready", tmp_path / "said-goodbye"
    wt.mkdir()
    code = ("import pathlib, signal, sys, time; signal.signal(signal.SIGTERM, lambda *a: "
            "(time.sleep(0.5), pathlib.Path(sys.argv[2]).write_text('bye'), sys.exit(0))); "
            "pathlib.Path(sys.argv[1]).write_text('ready'); time.sleep(60)")
    polite = _spawn([sys.executable, "-c", code, str(ready), str(goodbye), "-m", "mind_api.src"], cwd=wt)
    try:
        _wait_for(ready.exists)
        assert dsr.stop_daemons(tmp_path / "rt", wt) == [polite.pid]
        assert goodbye.exists(), "killed before its own shutdown could finish"
    finally:
        _reap(polite)


@needs_psutil
def test_stop_daemons_survives_an_unreadable_process_table(tmp_path, monkeypatch, capsys):
    """stop_daemons runs in a finally: it must report a process table it cannot read, never raise out of the cleanup."""
    def unreadable(*args):
        raise FileNotFoundError(2, "No such file or directory", "/proc")

    monkeypatch.setattr(dsr, "own_proc_view", lambda: True)
    monkeypatch.setattr(dsr, "find_daemons", unreadable)
    assert dsr.stop_daemons(tmp_path, tmp_path) == []
    assert "unreadable" in capsys.readouterr().err


def test_is_daemon_cmdline_reads_a_module_launch_of_the_daemon():
    """The launcher and the daemon both read "-m mind_api.src" in their argv; nothing else is one."""
    for argv in (["py", "-3", "-m", "mind_api.src"], ["python", "-m", "mind_api.src.__main__"]):
        assert dsr.is_daemon_cmdline(argv), argv
    for argv in ([], ["python", "mind_api.src"], ["python", "-m", "pytest", "mind_api/tests"],
                 ["python", "-m", "mind_api.srcx"], ["python", "-m"]):
        assert not dsr.is_daemon_cmdline(argv), argv


@needs_psutil
def test_stop_daemons_signals_nothing_when_proc_is_another_pid_namespaces(tmp_path, monkeypatch, capsys):
    """"unshare --fork --pid" without --mount-proc leaves the parent's /proc mounted: the pids it lists are not the
    numbers those processes carry here, so signalling one could hit an unrelated process, this harness's own
    included. The one tell is /proc/self naming this process by a number other than its pid."""
    rt, wt = tmp_path / "rt", tmp_path / "wt"
    rt.mkdir()
    wt.mkdir()
    mine = _spawn(SLEEPER, rt=rt)
    inside = _spawn(DAEMON_LIKE, cwd=wt)
    try:
        (rt / "daemon.pid").write_text(str(mine.pid), encoding="utf-8")
        real_readlink = os.readlink
        with monkeypatch.context() as m:
            m.setattr(os, "readlink", lambda p, *a, **k: "4242424" if str(p) == "/proc/self" else real_readlink(p, *a, **k))
            assert dsr.own_proc_view() is False
            assert dsr.stop_daemons(rt, wt) == []
        assert mine.poll() is None and inside.poll() is None, "nothing may be signalled by a foreign /proc's pid"
        assert "PID namespace" in capsys.readouterr().err

        def no_proc_self(path, *args, **kwargs):
            raise FileNotFoundError(2, "No such file or directory", str(path))

        with monkeypatch.context() as m:
            m.setattr(os, "readlink", no_proc_self)
            assert dsr.own_proc_view() is True, "no /proc/self (Windows, macOS) is not a foreign PID namespace"
        if dsr.own_proc_view():  # the control: the same call over this process's own /proc stops both
            assert dsr.stop_daemons(rt, wt) == sorted([mine.pid, inside.pid])
    finally:
        _reap(mine, inside)


def test_stop_daemons_says_so_when_psutil_is_missing(tmp_path, monkeypatch, capsys):
    """Without psutil nothing can be identified, and an empty list that reads as "no daemon" is the defect that hid
    40 of 40 legs: the harness must say that it identified nothing."""
    rt = tmp_path / "rt"
    rt.mkdir()
    # Not _spawn: that waits for the stand-in through psutil, which this box may be missing for real.
    mine = subprocess.Popen(SLEEPER, env={**os.environ, "RUNTIME_DIR": str(rt)})
    try:
        (rt / "daemon.pid").write_text(str(mine.pid), encoding="utf-8")
        monkeypatch.setattr(dsr, "psutil", None)
        assert dsr.stop_daemons(rt, tmp_path) == [] and mine.poll() is None
        assert "psutil is not installed" in capsys.readouterr().err
    finally:
        _reap(mine)


def test_foreign_host_agrees_with_the_runtime_lifecycle(tmp_path, monkeypatch):
    """foreign_host is the harness's copy of the daemon's owner-host test, which a Layer-1 script cannot import. A
    fresh marker is judged the same by both; a lapsed one is the one place the harness is stricter, as
    lifecycle.foreign_host_hold says it may be: that daemon is gone, but its pid is still not ours to signal."""
    from mind_api.src import lifecycle
    rt = tmp_path / "rt"
    rt.mkdir()
    monkeypatch.setenv("RUNTIME_DIR", str(rt))
    marker, here = rt / "daemon.host", lifecycle.local_host_id(tmp_path)
    for text, foreign in ((None, False), ("", False), (here, False), ("  %s\n" % here.upper(), False),
                          ("another-host-" + here, True)):
        if text is None:
            marker.unlink(missing_ok=True)
        else:
            marker.write_text(text, encoding="utf-8")
        assert (dsr.foreign_host(rt) is not None) == foreign == (lifecycle.foreign_host_hold(tmp_path) is not None)
    long_ago = time.time() - 3600
    os.utime(marker, (long_ago, long_ago))
    assert lifecycle.foreign_host_hold(tmp_path) is None and dsr.foreign_host(rt) == "another-host-" + here


def test_local_host_id_agrees_with_the_runtime_lifecycle_for_a_wsl_guest(tmp_path, monkeypatch):
    """A WSL guest working on a Windows drive is another host to the native daemon (lifecycle.local_host_id). The
    harness copy must name it the same way, or a guest-side run would judge a live native daemon's files its own
    and signal the pid they name."""
    from mind_api.src import lifecycle
    drive_dir = "/mnt/c/repo/mind_api/state"
    monkeypatch.setattr(lifecycle, "runtime_dir", lambda root: Path(drive_dir))
    plain = socket.gethostname().strip().lower()
    for kernel, expected in (("6.6.87.2-microsoft-standard-WSL2", plain + "+wsl"), ("4.4.0-19041-Microsoft", plain + "+wsl"),
                             ("6.8.0-137-generic", plain), (None, plain)):
        if kernel is None:
            monkeypatch.delattr(os, "uname", raising=False)
        else:
            monkeypatch.setattr(os, "uname", lambda k=kernel: types.SimpleNamespace(release=k), raising=False)
        assert dsr.local_host_id(drive_dir) == lifecycle.local_host_id(tmp_path) == expected, kernel
        assert dsr.local_host_id(str(tmp_path)) == plain, kernel   # off a Windows drive the name is unchanged


def test_foreign_host_judges_a_marker_by_local_host_id(tmp_path, monkeypatch):
    """foreign_host reads this host through local_host_id: a qualified guest and its bare Windows host differ."""
    monkeypatch.setattr(dsr, "local_host_id", lambda rt_dir: "this-guest+wsl")
    marker = tmp_path / "daemon.host"
    for text, foreign in (("this-guest+wsl\n", None), ("this-guest\n", "this-guest"), ("other-host\n", "other-host")):
        marker.write_text(text, encoding="utf-8")
        assert dsr.foreign_host(tmp_path) == foreign, text


def test_parse_invisible_reads_the_runner_verdicts():
    text = ("PASS test_a.py\nFAIL(rc=1) test_b.py\nQUARANTINED test_c.py — open goal\n"
            "PASS test_d.sh (shell)\nFAIL(rc=3) test_e.sh (shell)\n"
            "SKIP test_f.sh (shell) — SKIP: needs a reachable daemon\n"
            "invisible-suites: 2/5 files passed, 1 quarantined\n")
    assert dsr.parse_invisible(text) == {"test_a.py": "PASS", "test_b.py": "RED", "test_c.py": "QUARANTINED",
                                         "test_d.sh": "PASS", "test_e.sh": "RED", "test_f.sh": "SKIP"}


def test_parse_skip_reasons_reads_python_and_shell_skip_lines():
    text = ("SKIP test_a.py — SKIP: needs a reachable daemon\n"
            "SKIP test_b.sh (shell) — SKIP: needs a resident agent; the other 4 assertions passed\n"
            "PASS test_c.py\n")
    assert dsr.parse_skip_reasons(text) == {
        "test_a.py": "SKIP: needs a reachable daemon",
        "test_b.sh": "SKIP: needs a resident agent; the other 4 assertions passed"}


def test_summarize_names_the_file_of_a_module_that_skips_or_breaks_at_import(tmp_path):
    """A module that skips or errors at import is one junit testcase with an EMPTY classname. Read from a real
    pytest run, because the shape is pytest's: a row filed under no name is re-run as a script and reads red."""
    tests = tmp_path / "core" / "scripts" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_needs_a_lib.py").write_text(
        'import pytest\npytest.importorskip("no_such_module_zz")\n\ndef test_x():\n    pass\n', encoding="utf-8")
    (tests / "test_broken_at_import.py").write_text(
        "import no_such_module_zz\n\ndef test_x():\n    pass\n", encoding="utf-8")
    xml = tmp_path / "r.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--no-header", "-q",
                    "--continue-on-collection-errors", "--junitxml=%s" % xml, "core/scripts/tests"],
                   cwd=tmp_path, capture_output=True, text=True)
    res = dsr.summarize(xml)
    assert res["files"] == {"test_needs_a_lib.py": {"tests": 1, "red": 0, "skipped": 1},
                            "test_broken_at_import.py": {"tests": 1, "red": 1, "skipped": 0}}
    reasons = res["skips"]["test_needs_a_lib.py"]
    assert list(reasons.values()) == [1] and "no_such_module_zz" in next(iter(reasons)), reasons


def test_the_marks_plugin_skips_a_marked_test_with_its_reason(tmp_path):
    (tmp_path / (dsr.MARKS_PLUGIN + ".py")).write_text(dsr.marks_source(), encoding="utf-8")
    (tmp_path / "test_marked.py").write_text(
        "import pytest\n\n\n"  # apart: straight after a written \n the decorator reads as an email address to the seed's scan
        "@pytest.mark.daemon_integration\ndef test_marked():\n    raise AssertionError\n"
        "\n\ndef test_control():\n    raise AssertionError\n", encoding="utf-8")
    xml = tmp_path / "r.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", dsr.MARKS_PLUGIN,
                    "--no-header", "-q", "--junitxml=%s" % xml, "test_marked.py"],
                   cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(tmp_path)), capture_output=True, text=True)
    res = dsr.summarize(xml)
    assert res["files"] == {"test_marked.py": {"tests": 2, "red": 1, "skipped": 1}}
    assert res["skips"]["test_marked.py"] == {
        "daemon_integration: %s" % dsr.SHAPE_SKIPPED_MARKS["daemon_integration"]: 1}


def test_the_marks_the_shape_skips_are_the_ones_the_suite_runner_leaves_out(tmp_path):
    """On a reshaped tree run-full-suite.py's own two decisions say a one-agent, non-frontier downstream, and its
    default marker filter leaves daemon_integration out."""
    path = SCRIPT.with_name("run-full-suite.py")
    spec = importlib.util.spec_from_file_location("run_full_suite_for_marks", path)
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    dsr.reshape(wt, tmp_path / "skel", strategy)
    names, why = suite._populated_agents(wt / "agents")
    assert names is not None and len(names) < 2, (names, why)
    role, why = suite._frontier_world_role(tmp_path / "skel" / "world")
    assert role not in (None, "frontier"), (role, why)
    assert 'marker_terms.append("not daemon_integration")' in path.read_text(encoding="utf-8")
    assert set(dsr.SHAPE_SKIPPED_MARKS) == {"daemon_integration", "fleet_layout", "frontier_world"}


def test_a_named_file_the_ref_lacks_is_missing_not_a_run_of_everything(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "test_here.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    args, missing = dsr.pytest_args(tmp_path, ["core/test_here.py", "core/test_gone.py", "core/test_gone.sh"])
    assert args == ["core/test_here.py"] and missing == ["core/test_gone.py", "core/test_gone.sh"]
    assert dsr.pytest_args(tmp_path, ["core/test_gone.py"]) == ([], ["core/test_gone.py"])
    # only options left: bare pytest would collect every test path
    assert dsr.pytest_args(tmp_path, ["core/test_gone.py", "-k", "x"]) == ([], ["core/test_gone.py"])
    assert dsr.pytest_args(tmp_path, ["core/test_here.py::test_x"]) == (["core/test_here.py::test_x"], [])


def test_only_a_file_pytest_collects_nothing_from_is_run_as_a_script(tmp_path):
    (tmp_path / "test_main_style.py").write_text("def main():\n    return 0\n", encoding="utf-8")
    (tmp_path / "test_pytest_style.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    scripts, unmeasured = dsr.route_unentered(
        tmp_path, ["test_main_style.py", "test_pytest_style.py", "test_shell.sh"])
    assert scripts == ["test_main_style.py", "test_shell.sh"] and unmeasured == ["test_pytest_style.py"]


def test_probes_are_green_in_a_dev_tree(tmp_path):
    _dev_tree(tmp_path / "dev")
    assert _probe_verdicts(tmp_path / "dev") == {f: "green" for f in dsr.FACTORS}


def test_probes_are_red_for_their_own_reason_in_a_reshaped_tree(tmp_path):
    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    dsr.reshape(wt, tmp_path / "skel", strategy)
    verdicts = _probe_verdicts(wt)
    assert verdicts == {f: "red" for f in dsr.FACTORS}
    assert dsr.control_verdict(verdicts) == (True, {})


def test_two_leg_split_keeps_the_probe_out_of_the_directory_collection(tmp_path):
    """Pin the probe-leg / main-leg split (measured 2026-10-08 zc-10).

    Pre-fix the probe was an explicit arg NEXT TO the directory targets. On this box's
    pytest 7.4.4 an explicit file path and a directory that contains it are TWO collection
    roots, so the probe ran twice (8 items vs 4, same args); the late pass read a
    suite-dirtied tree and flipped agents=green over an otherwise 4/4-red control. The
    fix: probe leg = probe path alone (exactly 4 cases); main leg = directories alone
    (0 probe cases, the probe name matches no python_files pattern).
    """
    def _probe_items(args, tree):
        r = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
                            "--no-header", "-q", "--collect-only"] + args,
                           cwd=tree, capture_output=True, text=True)
        return [ln for ln in r.stdout.splitlines()
                if dsr.PROBE_NAME in ln and ("::" in ln or ": 4" in ln or ": 8" in ln)]

    wt = tmp_path / "wt"
    strategy = _dev_tree(wt)
    dsr.reshape(wt, tmp_path / "skel", strategy)
    (wt / dsr.PROBE_REL).write_text(dsr.probe_source(DEV_AGENT, DEV_GOAL), encoding="utf-8")
    # probe leg: the explicit probe path is the ONLY arg
    assert len(_probe_items([dsr.PROBE_REL], wt)) == 4
    # main leg: directories only; the probe must not appear in the collection at all
    assert _probe_items(["core/scripts/tests", "core/tests"], wt) == []


def test_script_still_compiles_after_the_staging_namespace_rename():
    """The staging sync renames MIND_ to MIND_ in every file (guard-5584), so the script must still
    compile once it has. v2.12.97 shipped a keyword call naming both MIND_AGENT and MIND_AGENT; the
    rename repeated the keyword, a SyntaxError that aborted pytest collection on every downstream
    Mind (omni-407). Only a call's keywords fail this way: a dict literal's repeated keys are legal."""
    compile(SCRIPT.read_text(encoding="utf-8").replace("MIND_", "MIND_"), str(SCRIPT), "exec")
