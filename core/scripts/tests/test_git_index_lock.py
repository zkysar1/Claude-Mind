"""test_git_index_lock.py - one stale-index.lock judgement and its three callers
(g-115-16245). Hermetic tmp repos; the real checkout's lock is never touched."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _git_index_lock as gil  # noqa: E402
from test_iteration_push import (_clone_pair, _commit_file, _default_flags,  # noqa: E402
                                 _must, _run_push, _tip)

# The platform test comes first: on Windows the production scan is tasklist (os.name == "nt"), so these tests
# have nothing to pin there, whatever a directory named proc/self at the root of the current drive says.
linux_only = pytest.mark.skipif(not (sys.platform.startswith("linux") and os.path.isdir("/proc/self")),
                                reason="per-repo process scoping reads /proc (Linux only)")


@pytest.fixture(autouse=True)
def _no_bound_override(monkeypatch):
    monkeypatch.delenv(gil.MIN_AGE_ENV, raising=False)
    monkeypatch.delenv("ITERATION_COMMIT_GIT_LOCK_STALE_S", raising=False)


def _repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
    return r


def _lock(repo: Path, age_s: float) -> Path:
    p = repo / ".git" / "index.lock"
    p.write_bytes(b"")
    then = time.time() - age_s
    os.utime(p, (then, then))
    return p


def _live_git(repo: Path) -> subprocess.Popen:
    """A real git process working on the repo: it blocks reading stdin."""
    proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    proc.stdin.write(b"HEAD\n")
    proc.stdin.flush()
    proc.stdout.readline()  # it is up and has changed into the repo
    return proc


def _stop(proc: subprocess.Popen) -> None:
    proc.stdin.close()
    proc.wait(timeout=30)
    proc.stdout.close()


@pytest.fixture(autouse=True)
def _census_sees_only_this_process(monkeypatch):
    """The Windows scan is tasklist: it counts every git.exe on the box, whatever repo it works on, so a test of
    the age, identity or removal rules is red whenever any other git runs. Those tests get a census holding this
    process and no git. The POSIX scan reads one repo's /proc entries and needs no help, and the tests that pin
    it are linux_only. A test that wants another census patches scan_processes itself."""
    if os.name == "nt":
        monkeypatch.setattr(gil, "scan_processes", lambda _repo: ({os.getpid()}, []))


def _skip_if_another_git_was_seen(r) -> None:
    """A child process takes its own census, which a test cannot patch. Its verdict names the cause: on Windows
    live-process means the scan counted some git.exe, not that this repo's lock is held."""
    if os.name == "nt" and "live-process" in r.stderr:
        pytest.skip("the Windows census counts every git.exe on the box and another git was running")


OLD = gil.DEFAULT_MIN_AGE_S + 60


# -- the predicate ---------------------------------------------------------
def test_absent(tmp_path):
    assert gil.assess(str(_repo(tmp_path)))["state"] == "absent"


def test_old_unheld_lock_is_stale_and_cleared(tmp_path):
    repo = _repo(tmp_path)
    lock = _lock(repo, OLD)
    assert gil.assess(str(repo), recheck_s=0)["state"] == "stale"
    assert lock.exists(), "assess must not remove"
    res = gil.clear(str(repo), recheck_s=0)
    assert res["cleared"] and not lock.exists()
    # git spells a path as it is on disk, and a Windows tmp path can differ from that spelling in case
    logged = (repo / ".git" / gil.CLEAR_LOG).read_text(encoding="utf-8")
    assert os.path.normcase(str(lock)) in os.path.normcase(logged)


def test_young_lock_is_kept(tmp_path):
    repo = _repo(tmp_path)
    lock = _lock(repo, gil.DEFAULT_MIN_AGE_S - 60)
    res = gil.clear(str(repo), recheck_s=0)
    assert res["state"] == "fresh" and not res["cleared"] and lock.exists()


@linux_only
def test_live_git_process_on_the_repo_keeps_the_lock(tmp_path):
    repo = _repo(tmp_path)
    _configure(repo)
    _commit_file(repo, "a.txt", "a\n", "a")
    proc = _live_git(repo)
    try:
        lock = _lock(repo, OLD)
        res = gil.clear(str(repo), recheck_s=0)
        assert res["state"] == "live-process", res
        assert lock.exists()
    finally:
        _stop(proc)
    assert gil.clear(str(repo), recheck_s=0)["cleared"], "positive control"


@linux_only
def test_git_process_on_another_repo_does_not_hold(tmp_path):
    repo = _repo(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(other)], check=True)
    _configure(other)
    _commit_file(other, "a.txt", "a\n", "a")
    proc = _live_git(other)
    try:
        _lock(repo, OLD)
        assert gil.clear(str(repo), recheck_s=0)["cleared"]
    finally:
        _stop(proc)


def _configure(repo: Path) -> bool:
    _must(repo, "config", "user.name", "t")
    _must(repo, "config", "user.email", "t@test.local")
    return True


@pytest.mark.parametrize("alive", [True, False])
def test_sibling_pid_lock(tmp_path, alive):
    repo = _repo(tmp_path)
    lock = _lock(repo, OLD)
    if alive:
        pid = os.getpid()
    else:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        pid = dead.pid
    sib = repo / ".git" / f"next-index-{pid}.lock"
    sib.write_bytes(b"")
    res = gil.clear(str(repo), recheck_s=0)
    assert res["cleared"] is (not alive), res
    assert lock.exists() is alive and sib.exists() is alive


def test_unreadable_process_table_is_not_stale(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    lock = _lock(repo, OLD)
    monkeypatch.setattr(gil, "scan_processes", lambda _repo: None)
    res = gil.clear(str(repo), recheck_s=0)
    assert res["state"] == "unknown" and lock.exists()


def test_lock_changing_between_reads_is_kept(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    lock = _lock(repo, OLD)
    real_sleep = time.sleep

    def writer(s):
        # gil.time is the stdlib module, and Popen.wait(timeout=) also sleeps
        # through time.sleep: write only on the predicate's own re-check, or a
        # slow `git rev-parse` rewrites the lock before the first read.
        if s != gil.RECHECK_S:
            return real_sleep(s)
        lock.write_bytes(b"more")

    monkeypatch.setattr(gil.time, "sleep", writer)
    # assess, not clear: clear re-checks identity itself and would mask this read
    assert gil.assess(str(repo))["state"] == "changed"
    assert lock.exists()


def test_lock_replaced_after_the_judgement_is_kept(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    lock = _lock(repo, OLD)
    judged = gil.assess

    def then_replaced(*args, **kw):
        res = judged(*args, **kw)
        lock.write_bytes(b"new owner")
        return res

    monkeypatch.setattr(gil, "assess", then_replaced)
    res = gil.clear(str(repo), recheck_s=0)
    assert res["state"] == "changed" and not res["cleared"] and lock.exists()


# -- branches of the process scan, over a made-up /proc ---------------------
def _fake_proc(tmp_path, monkeypatch, repo, others, own=True):
    root = tmp_path / "proc"
    root.mkdir(parents=True, exist_ok=True)
    table = dict(others)
    if own:
        table[os.getpid()] = {"argv": ["python3"], "comm": "python3"}
    for pid, p in table.items():
        d = root / str(pid)
        d.mkdir(parents=True)
        if p.get("opaque"):
            (d / "cmdline").mkdir()  # reading a directory raises OSError
            (d / "comm").mkdir()
            continue
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in p["argv"]))
        (d / "comm").write_text(p["comm"], encoding="utf-8")
        if p.get("cwd"):
            os.symlink(p["cwd"], d / "cwd")
        elif "cwd" in p:
            (d / "cwd").write_text("")  # readlink of a plain file: an unreadable cwd
    monkeypatch.setattr(gil, "PROC", str(root))
    return gil._scan_proc(str(repo))


def _git_row(*argv, cwd="/elsewhere"):
    return {"argv": list(argv), "comm": "git", "cwd": cwd}


@linux_only
@pytest.mark.parametrize("row,counted", [
    (_git_row("git", "status", cwd=None), True),                     # cwd unreadable
    (_git_row("git", "--git-dir=REPO/.git", "gc"), True),            # repo in argv
    (_git_row("git", "status"), False),                              # another repo
    (_git_row("git", "fsmonitor--daemon", "run", cwd=None), False),  # helper daemon
    (_git_row("git", "commit", "-m", "no fsmonitor--daemon", cwd=None), True),
])
def test_scan_branches(tmp_path, monkeypatch, row, counted):
    repo = _repo(tmp_path)
    row = {**row, "argv": [a.replace("REPO", str(repo)) for a in row["argv"]]}
    pids, gits = _fake_proc(tmp_path, monkeypatch, repo, {4242: row})
    assert (4242 in gits) is counted


@linux_only
def test_a_git_process_that_exited_mid_look_does_not_count(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    gone = {"argv": ["git", "status"], "comm": "git"}  # no cwd entry at all
    assert _fake_proc(tmp_path, monkeypatch, repo, {4242: gone})[1] == []


@linux_only
@pytest.mark.parametrize("option,euid,hidden", [
    ("hidepid=2", 1000, True), ("hidepid=invisible", 1000, True),
    ("hidepid=2", 0, False), ("relatime", 1000, False)])
def test_a_process_table_that_hides_others_is_unreadable(
        tmp_path, monkeypatch, option, euid, hidden):
    repo = _repo(tmp_path)
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "mounts").write_text(
        f"proc /proc proc rw,{option} 0 0\n", encoding="utf-8")
    monkeypatch.setattr(gil.os, "geteuid", lambda: euid, raising=False)
    assert (_fake_proc(tmp_path, monkeypatch, repo, {}) is None) is hidden


@linux_only
def test_scan_without_itself_or_with_an_opaque_process_is_unreadable(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    assert _fake_proc(tmp_path / "a", monkeypatch, repo, {1: _git_row("git")}, own=False) is None
    assert _fake_proc(tmp_path / "b", monkeypatch, repo, {1: {"opaque": True}}) is None


def test_second_holder_check_counts(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    lock = _lock(repo, OLD)
    answers = iter([({os.getpid()}, []), ({os.getpid()}, [77])])
    monkeypatch.setattr(gil, "scan_processes", lambda _repo: next(answers))
    assert gil.assess(str(repo), recheck_s=0)["state"] == "live-process"
    assert lock.exists()


@linux_only
def test_a_non_git_holder_with_the_file_open_keeps_it(tmp_path):
    repo = _repo(tmp_path)
    lock = _lock(repo, OLD)
    with open(lock, "rb"):
        assert gil.clear(str(repo), recheck_s=0)["state"] == "holder-alive"
    assert gil.clear(str(repo), recheck_s=0)["cleared"], "positive control"


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "inf", "soon"])
def test_a_bad_bound_never_makes_a_new_lock_stale(tmp_path, monkeypatch, raw):
    repo = _repo(tmp_path)
    lock = _lock(repo, 1)
    monkeypatch.setenv(gil.MIN_AGE_ENV, raw)
    assert gil.clear(str(repo), recheck_s=0)["state"] == "fresh" and lock.exists()


def test_sibling_made_after_removal_survives(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    _lock(repo, OLD)
    new = repo / ".git" / f"next-index-{os.getpid()}.lock"
    real = os.remove

    def remove_then_new_holder(path):
        real(path)
        if str(path).endswith("index.lock") and not new.exists():
            new.write_bytes(b"")

    monkeypatch.setattr(gil.os, "remove", remove_then_new_holder)
    assert gil.clear(str(repo), recheck_s=0)["cleared"] and new.exists()


@linux_only
def test_a_subdirectory_is_scoped_on_the_root(tmp_path):
    repo = _repo(tmp_path)
    _configure(repo)
    _commit_file(repo, "sub/a.txt", "a\n", "a")
    proc = _live_git(repo)
    try:
        _lock(repo, OLD)
        assert gil.assess(str(repo / "sub"), recheck_s=0)["state"] == "live-process"
    finally:
        _stop(proc)


# -- iteration-push --------------------------------------------------------
def _behind(tmp_path):
    """Clone A one commit ahead, clone B's push already on origin."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "b.txt", "b\n", "B: b")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "a.txt", "a\n", "A: a")
    return origin, a, b


def test_push_clears_a_stale_lock_and_syncs(tmp_path):
    origin, a, b = _behind(tmp_path)
    lock = _lock(a, OLD)
    r = _run_push(a, *_default_flags("--strict"))
    _skip_if_another_git_was_seen(r)
    assert r.returncode == 0, r.stderr
    assert "removed a verifiably stale index.lock" in r.stderr, r.stderr
    assert not lock.exists()
    assert (a / "b.txt").exists() and "push OK" in r.stderr, r.stderr
    assert _must(a, "rev-parse", "origin/main") == _tip(a)


def test_push_skips_a_young_lock(tmp_path):
    origin, a, b = _behind(tmp_path)
    lock = _lock(a, 60)
    r = _run_push(a, *_default_flags())
    assert "index.lock held" in r.stderr, r.stderr
    assert lock.exists() and not (a / "b.txt").exists()


@linux_only
def test_push_skips_an_old_lock_with_a_live_git_process(tmp_path):
    origin, a, b = _behind(tmp_path)
    proc = _live_git(a)
    try:
        lock = _lock(a, OLD)
        r = _run_push(a, *_default_flags())
        assert "index.lock held" in r.stderr and "live-process" in r.stderr, r.stderr
        assert lock.exists() and not (a / "b.txt").exists()
    finally:
        _stop(proc)


def test_push_dry_run_leaves_a_stale_lock(tmp_path):
    origin, a, b = _behind(tmp_path)
    lock = _lock(a, OLD)
    r = _run_push(a, *_default_flags("--dry-run"))
    assert "index.lock held" in r.stderr and lock.exists(), r.stderr


# -- iteration-commit ------------------------------------------------------
def test_iteration_commit_calls_the_shared_judgement():
    src = (CORE_SCRIPTS / "iteration-commit.sh").read_text(encoding="utf-8")
    body = src.split("clear_stale_git_lock_if_dead() {", 1)[1].split("\n}\n", 1)[0]
    assert "_git_index_lock.py" in body and "rm " not in body


@pytest.mark.parametrize("age,cleared", [(OLD, True), (60, False)])
def test_iteration_commit_recovery(tmp_path, age, cleared):
    repo = _repo(tmp_path)
    _configure(repo)
    _commit_file(repo, "base.txt", "base\n", "base")
    (repo / "feature.txt").write_text("x\n", encoding="utf-8")
    lock = _lock(repo, age)
    from _bash_helpers import BASH
    r = subprocess.run(
        [BASH, str(CORE_SCRIPTS / "iteration-commit.sh"), "--goal-id", "g-000-1",
         "--title", "Fix: probe", "--outcome", "deep", "--repo", str(repo)],
        capture_output=True, text=True, timeout=180)
    if cleared:
        _skip_if_another_git_was_seen(r)
    assert lock.exists() is (not cleared), r.stderr
    if cleared:
        assert '"commit_sha"' in r.stdout + r.stderr, r.stdout + r.stderr
    else:
        assert "NOT cleared" in r.stderr, r.stderr


# -- the watchdog probe ----------------------------------------------------
@pytest.fixture(scope="module")
def wd():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_git_index_lock", CORE_SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _probe(wd, repo: Path, filed: list, ok: bool = True):
    ctx = wd.WatchdogContext(agent_name="a", agent_dir=repo, project_root_path=repo)
    p = wd.GitIndexLockProbe(ctx)

    def fake(payload):
        filed.append(payload)
        return {"filed": ok, "goal_id": "g-000-2" if ok else None,
                "error": None if ok else "down"}

    p._file_goal = fake
    return p


def test_probe_fires_once_on_a_stale_lock(wd, tmp_path, monkeypatch):
    monkeypatch.setattr(gil.time, "sleep", lambda _s: None)
    repo, filed = _repo(tmp_path), []
    lock = _lock(repo, OLD)
    p = _probe(wd, repo, filed)
    ev = p.check()
    assert [e.event for e in ev] == ["git_index_lock_stale"] and len(filed) == 1
    again = _probe(wd, repo, filed)
    again.from_dict(p.to_dict())
    assert again.check() == [] and len(filed) == 1, "one report per lock"
    assert lock.exists(), "the probe only reads"
    lock.unlink()
    assert again.check() == [] and again.reported is None
    _lock(repo, OLD + 5)
    assert len(again.check()) == 1, "a new lock is a new finding"


@pytest.mark.parametrize("age", [None, 60])
def test_probe_quiet_without_a_stale_lock(wd, tmp_path, age):
    repo, filed = _repo(tmp_path), []
    if age is not None:
        _lock(repo, age)
    assert _probe(wd, repo, filed).check() == [] and filed == []


@pytest.mark.parametrize("age,fires", [
    (gil.DEFAULT_MIN_AGE_S * 4 + 60, True), (OLD, False)])
def test_probe_reports_a_held_lock_only_when_much_older(wd, tmp_path, monkeypatch, age, fires):
    monkeypatch.setattr(gil, "scan_processes", lambda _repo: ({os.getpid()}, [77]))
    repo, filed = _repo(tmp_path), []
    _lock(repo, age)
    assert bool(_probe(wd, repo, filed).check()) is fires
    assert [f["state"] for f in filed] == (["live-process"] if fires else [])


def test_probe_files_one_goal_through_the_goal_writer(wd, tmp_path, monkeypatch):
    import pointer_freshness as pf
    calls = []
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a: False)
    monkeypatch.setattr(wd, "_lane_pin_box_local_surface", lambda *a: None)

    def run(cmd, **kw):
        calls.append((cmd, kw["input"]))
        return subprocess.CompletedProcess(cmd, 0, '{"id": "g-000-3"}', "")

    monkeypatch.setattr(wd.subprocess, "run", run)
    ctx = wd.WatchdogContext(agent_name="a", agent_dir=tmp_path, project_root_path=tmp_path)
    out = wd.GitIndexLockProbe(ctx)._file_goal(
        {"state": "stale", "lock": "L", "age_s": 1, "min_age_s": 1, "detail": "d"})
    assert out == {"filed": True, "goal_id": "g-000-3", "error": None}
    assert "core/scripts/aspirations-add-goal.sh" in calls[0][0]
    assert "investigate:git-index-lock-stale-a-on-" in calls[0][1]
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a: True)
    assert wd.GitIndexLockProbe(ctx)._file_goal(
        {"state": "stale", "lock": "L", "age_s": 1, "min_age_s": 1, "detail": "d"})["dedup"]
    assert len(calls) == 1


def test_probe_retries_a_failed_filing(wd, tmp_path, monkeypatch):
    monkeypatch.setattr(gil.time, "sleep", lambda _s: None)
    repo, filed = _repo(tmp_path), []
    _lock(repo, OLD)
    p = _probe(wd, repo, filed, ok=False)
    assert len(p.check()) == 1
    assert p.check() == [] and len(filed) == 2
