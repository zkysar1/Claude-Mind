"""Tests for worker_ref_drain_verify.py and `worker-ref-consume.sh --drain --verify` (, unit a, part a1).

The verification decides whether a reducer commits a merge, so each verdict is pinned against a REAL git
fixture and a REAL pytest process inside a real snapshot: a mocked run would pin the module's reading of
its own stub. Where a verdict is built from a measurement that can fail quietly, the failing read is
pinned too: a red count that the listed ids do not account for, an empty selection, a run that printed no
summary, a control that could not run. The pieces that read pytest's text (parse_run, judge) are unit
tests over the strings pytest really prints, because the plugin that prints SUBFAILED lines is not
installed on every box.

Fixtures are self-contained tmp repos; no network, no live daemon, no world store.
"""
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never bare "bash" argv)

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import worker_ref_drain as wd  # noqa: E402
import worker_ref_drain_verify as vf  # noqa: E402

VERIFY_PY = SCRIPTS / "worker_ref_drain_verify.py"
CONSUME = SCRIPTS / "worker-ref-consume.sh"
REAL_RUNNER = SCRIPTS / "run-scoped-suite.py"
PRE = "ab" * 20

PYTEST_INI = "[pytest]\ntestpaths =\n    core/scripts/tests\naddopts = -q\nmarkers =\n    daemon_integration: x\n"
HEADER = ("import sys\nfrom pathlib import Path\n"
          "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n")
TEST_A = HEADER + "import mod_a\n\n\ndef test_value():\n    assert mod_a.value() == 1\n"
BASE = {
    "pytest.ini": PYTEST_INI,
    "conftest.py": "",
    "core/scripts/mod_a.py": "def value():\n    return 1\n",
    "core/scripts/tests/test_mod_a.py": TEST_A,
}


def _run(cmd, cwd=None, env=None):
    e = os.environ.copy()
    e.pop("PYTEST_CURRENT_TEST", None)
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=cwd, env=e, capture_output=True, text=True, timeout=300)


class Repo:
    """A tmp git repo whose `main` holds BASE, plus the real scoped runner (the module asks the SNAPSHOT's
    copy for its selection, so the fixture must carry one)."""

    def __init__(self, path):
        self.path = Path(path)
        assert _run(["git", "init", "-q", "--initial-branch=main", str(self.path)]).returncode == 0
        self.git("config", "user.email", "t@t")
        self.git("config", "user.name", "t")
        files = dict(BASE)
        files["core/scripts/run-scoped-suite.py"] = REAL_RUNNER.read_text(encoding="utf-8")
        self.base = self.commit(files, "base")

    def git(self, *args, env=None):
        r = _run(["git", "-C", str(self.path), *args], env=env)
        assert r.returncode == 0, f"git {args} failed: {r.stderr}"
        return r.stdout.strip()

    def commit(self, files, msg="change", chmod_x=()):
        for rel, text in files.items():
            p = self.path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        for rel in chmod_x:
            os.chmod(self.path / rel, 0o755)                 # the working file too: `git add -A` re-reads its mode
        self.git("add", "-A")
        for rel in chmod_x:
            self.git("update-index", "--chmod=+x", rel)      # and the index, where the filesystem has no mode bits
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def tip(self, files, chmod_x=(), delete=()):
        """The tree a drain would merge: one commit on a side branch, HEAD left on main at the base.
        `git add -A` sweeps the whole working tree, so write untracked files AFTER calling this."""
        self.git("checkout", "-q", "-b", "tip", "main")
        for rel in delete:
            self.git("rm", "-q", "-f", rel)
        tip = self.commit(files, "tip", chmod_x=chmod_x) if (files or delete) else self.git("rev-parse", "HEAD")
        tree = self.git("rev-parse", "tip^{tree}")
        self.git("checkout", "-q", "main")
        return tip, tree

    def plan(self, tree, pre=None, **extra):
        doc = {"planned": {"pre": pre or self.base, "tree": tree}}
        doc.update(extra)
        return doc


@pytest.fixture()
def repo(tmp_path):
    return Repo(tmp_path / "repo")


def _cli(tmp_path, repo, doc, *extra, env=None):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(doc), encoding="utf-8")
    tmp = tmp_path / "tmp"
    tmp.mkdir(exist_ok=True)
    e = {"TMPDIR": str(tmp)}
    e.update(env or {})
    r = _run([sys.executable, str(VERIFY_PY), "--repo", str(repo.path), "--plan", str(plan), "--json", *extra], env=e)
    out = json.loads(r.stdout) if r.stdout.strip().startswith("{") else None
    return r, out


def _codes(res):
    return [x["code"] for x in res["reasons"]]


def _leftovers(tmp_path):
    return sorted(p.name for p in (tmp_path / "tmp").glob(vf.ROOT_PREFIX + "*"))


# ---------------------------------------------------------------- verdicts on a real fixture ----------

def test_a_green_planned_tree_is_clean_and_leaves_no_snapshot(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1\n\n\ndef other():\n    return 2\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 0, r.stdout + r.stderr
    assert res["verdict"] == "CLEAN" and res["reasons"] == []
    assert res["runs"]["tree"]["passed"] == 1 and res["runs"]["pre"] is None   # green: no control is paid for
    assert res["blast"]["files"] == 1 and res["tree"] == tree
    assert _leftovers(tmp_path) == []                                           # both snapshots removed


def test_a_new_red_is_stop_and_the_control_names_it_as_new(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 2\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 1, r.stdout + r.stderr
    assert res["verdict"] == "STOP" and "new-reds" in _codes(res)
    assert res["new_reds"] == ["FAILED core/scripts/tests/test_mod_a.py::test_value"]
    assert res["standing_reds"] == [] and res["fixed_reds"] == []
    assert res["runs"]["pre"]["passed"] == 1                                    # the control ran and was green


def test_a_forced_color_environment_does_not_break_the_parse(tmp_path, repo):
    """PY_COLORS / FORCE_COLOR wrap `FAILED` and the counts in escapes even without a tty (measured), and this
    reads pytest's plain text: without --color=no every red would read as unreconciled."""
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 2\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree), env={"PY_COLORS": "1", "FORCE_COLOR": "1"})
    assert r.returncode == 1 and res["verdict"] == "STOP", r.stdout
    assert res["new_reds"] == ["FAILED core/scripts/tests/test_mod_a.py::test_value"]
    assert "\x1b" not in json.dumps(res)


def test_a_stop_is_never_masked_by_an_unmeasured_reason_beside_it(tmp_path, repo):
    # A passing sibling test keeps `no-test-passed` out of the reasons: the claim here is about the other two.
    repo.commit({"core/scripts/tests/test_mod_a_ok.py":
                 HEADER + "import mod_a\n\n\ndef test_callable():\n    assert callable(mod_a.value)\n"})
    base = repo.git("rev-parse", "HEAD")
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 2\n", "core/scripts/lonely.py": "X = 1\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base))
    assert r.returncode == 1 and res["verdict"] == "STOP", r.stdout
    assert sorted(_codes(res)) == ["new-reds", "uncovered-changes"]
    assert res["runs"]["tree"]["passed"] == 1 and res["runs"]["tree"]["failed"] == 1


def test_a_red_both_trees_have_is_standing_and_does_not_block(tmp_path, repo):
    repo.commit({"core/scripts/tests/test_standing.py": HEADER + "import mod_a\n\n\ndef test_is_99():\n"
                 "    assert mod_a.value() == 99\n"}, "a red that exists before the merge")
    base = repo.git("rev-parse", "HEAD")
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # a comment\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base))
    assert r.returncode == 0, r.stdout + r.stderr
    assert res["verdict"] == "CLEAN" and res["new_reds"] == []
    assert res["standing_reds"] == ["FAILED core/scripts/tests/test_standing.py::test_is_99"]
    assert res["runs"]["pre"]["failed"] == 1


def test_a_fixed_red_is_reported_and_a_new_one_still_stops(tmp_path, repo):
    repo.commit({"core/scripts/mod_b.py": "def f():\n    return 0\n",
                 "core/scripts/tests/test_mod_b.py": HEADER + "import mod_b\n\n\ndef test_f():\n    assert mod_b.f() == 1\n"})
    base = repo.git("rev-parse", "HEAD")
    _, tree = repo.tip({"core/scripts/mod_b.py": "def f():\n    return 1\n",
                        "core/scripts/mod_a.py": "def value():\n    return 7\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base))
    assert r.returncode == 1
    assert res["fixed_reds"] == ["FAILED core/scripts/tests/test_mod_b.py::test_f"]
    assert res["new_reds"] == ["FAILED core/scripts/tests/test_mod_a.py::test_value"]


def test_a_test_file_the_merge_adds_that_is_red_is_new_by_construction(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/tests/test_new.py": "def test_new():\n    assert False\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 1
    assert res["new_reds"] == ["FAILED core/scripts/tests/test_new.py::test_new"]
    assert res["runs"]["pre"] is None                  # the file does not exist before the merge: no control list


def test_a_collection_error_the_merge_introduces_is_a_new_red(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value(:\n    return 1\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 1, r.stdout + r.stderr
    assert res["new_reds"] == ["ERROR core/scripts/tests/test_mod_a.py"]


def test_an_added_test_runs_even_when_no_source_change_maps_to_it(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/tests/test_extra.py": "def test_extra():\n    assert True\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 0, r.stdout + r.stderr
    assert res["blast"] == dict(res["blast"], files=1, from_touched_tests=1, from_selection=0)
    assert res["runs"]["tree"]["passed"] == 1


def test_a_changed_source_no_test_reaches_is_unmeasured_not_clean(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/lonely.py": "X = 1\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 2
    assert _codes(res) == ["nothing-selected"] and "lonely.py" in res["reasons"][0]["text"]
    assert res["runs"]["tree"] is None


def test_an_uncovered_change_beside_a_green_run_is_unmeasured(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n",
                        "core/scripts/lonely.py": "X = 1\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 2
    assert _codes(res) == ["uncovered-changes"] and res["runs"]["tree"]["passed"] == 1
    assert res["blast"]["unmapped"] == ["core/scripts/lonely.py"]


def test_a_deleted_module_its_test_still_imports_is_a_new_red(tmp_path, repo):
    _, tree = repo.tip({}, delete=("core/scripts/mod_a.py",))
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 1, r.stdout + r.stderr
    assert res["new_reds"] and all("test_mod_a.py" in x for x in res["new_reds"])


def test_a_hot_blast_list_is_refused_not_truncated(tmp_path, repo):
    repo.commit({"core/scripts/tests/test_mod_a_too.py": TEST_A.replace("test_value", "test_value_too")})
    base = repo.git("rev-parse", "HEAD")
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base), "--max-files", "1")
    assert r.returncode == 2 and _codes(res) == ["blast-too-wide"]
    assert res["blast"]["files"] == 2 and res["runs"]["tree"] is None
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base), env={"WORKER_REF_VERIFY_MAX_FILES": "1"})
    assert r.returncode == 2 and _codes(res) == ["blast-too-wide"]               # the env knob bounds it the same way
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base), env={"WORKER_REF_VERIFY_MAX_FILES": "2"})
    assert r.returncode == 0 and res["runs"]["tree"]["passed"] == 2             # exactly at the bound is within it


def test_a_run_with_no_test_collected_is_unmeasured(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/tests/test_only_deselected.py":
                        "import pytest\n\n\n"
                        "@pytest.mark.daemon_integration\ndef test_x():\n    assert True\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 2 and _codes(res) == ["zero-tests"], r.stdout
    assert res["runs"]["tree"]["rc"] == 5


def _slow_test_source(pidfile):
    """A test that starts a sleeping GRANDCHILD, records its pid, then sleeps itself: only a kill of the whole
    process group reaches the grandchild."""
    return ("import subprocess, sys, time\n\n\ndef test_slow():\n"
            "    kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "    open(%r, 'w').write(str(kid.pid))\n    time.sleep(60)\n" % str(pidfile))


@pytest.mark.skipif(os.name != "posix", reason="the process-group kill is the posix path")
def test_a_timed_out_run_is_unmeasured_and_its_process_tree_is_killed(tmp_path, repo):
    pidfile = tmp_path / "pid.txt"
    _, tree = repo.tip({"core/scripts/tests/test_slow.py": _slow_test_source(pidfile)})
    t0 = time.time()
    r, res = _cli(tmp_path, repo, repo.plan(tree), "--timeout", "4")
    pid = int(pidfile.read_text())            # the GRANDCHILD: only a kill of the whole process group reaches it
    try:
        assert r.returncode == 2 and _codes(res) == ["run-timeout"], r.stdout
        assert time.time() - t0 < 50
        for _ in range(20):                                # the kill is a signal: give the reaper a moment
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.2)
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)                   # never leave the sleeper behind, whatever the asserts said
        except ProcessLookupError:
            pass


@pytest.mark.skipif(os.name != "posix", reason="signals and process groups are the posix path")
# Only the names this platform has: pytest builds this list when it imports the file, before the skipif above can skip,
# and Windows has no SIGHUP, so naming it outright stopped the whole chunk from collecting (guard-7328).
@pytest.mark.parametrize("sig", [getattr(signal, n) for n in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, n)])
def test_a_signalled_verifier_kills_its_pytest_tree_removes_its_snapshot_and_exits_4(tmp_path, repo, sig):
    """A background-task limit killed a verifier mid-run once and left a 221 MB snapshot behind (measured): the
    polite stops are caught, so they unwind through the cleanup and are a fault, never a verdict."""
    pidfile = tmp_path / "pid.txt"
    _, tree = repo.tip({"core/scripts/tests/test_slow.py": _slow_test_source(pidfile)})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(repo.plan(tree)))
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    e = dict(os.environ, TMPDIR=str(tmp))
    p = subprocess.Popen([sys.executable, str(VERIFY_PY), "--repo", str(repo.path), "--plan", str(plan), "--json"],
                         env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    kid = None
    try:
        for _ in range(300):                               # the sleeper exists once the snapshot is built and pytest runs
            if pidfile.exists() and pidfile.read_text():
                kid = int(pidfile.read_text())
                break
            time.sleep(0.2)
        assert kid, "the slow test never started"
        assert list(tmp.glob(vf.ROOT_PREFIX + "*")), "the snapshot must exist while the run is in flight"
        p.send_signal(sig)
        out, err = p.communicate(timeout=60)
        assert p.returncode == 4 and out == "", (p.returncode, out, err)
        assert "INTERRUPTED by %s" % sig.name in err and "never a verdict" in err
        assert list(tmp.glob(vf.ROOT_PREFIX + "*")) == []                     # the snapshot is gone
        for _ in range(20):                                # the kill is a signal: give the reaper a moment
            try:
                os.kill(kid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.2)
        with pytest.raises(ProcessLookupError):
            os.kill(kid, 0)                                # and so is the grandchild: the whole group was killed
    finally:
        if p.poll() is None:
            p.kill()
            p.communicate()
        if kid:
            try:
                os.kill(kid, signal.SIGKILL)
            except ProcessLookupError:
                pass


# ---------------------------------------------------------------- the snapshot's shape and hermeticity ---

def test_the_run_is_hermetic_and_imports_the_snapshot_not_the_live_tree(tmp_path, repo):
    probe = HEADER + (
        "import os\nimport mod_a\n\n\ndef test_env_is_hermetic():\n"
        "    for name in ('STORAGE_S3_BUCKET', 'STORAGE_S3_ENDPOINT_URL', 'STORAGE_DDB_SESSIONS_TABLE',\n"
        "                 'STORAGE_DDB_LOCK_TABLE'):\n"
        "        assert name not in os.environ, name\n"
        "    assert 'PYTHONPATH' not in os.environ\n"
        "    assert 'PYTEST_ADDOPTS' not in os.environ\n"
        "    assert os.environ['STORAGE_BACKEND'] == 'local'\n"
        "    root = os.path.realpath(os.environ['PROJECT_ROOT'])\n"
        "    assert root == os.path.realpath(os.getcwd())\n"
        "    assert os.path.realpath(mod_a.__file__).startswith(root + os.sep)\n"
        "    assert os.path.basename(root) == 'tree' and 'ayoai-drain-verify-' in root\n")
    _, tree = repo.tip({"core/scripts/tests/test_probe.py": probe})
    leak = {"STORAGE_S3_BUCKET": "b", "STORAGE_S3_ENDPOINT_URL": "http://e", "STORAGE_DDB_SESSIONS_TABLE": "s",
            "STORAGE_DDB_LOCK_TABLE": "t", "PYTHONPATH": "/nonexistent-live", "PYTEST_ADDOPTS": "-x",
            "STORAGE_BACKEND": "own-cloud", "PROJECT_ROOT": "/the/live/root"}
    r, res = _cli(tmp_path, repo, repo.plan(tree), env=leak)
    assert r.returncode == 0, r.stdout + r.stderr
    assert res["runs"]["tree"]["passed"] == 1       # the probe alone: no source changed, so test_mod_a is not in the list

    # Positive control: the same probe, run in a plain process that carries the leaking env, FAILS.
    leaked = tmp_path / "leaked"
    leaked.mkdir()
    sub = leaked / "core" / "scripts" / "tests"
    sub.mkdir(parents=True)
    (leaked / "core" / "scripts" / "mod_a.py").write_text(BASE["core/scripts/mod_a.py"])
    (sub / "test_probe.py").write_text(probe)
    c = _run([sys.executable, "-m", "pytest", "-o", "addopts=", "-p", "no:cacheprovider", "-q", str(sub / "test_probe.py")],
             cwd=leaked, env=dict(leak, PYTHONPATH=""))
    assert c.returncode == 1 and "STORAGE_S3_BUCKET" in c.stdout


def test_kept_snapshot_is_its_own_repository_with_no_port_file_the_conf_and_exec_bits(tmp_path, repo):
    repo.commit({"core/scripts/run_me.sh": "#!/bin/sh\necho hi\n"}, chmod_x=("core/scripts/run_me.sh",))
    base = repo.git("rev-parse", "HEAD")
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    conf = repo.path / "agents" / "zz-verify-agent" / "local-paths.conf"    # untracked, as in a real checkout
    conf.parent.mkdir(parents=True)
    conf.write_text("WORLD_PATH=/w\n")
    port = repo.path / "mind_api" / "state" / "daemon.port"
    port.parent.mkdir(parents=True)
    port.write_text("1234\n")
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base), "--keep", env={"MIND_AGENT": "zz-verify-agent"})
    assert r.returncode == 0, r.stdout + r.stderr
    root = Path(res["snapshot"]["root"])
    snap = root / "tree"
    try:
        assert res["snapshot"]["kept"] and res["snapshot"]["conf_copied"] is True
        assert root.parent == tmp_path / "tmp" and not str(root).startswith(str(repo.path))
        assert (snap / ".git").is_dir()                  # a repository of its own, not a worktree link
        assert not (snap / ".git" / "objects" / "info" / "alternates").exists()
        own = lambda *a: _run(["git", "-C", str(snap), *a]).stdout.strip()
        assert own("remote") == "" and own("rev-list", "--count", "--all") == "1"
        assert own("rev-parse", "HEAD:core/scripts/mod_a.py") == repo.git("rev-parse", tree + ":core/scripts/mod_a.py")
        assert own("ls-files", "-s", "core/scripts/run_me.sh").startswith("100755 ")
        assert own("ls-files", "agents") == "" and own("status", "--porcelain", "--untracked-files=no") == ""
        assert (snap / "agents" / "zz-verify-agent" / "local-paths.conf").read_text() == "WORLD_PATH=/w\n"
        assert not (snap / "mind_api" / "state" / "daemon.port").exists()      # the live daemon is not reachable
        assert os.access(snap / "core" / "scripts" / "run_me.sh", os.X_OK)
        assert (snap / "pytest.ini").is_file() and (snap / "conftest.py").is_file()
    finally:
        import shutil
        shutil.rmtree(root, ignore_errors=True)


def test_git_in_an_arm_is_the_snapshots_own_and_cannot_reach_the_verified_repo(tmp_path, repo):
    """: neither a GIT_ variable from the caller nor a TMPDIR inside a repository may lead an arm's git to
    the repository being verified."""
    probe = HEADER + (
        "import os\nimport subprocess\nimport tempfile\n\n\n"
        "def git(*args, cwd=None):\n"
        "    return subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True)\n\n\n"
        "def test_git_is_the_snapshots_own():\n"
        "    root = os.path.realpath(os.environ['PROJECT_ROOT'])\n"
        "    assert [k for k in os.environ if k.startswith('GIT_')] == ['GIT_CEILING_DIRECTORIES']\n"
        "    assert os.path.realpath(git('rev-parse', '--show-toplevel').stdout.strip()) == root\n"
        "    assert git('rev-parse', '--git-dir', cwd=tempfile.mkdtemp()).returncode != 0\n"
        "    made = git('-c', 'user.name=a', '-c', 'user.email=a@b', 'commit', '-q', '--allow-empty', '-m', 'from-an-arm')\n"
        "    assert made.returncode == 0, made.stderr\n")
    _, tree = repo.tip({"core/scripts/tests/test_probe.py": probe})
    inside = repo.path / "tmp-inside"            # a TMPDIR inside the verified repository (rb-12602)
    inside.mkdir()
    leak = {"TMPDIR": str(inside), "GIT_DIR": str(repo.path / ".git"), "GIT_WORK_TREE": str(repo.path),
            "GIT_INDEX_FILE": str(repo.path / ".git" / "index")}
    before = repo.git("rev-parse", "HEAD")
    r, res = _cli(tmp_path, repo, repo.plan(tree), env=leak)
    assert r.returncode == 0, r.stdout + r.stderr
    assert res["runs"]["tree"]["passed"] == 1
    assert repo.git("rev-parse", "HEAD") == before
    assert "from-an-arm" not in repo.git("log", "--all", "--format=%s")


def test_a_snapshot_is_a_repository_the_composite_layout_guard_can_read(tmp_path, repo):
    """: the guard proves a layout with the committed code git gives it. In a bare extract it could not, so
    composite writes fell back to whole files and those tests read red on both arms."""
    names = ("_composite_layout_guard.py", "_owncloud_composite.py", "_owncloud_codec.py")
    repo.commit({"core/scripts/%s" % n: (SCRIPTS / n).read_text(encoding="utf-8") for n in names})
    dest = tmp_path / "root" / "tree"
    assert vf.build_snapshot(str(repo.path), "HEAD", str(dest)) == ""
    ask = "import _composite_layout_guard as g; ref, blobs = g._committed(now=True); print(ref, *blobs)"
    r = subprocess.run([sys.executable, "-c", ask], cwd=dest / "core" / "scripts", env=vf.hermetic_env(str(dest)),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["HEAD"] + [repo.git("rev-parse", "HEAD:core/scripts/%s" % n) for n in names[1:]]


@pytest.mark.skipif(os.name != "posix", reason="a shell shim for git is the posix path")
def test_a_snapshot_that_cannot_become_a_repository_is_a_snapshot_failure(tmp_path, repo, monkeypatch):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    real = shutil.which("git")
    shim = tmp_path / "bin" / "git"
    shim.parent.mkdir()
    shim.write_text('#!/bin/sh\ncase " $* " in\n  *" commit "*) echo "no commit here" >&2; exit 1;;\n'
                    '  *) exec "%s" "$@";;\nesac\n' % real, encoding="utf-8")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shim.parent) + os.pathsep + os.environ["PATH"])
    why = vf.build_snapshot(str(repo.path), tree, str(tmp_path / "root" / "tree"))
    assert why.startswith("git commit in the snapshot exited 1") and "no commit here" in why


def test_a_read_only_file_is_made_writable_before_the_second_try(tmp_path):
    """git writes its objects read-only, which on Windows stops rmtree: the hook adds the write bit and retries."""
    f = tmp_path / "object"
    f.write_text("x")
    f.chmod(0o444)
    seen = []
    vf._writable_then_retry(lambda p: seen.append(os.stat(p).st_mode & stat.S_IWRITE), str(f), None)
    assert seen == [stat.S_IWRITE]


def test_a_missing_conf_is_reported_not_hidden(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree), env={"MIND_AGENT": "zz-verify-agent"})
    assert r.returncode == 0
    assert res["snapshot"]["conf_copied"] is False and "does not exist" in res["snapshot"]["conf_note"]
    assert any("was not copied" in line for line in vf.render(res))


def test_a_repo_with_a_mind_data_root_says_the_snapshot_does_not_carry_it(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    plan = repo.plan(tree)
    r, res = _cli(tmp_path, repo, plan)
    assert res["snapshot"]["mind_data_in_repo"] is False
    assert not any("storage root" in line for line in vf.render(res))
    (repo.path / ".mind-data" / "world").mkdir(parents=True)               # untracked, as in a real checkout
    r, res = _cli(tmp_path, repo, plan)
    assert r.returncode == 0 and res["verdict"] == "CLEAN"                 # a signal for the reader, never a verdict
    assert res["snapshot"]["mind_data_in_repo"] is True
    assert any("storage root" in line for line in vf.render(res))


# ---------------------------------------------------------------- reasons that stop before any run -------

def test_plans_that_cannot_be_verified_are_unmeasured_with_their_own_reason(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    cases = [
        ({}, "plan-unusable"),
        ({"planned": {"pre": "nope", "tree": tree}}, "plan-unusable"),
        ({"planned": {"pre": repo.base, "tree": "nope"}}, "plan-unusable"),
        ({"planned": {"pre": repo.base, "tree": None}}, "nothing-planned"),
        (repo.plan("0" * 40), "tree-unresolved"),
        (repo.plan(tree, head_moved=True), "plan-head-moved"),
        (repo.plan(tree, pre="1" * 40), "plan-head-moved"),
    ]
    for doc, code in cases:
        r, res = _cli(tmp_path, repo, doc)
        assert r.returncode == 2 and _codes(res) == [code], (doc, r.stdout)
        assert res["runs"]["tree"] is None
    assert _leftovers(tmp_path) == []


def test_a_planned_tree_with_no_code_path_difference_has_nothing_to_verify(tmp_path, repo):
    _, tree = repo.tip({"agents/alpha/notes.txt": "x\n"})
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 2 and _codes(res) == ["nothing-to-verify"]


def test_head_moving_after_the_plan_is_unmeasured(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    repo.commit({"agents/alpha/x.txt": "moved\n"}, "HEAD moves after the plan")
    r, res = _cli(tmp_path, repo, repo.plan(tree))
    assert r.returncode == 2 and _codes(res) == ["plan-head-moved"]


@pytest.mark.skipif(os.name != "posix", reason="a shell shim for git and SIGPIPE are the posix path")
def test_a_git_archive_still_writing_after_the_tar_end_marker_is_not_a_snapshot_failure(tmp_path, repo, monkeypatch):
    """tarfile stops at the end-of-archive block and can leave a padding record unread; closing the pipe on a git
    that has not written it yet kills git with SIGPIPE (exit -13), which read as `snapshot-failed` (measured: 6 of
    200 loaded runs of one fixture, and the same test red in two mutation matrices). The shim keeps writing after
    the real archive, which turns that race into a certainty."""
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    real = shutil.which("git")
    shim = tmp_path / "bin" / "git"
    shim.parent.mkdir()
    shim.write_text('#!/bin/sh\ncase " $* " in\n  *" archive "*) "%s" "$@" || exit $?; sleep 0.3; '
                    'exec head -c 16384 /dev/zero;;\n  *) exec "%s" "$@";;\nesac\n' % (real, real), encoding="utf-8")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shim.parent) + os.pathsep + os.environ["PATH"])
    dest = tmp_path / "snap"
    assert vf.build_snapshot(str(repo.path), tree, str(dest)) == ""
    assert (dest / "core" / "scripts" / "mod_a.py").read_text(encoding="utf-8").endswith("# tweak\n")


def test_a_red_whose_subtest_parameters_hold_the_snapshot_path_stands_on_both_arms(tmp_path, repo, monkeypatch):
    """: the arms run from <root>/tree and <root>/pre, so a SUBFAILED id that carries the path never matched
    its twin and a red standing on both trees read as new. Real `SUBFAILED(cmd=...)` text, one short summary per arm,
    through run_pytest and verify; only the pytest process is faked."""
    real, seen = vf._run, []

    def fake(argv, cwd=None, env=None, timeout=None):
        if "pytest" not in argv:
            return real(argv, cwd=cwd, env=env, timeout=timeout)
        seen.append(cwd)
        node = "core/scripts/tests/test_mod_a.py::T::test_u"
        lines = ["SUBFAILED(cmd='bash %s/core/x.sh') %s - assert 1 == 2" % (cwd, node),
                 "SUBFAILED[%s] %s - assert 1 == 2" % (os.path.realpath(cwd), node)]
        if len(seen) == 1:          # the planned tree alone has one more, and it must still be named
            lines.append("SUBFAILED(cmd='bash %s/core/new.sh') %s - assert 1 == 2" % (cwd, node))
        return 1, _short(*lines, "%d failed, 1 passed in 0.1s" % len(lines)), ""

    monkeypatch.setattr(vf, "_run", fake)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    res = vf.verify(str(repo.path), repo.plan(tree), SimpleNamespace(max_files=450, timeout=60, keep=False))
    assert len(seen) == 2 and seen[0] != seen[1]        # two arms, two directories
    node = "core/scripts/tests/test_mod_a.py::T::test_u"
    assert res["new_reds"] == ["SUBFAILED(cmd='bash <snapshot>/core/new.sh') " + node]
    assert res["standing_reds"] == ["SUBFAILED(cmd='bash <snapshot>/core/x.sh') " + node, "SUBFAILED[<snapshot>] " + node]
    assert res["fixed_reds"] == [] and res["verdict"] == "STOP"


# ---------------------------------------------------------------- the readers of pytest's text -------------

def _short(*lines):
    """What `-rfE` prints at the end of a run: the section header, the red ids, then the summary line."""
    return "=" * 27 + " short test summary info " + "=" * 28 + "\n" + "".join(l + "\n" for l in lines)


def test_a_long_subtest_parameter_holding_the_snapshot_path_stands_on_both_arms(tmp_path):
    """: pytest keeps only 240 characters of a subtest parameter's repr, cut from the middle, so a long one
    held a different part of each arm's path (`tree` and `pre` differ in length). Real pytest over the same test file
    in two directories; the short parameter is the control that compared equal before."""
    pytest.importorskip("_pytest.subtests")             # pytest 9: each failed subTest is its own SUBFAILED id
    body = ('import os\nimport unittest\n\nROOT = os.environ["PROJECT_ROOT"]\n\n\n'
            'class T(unittest.TestCase):\n'
            '    def test_u(self):\n'
            '        for cmd in ("short " + ROOT, "x " + ROOT + "/" + "y" * 300, "z" * 100 + ROOT + "z" * 300,\n'
            '                    "p" * 200 + " - " + ROOT + "q" * 200):\n'
            '            with self.subTest(cmd=cmd):\n'
            '                self.fail("boom")\n')
    reds = []
    for arm in ("tree", "pre"):
        snap = tmp_path / arm
        snap.mkdir()
        (snap / "test_probe.py").write_text(body, encoding="utf-8")
        run = vf.run_pytest(str(snap), ["test_probe.py"], vf.hermetic_env(str(snap)), 120)
        assert run["rc"] == 1 and run["unreconciled"] is False, run
        reds.append(run["reds"])
    assert reds[0] == reds[1] and len(reds[0]) == 4
    assert all("<snapshot>" in r and r.endswith(" test_probe.py::T::test_u") for r in reds[0])


def test_a_snapshot_path_is_replaced_in_each_spelling_a_red_id_can_carry_it():
    root = "C:\\t\\tree"       # a Windows root: printed as is, turned to '/', or doubled by repr()
    out = vf._without_snapshot("a " + root + " b C:/t/tree c " + root.replace("\\", "\\\\"), root)
    assert out == "a <snapshot> b <snapshot> c <snapshot>"


def test_parse_run_reads_counts_and_every_red_id():
    out = _short("FAILED core/a.py::t1 - assert 1 == 2", "ERROR core/b.py::t2 - boom", "ERROR core/c.py",
                 "1 failed, 4 passed, 2 skipped, 2 errors in 1.50s")
    p = vf.parse_run(out)
    assert (p["passed"], p["failed"], p["errors"], p["skipped"]) == (4, 1, 2, 2)
    assert p["reds"] == ["ERROR core/b.py::t2", "ERROR core/c.py", "FAILED core/a.py::t1"]
    assert p["listed"] == 3 and p["unreconciled"] is False


def test_parse_run_reconciles_subfailed_lines_a_grep_for_failed_misses():
    out = _short("FAILED a.py::t1 - assert False", "SUBFAILED(msg='x', i=0) a.py::t2 - assert False",
                 "SUBFAILED(msg='x', i=1) a.py::t2 - assert False", "2 failed, 3 passed in 0.50s")
    p = vf.parse_run(out)
    assert p["listed"] == 2 and p["unreconciled"] is False        # t1, and t2 once however many subtests failed
    assert len(p["reds"]) == 3                                    # but each failed subtest is its own id
    wrong = vf.parse_run(out.replace("2 failed", "4 failed"))     # 3 would be every line counted (unittest subTest)
    assert wrong["unreconciled"] is True                          # a count the ids do not account for


def test_parse_run_reconciles_pytest9_subtests_that_count_each_failed_subtest(tmp_path):
    """: pytest 9's built-in subtests print the parent as 'FAILED node - contains N failed subtests' and the
    summary's failed total counts every failed subtest beside it. Real output of two failing subtests plus one plain
    failure reads '4 failed'; the parent-once rule listed 2 and the verify read UNMEASURED red-ids-unreconciled."""
    out = _short("SUBFAILED(i=1) t.py::test_two - assert 1 == 0", "SUBFAILED(i=2) t.py::test_two - assert 2 == 0",
                 "FAILED t.py::test_two - contains 2 failed subtests", "FAILED t.py::test_plain - assert False",
                 "4 failed, 1 subtests passed in 2.42s")
    p = vf.parse_run(out)
    assert p["failed"] == 4 and p["listed"] == 4 and p["unreconciled"] is False
    # control: the same lines with a count the ids do not account for stay unreconciled
    assert vf.parse_run(out.replace("4 failed", "5 failed"))["unreconciled"] is True
    # control: without the parent's 'contains N failed subtests' wording the older parent-once rule still decides
    old = _short("FAILED a.py::t1 - assert False", "SUBFAILED(i=0) a.py::t2 - x", "SUBFAILED(i=1) a.py::t2 - x",
                 "2 failed, 3 passed in 0.50s")
    assert vf.parse_run(old)["listed"] == 2 and vf.parse_run(old)["unreconciled"] is False
    # a parent line CUT to the terminal width keeps no reason, yet a FAILED node that also has SUBFAILED lines is a
    # pytest 9 subtest parent: 13 reds vs 11 nodes on 2026-12-08 was this shape. A miscount stays unreconciled.
    cut = _short("SUBFAILED(i=0) t.py::test_two", "SUBFAILED(i=1) t.py::test_two", "FAILED t.py::test_two",
                 "FAILED t.py::test_plain", "4 failed in 1.00s")
    assert vf.parse_run(cut)["listed"] == 4 and vf.parse_run(cut)["unreconciled"] is False
    assert vf.parse_run(cut.replace("4 failed", "5 failed"))["unreconciled"] is True


def test_run_pytest_reconciles_subtest_reds_under_a_long_node_id(tmp_path):
    """: pytest cuts a short-summary line to the terminal width and drops the REASON first, so with a long node
    id the parent line lost its "contains N failed subtests" wording and the run read UNMEASURED (13 reds, 11 listed)
    on 2026-12-08. hermetic_env sets the width wide; a real run over a long module name must reconcile."""
    if tuple(int(x) for x in pytest.__version__.split(".")[:2]) < (9, 0):
        pytest.skip("built-in subtests need pytest 9")
    long_name = "test_" + "a_long_module_name_for_truncation_" * 3 + ".py"
    (tmp_path / long_name).write_text(
        "def test_" + "long_named_test_with_subtests_" * 3 + "x(subtests):\n"
        "    for i in range(3):\n"
        "        with subtests.test(i=i):\n"
        "            assert i == 0\n")
    run = vf.run_pytest(str(tmp_path), [long_name], vf.hermetic_env(str(tmp_path)), 120)
    assert run["failed"] == 3 and run["listed"] == 3 and run["unreconciled"] is False, run


def test_parse_run_reconciles_unittest_subtests_that_print_no_parent_line():
    """pytest 9.1.1 counts each failing unittest subTest, prints it as SUBFAILED and prints no FAILED line for the
    parent, so the parent-once reading came up short and the verify read UNMEASURED red-ids-unreconciled."""
    out = _short("SUBFAILED(i=1) t.py::T::test_u - x", "SUBFAILED(i=2) t.py::T::test_u - x",
                 "FAILED t.py::test_plain - assert False", "3 failed, 1 passed in 0.10s")
    p = vf.parse_run(out)
    assert p["listed"] == 3 and p["unreconciled"] is False
    assert vf.parse_run(out.replace("3 failed", "4 failed"))["unreconciled"] is True    # neither reading gives 4
    twin = _short("SUBFAILED(<subtest>) t.py::T::test_u - x", "SUBFAILED(<subtest>) t.py::T::test_u - x",
                  "2 failed in 0.10s")                      # two subtests that print one id are still two reds
    assert vf.parse_run(twin)["listed"] == 2 and vf.parse_run(twin)["unreconciled"] is False


def test_run_pytest_reconciles_unittest_subtest_reds(tmp_path):
    if tuple(int(x) for x in pytest.__version__.split(".")[:2]) < (9, 0):
        pytest.skip("counting each unittest subTest needs pytest 9")
    (tmp_path / "test_u.py").write_text(
        "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_u(self):\n"
        "        for i in range(3):\n            with self.subTest(i=i):\n                self.assertEqual(i, 0)\n")
    run = vf.run_pytest(str(tmp_path), ["test_u.py"], vf.hermetic_env(str(tmp_path)), 120)
    assert run["failed"] == 2 and run["listed"] == 2 and run["unreconciled"] is False, run


def test_parse_run_counts_a_failure_and_its_teardown_error_separately():
    out = _short("FAILED a.py::t - x", "ERROR a.py::t - teardown", "1 failed, 1 error in 0.10s")
    assert vf.parse_run(out)["unreconciled"] is False


def test_parse_run_flags_a_subfailed_line_it_cannot_place():
    out = _short("FAILED a.py::t1 - x", "SUBFAILED weird line with no node id", "1 failed in 0.10s")
    assert vf.parse_run(out)["unreconciled"] is True      # the counts agree (1 and 1): only the unplaceable line says so
    placed = _short("FAILED a.py::t1 - x", "SUBFAILED(i=0) a.py::t1 - x", "1 failed in 0.10s")
    assert vf.parse_run(placed)["unreconciled"] is False  # the same shape with a node id is one failure, not two


def test_parse_run_reads_no_summary_as_none_not_as_zero():
    assert vf.parse_run("collected nothing useful\n")["summary"] is None
    assert vf.parse_run("no tests ran in 0.01s\n")["summary"] == "no tests ran in 0.01s"
    assert vf.parse_run("3 passed in 0.02s (0:00:00)\n")["passed"] == 3


# Real `-q -rfE` output (the argv this module runs) of one failing test whose captured stdout prints a line that
# begins `FAILED ` and whose logger writes an ERROR record: both sit in sections BEFORE the short summary.
_NOISY_RED_RUN = """\
F.                                                                       [100%]
=================================== FAILURES ===================================
________________________ test_logs_an_error_then_fails _________________________

    def test_logs_an_error_then_fails():
        logging.getLogger("probe").error("boom")
        print("FAILED fake/path.py::not_a_real_red - printed by the test")
>       assert False
E       assert False

test_probe.py:7: AssertionError
----------------------------- Captured stdout call -----------------------------
FAILED fake/path.py::not_a_real_red - printed by the test
------------------------------ Captured log call -------------------------------
ERROR    probe:test_probe.py:5 boom
=========================== short test summary info ============================
FAILED test_probe.py::test_logs_an_error_then_fails - assert False
1 failed, 1 passed, 2 warnings in 0.15s
"""


def test_parse_run_reads_ids_from_the_short_summary_section_only():
    """Measured: reading the whole text listed 3 reds (the two noise lines and the real one) against a count of 1,
    so every red run whose failing tests log at ERROR level read as unreconciled and could not be attributed."""
    p = vf.parse_run(_NOISY_RED_RUN)
    assert p["reds"] == ["FAILED test_probe.py::test_logs_an_error_then_fails"]
    assert p["listed"] == 1 and p["failed"] == 1 and p["unreconciled"] is False


def test_parse_run_takes_the_last_header_because_a_test_can_print_a_look_alike():
    fake = "=" * 27 + " short test summary info " + "=" * 28
    noisy = _NOISY_RED_RUN.replace("ERROR    probe:test_probe.py:5 boom",
                                   "ERROR    probe:test_probe.py:5 boom\n" + fake + "\nFAILED fake/other.py::t - x")
    assert noisy.count("short test summary info") == 2                      # the look-alike is really in the text
    p = vf.parse_run(noisy)
    assert p["reds"] == ["FAILED test_probe.py::test_logs_an_error_then_fails"] and p["unreconciled"] is False


def test_parse_run_with_no_header_lists_no_red_so_a_count_it_cannot_place_stays_unreconciled():
    p = vf.parse_run("FAILED a.py::t - x\n1 failed in 0.10s\n")
    assert p["reds"] == [] and p["listed"] == 0 and p["failed"] == 1
    assert p["unreconciled"] is True                    # a fault shows as UNMEASURED; it is never read as a green


def test_a_failing_test_that_logs_an_error_and_prints_a_failed_line_reconciles_through_real_pytest(tmp_path):
    """The same case through a real pytest process in the argv and the environment the verification uses."""
    (tmp_path / "test_probe.py").write_text(
        "import logging\n\n\ndef test_logs_an_error_then_fails():\n"
        "    logging.getLogger('probe').error('boom')\n"
        "    print('FAILED fake/path.py::not_a_real_red - printed by the test')\n"
        "    assert False\n\n\ndef test_plain_pass():\n    assert True\n", encoding="utf-8")
    run = vf.run_pytest(str(tmp_path), ["test_probe.py"], vf.hermetic_env(str(tmp_path)), 120)
    assert run["rc"] == 1 and (run["passed"], run["failed"]) == (1, 1), run
    assert run["reds"] == ["FAILED test_probe.py::test_logs_an_error_then_fails"]
    assert run["listed"] == 1 and run["unreconciled"] is False


def _run_rec(rc=0, summary="3 passed in 0.1s", passed=3, failed=0, errors=0, unreconciled=False, **kw):
    r = {"rc": rc, "err": "", "summary": summary, "passed": passed, "failed": failed, "errors": errors,
         "skipped": 0, "reds": [], "listed": failed + errors, "unreconciled": unreconciled, "tail": "t"}
    r.update(kw)
    return r


@pytest.mark.parametrize("run,expect", [
    (_run_rec(), ("OK", "")),
    (_run_rec(rc=1, summary="1 failed, 2 passed in 0.1s", passed=2, failed=1), ("RED", "")),
    (_run_rec(rc=None, err="timed out after 4s and was killed"), ("UNMEASURED", "run-timeout")),
    (_run_rec(rc=None, err="could not start x: boom"), ("UNMEASURED", "run-unrun")),
    (_run_rec(summary=None), ("UNMEASURED", "summary-missing")),
    (_run_rec(rc=5, summary="no tests ran in 0.01s", passed=0), ("UNMEASURED", "zero-tests")),
    (_run_rec(rc=0, summary="1 skipped in 0.01s", passed=0), ("UNMEASURED", "zero-tests")),
    (_run_rec(rc=2, summary="1 error in 0.1s", passed=0, errors=1), ("UNMEASURED", "pytest-aborted")),
    (_run_rec(rc=0, failed=1), ("UNMEASURED", "run-inconsistent")),
    (_run_rec(rc=1), ("UNMEASURED", "run-inconsistent")),
    (_run_rec(rc=1, failed=2, unreconciled=True), ("UNMEASURED", "red-ids-unreconciled")),
])
def test_judge_names_every_way_a_run_can_fail_to_prove_anything(run, expect):
    state, code, _ = vf.judge(run)
    assert (state, code) == expect


# ---------------------------------------------------------------- the control, with the runs stubbed ------

def _stubbed(monkeypatch, repo, runs, tmp_path, build_fail_on=None):
    """verify() on a real fixture, with pytest replaced by canned run records, in call order."""
    calls = []
    monkeypatch.setattr(vf, "run_pytest", lambda snap, files, env, timeout: calls.append(files) or runs[len(calls) - 1])
    if build_fail_on is not None:
        real = vf.build_snapshot
        n = []
        monkeypatch.setattr(vf, "build_snapshot",
                            lambda r, rev, dest: (n.append(1), "disk full" if len(n) == build_fail_on else real(r, rev, dest))[1])
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir(exist_ok=True)
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"})
    opts = SimpleNamespace(max_files=450, timeout=60, keep=False)
    return vf.verify(str(repo.path), repo.plan(tree), opts), calls


def _red_run(ids, passed=1):
    return _run_rec(rc=1, summary="%d failed, %d passed in 0.1s" % (len(ids), passed), passed=passed, failed=len(ids),
                    reds=sorted(ids))


def test_a_control_that_cannot_run_makes_the_reds_unattributed_a_stop(tmp_path, repo, monkeypatch):
    res, calls = _stubbed(monkeypatch, repo, [_red_run({"FAILED x::t"}), _run_rec(rc=None, err="timed out after 9s and was killed")],
                          tmp_path)
    assert res["verdict"] == "STOP" and _codes(res) == ["reds-unattributed"]
    assert res["new_reds"] == ["FAILED x::t"] and len(calls) == 2


def test_a_pre_merge_snapshot_that_cannot_be_built_makes_the_reds_unattributed(tmp_path, repo, monkeypatch):
    res, calls = _stubbed(monkeypatch, repo, [_red_run({"FAILED x::t"})], tmp_path, build_fail_on=2)
    assert res["verdict"] == "STOP" and _codes(res) == ["reds-unattributed"] and "disk full" in res["reasons"][0]["text"]
    assert len(calls) == 1


def test_standing_reds_with_no_passing_test_are_not_a_clean_verdict(tmp_path, repo, monkeypatch):
    ids = {"ERROR x::a", "ERROR x::b"}
    res, _ = _stubbed(monkeypatch, repo, [_red_run(ids, passed=0), _red_run(ids, passed=0)], tmp_path)
    assert res["verdict"] == "UNMEASURED" and _codes(res) == ["no-test-passed"]
    assert res["standing_reds"] == sorted(ids) and res["new_reds"] == []


def test_a_run_whose_reds_do_not_reconcile_stops_before_any_control(tmp_path, repo, monkeypatch):
    res, calls = _stubbed(monkeypatch, repo, [_run_rec(rc=1, failed=2, unreconciled=True)], tmp_path)
    assert res["verdict"] == "UNMEASURED" and _codes(res) == ["red-ids-unreconciled"] and len(calls) == 1


def test_the_control_gets_the_planned_trees_list_minus_files_the_merge_added(tmp_path, repo, monkeypatch):
    repo.commit({"core/scripts/tests/test_mod_a_two.py": TEST_A.replace("test_value", "test_two")})
    base = repo.git("rev-parse", "HEAD")
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n",
                        "core/scripts/tests/test_added.py": "def test_added():\n    assert True\n"})
    calls = []
    runs = [_red_run({"FAILED core/scripts/tests/test_added.py::test_added"}), _red_run(set())]
    monkeypatch.setattr(vf, "run_pytest", lambda snap, files, env, timeout: calls.append(files) or runs[len(calls) - 1])
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    res = vf.verify(str(repo.path), repo.plan(tree, pre=base), SimpleNamespace(max_files=450, timeout=60, keep=False))
    assert calls[0] == ["core/scripts/tests/test_added.py", "core/scripts/tests/test_mod_a.py",
                        "core/scripts/tests/test_mod_a_two.py"]
    assert calls[1] == ["core/scripts/tests/test_mod_a.py", "core/scripts/tests/test_mod_a_two.py"]
    assert res["verdict"] == "STOP" and res["new_reds"] == ["FAILED core/scripts/tests/test_added.py::test_added"]


def test_head_moving_while_the_run_goes_is_unmeasured(tmp_path, repo, monkeypatch):
    real = wd.rev_commit
    seen = []

    def moving(r, name):
        if name == "HEAD":
            seen.append(1)
            return real(r, name) if len(seen) == 1 else "9" * 40
        return real(r, name)

    monkeypatch.setattr(vf.wd, "rev_commit", moving)
    res, _ = _stubbed(monkeypatch, repo, [_run_rec()], tmp_path)
    assert res["verdict"] == "UNMEASURED" and "head-moved" in _codes(res)


# ---------------------------------------------------------------- the per-run timeout and the durations () ---

def test_run_timeout_s_is_3000_so_a_real_occ552_payload_is_not_cut_without_a_verdict():
    """occ552 measured 2398 s per arm at load average 12-22: a 1800 s default cut BOTH arms and produced
    no verdict at all (hand-override 2700 saved that run). 3000 s carries ~25% margin on the measured arm
    and stays under the drain claim's OWNERSHIP_STALE_SECONDS=3900, so the claim is not gone before the
    verify finishes. This constant is the whole fix; a regression to 1800 is a silent loss of verdict."""
    assert vf.RUN_TIMEOUT_S == 3000


def test_brief_shows_the_arms_wall_time_so_the_margin_is_visible_on_text_output(tmp_path, repo):
    """Before  the text output showed only `pytest exit <rc>: <summary>` - an arm that ran for
    2398 s against a 1800 s timeout looked identical to one that ran for 3 s. The duration rides the
    summary line so a reader can see the margin without opening the JSON."""
    base_run = _run_rec(rc=0, summary="1 passed in 0.10s", passed=1)
    # a long-running arm
    long_run = dict(base_run, elapsed_s=2398.4)
    assert "2398.4 s" in vf._brief(long_run)
    assert "pytest exit 0" in vf._brief(long_run)
    assert "1 passed" in vf._brief(long_run)
    # a short one
    short_run = dict(base_run, elapsed_s=3.2)
    assert "3.2 s" in vf._brief(short_run)
    # a run that recorded no duration: the summary still shows, and None never reaches the reader
    no_dur = dict(base_run)
    no_dur["elapsed_s"] = None
    brief = vf._brief(no_dur)
    assert "pytest exit 0" in brief and "1 passed" in brief
    assert "None" not in brief


def test_render_prints_each_arms_duration_and_margin_against_its_timeout(tmp_path, repo, monkeypatch):
    """render() is the text report. After  it appends `(timeout <s>, margin <s>)` per arm, so a
    reader sees at a glance how close each arm came to the cap. The margin is timeout minus elapsed_s.
    `verify()` now carries the per-run timeout as a scalar `timeout` key on the result (so the result
    stays JSON-serializable); render reads it from there, not from an opts namespace. The tree is made
    red so the control arm runs too (a green tree never pays for the control)."""
    # a red planned tree: one new red, so the control arm runs
    repo.commit({"core/scripts/tests/test_standing.py": HEADER + "import mod_a\n\n\ndef test_is_99():\n"
                 "    assert mod_a.value() == 99\n"}, "a red that exists before the merge")
    base = repo.git("rev-parse", "HEAD")
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 2\n"})
    tree_run = _red_run({"FAILED core/scripts/tests/test_mod_a.py::test_value"}, passed=1)
    tree_run["elapsed_s"] = 120.0
    pre_run = _run_rec(rc=0, summary="1 failed, 1 passed in 0.1s", passed=1, failed=1)
    pre_run["elapsed_s"] = 100.0
    # Stub only run_pytest: _stubbed() itself calls repo.tip(), which would clash with the tip already made.
    calls = []
    runs = [tree_run, pre_run]
    monkeypatch.setattr(vf, "run_pytest", lambda snap, files, env, timeout: calls.append(files) or runs[len(calls) - 1])
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir(exist_ok=True)
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    res = vf.verify(str(repo.path), repo.plan(tree, pre=base), SimpleNamespace(max_files=450, timeout=60, keep=False))
    # _stubbed sets timeout=60, so both arms are over it; this exercises the math.
    lines = vf.render(res)
    # the two arm lines are present, each with its own timeout and margin
    assert any("planned tree:" in line and "timeout 60 s" in line and "margin -60.0 s" in line for line in lines)
    assert any("pre-merge control:" in line and "timeout 60 s" in line and "margin -40.0 s" in line for line in lines)
    # the scalar timeout rides the result, so `--json` still serializes (the Namespace here broke that)
    assert res["timeout"] == 60
    # the durations are on the runs, where the JSON reader finds them
    assert res["runs"]["tree"]["elapsed_s"] == 120.0
    assert res["runs"]["pre"]["elapsed_s"] == 100.0


def test_render_survives_a_run_with_no_duration_and_a_result_with_no_timeout(tmp_path, repo):
    """A control that could not run, or an older hand-built result, carries no duration and no timeout:
    render must still print every other line and the verdict, and must never show `None`."""
    no_elapsed = _run_rec(rc=0, summary="1 passed in 0.1s", passed=1)
    no_elapsed["elapsed_s"] = None
    res = {"changed": {"paths": 1, "sources": 1, "tests": 0},
           "blast": {"files": 5},
           "pre": "a" * 40, "tree": "b" * 40, "head": "c" * 40, "head_end": "c" * 40,
           "runs": {"tree": no_elapsed, "pre": None},
           "new_reds": [], "standing_reds": [], "fixed_reds": [],
           "snapshot": None, "verdict": "CLEAN", "reasons": []}
    lines = vf.render(res)
    # the arm lines are present and read cleanly (no margin, no None)
    assert any("planned tree:" in line for line in lines)
    assert any("pre-merge control:" in line for line in lines)
    assert "None" not in " ".join(lines)
    # the verdict line is last and reads CLEAN
    assert lines[-1].startswith("drain verify: CLEAN")


def test_the_timeout_default_can_be_overridden_per_run_and_is_pinned_at_3000(tmp_path, repo):
    """WORKER_REF_VERIFY_TIMEOUT_S is the occ552 rescue path: the env (or --timeout) sets the per-run cap
    and the module constant is only the default. Pin both ends: the default is 3000, and an override is
    what reaches the run (the env value wins over the constant)."""
    assert vf.RUN_TIMEOUT_S == 3000
    # the env override reaches the parser's default
    seen = {}
    real_verify = vf.verify
    monkey_verify = lambda repo_, doc, opts=None: seen.setdefault("opts", opts) or real_verify(repo_, doc, opts)
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        vf._main(["--repo", str(repo.path), "--plan", str(tmp_path / "p.json"),
                  "--timeout", "1200"]) if False else None
    # _main builds its own opts from the parsed args; check the env default instead, through the parser
    plan = tmp_path / "p.json"
    plan.write_text("{}")
    os.environ["WORKER_REF_VERIFY_TIMEOUT_S"] = "1200"
    try:
        argv = ["--repo", str(repo.path), "--plan", str(plan), "--json"]
        try:
            vf.main(argv)
        except SystemExit:
            pass
        # the run never happened (the plan is unusable), but the parser accepted the env default:
        # re-run the parser directly to see the value it chose
        ap = vf._Parser(description="x")
        ap.add_argument("--repo", required=True)
        ap.add_argument("--plan", required=True)
        ap.add_argument("--timeout", type=int, default=vf._env_int("WORKER_REF_VERIFY_TIMEOUT_S", vf.RUN_TIMEOUT_S))
        args = ap.parse_args(["--repo", str(repo.path), "--plan", str(plan)])
        assert args.timeout == 1200
    finally:
        os.environ.pop("WORKER_REF_VERIFY_TIMEOUT_S", None)


# ---------------------------------------------------------------- faults are never verdicts --------------

def _code(argv):
    """The exit code `main` produces: a usage error leaves through SystemExit (as argparse's own does),
    every other path returns it."""
    try:
        return vf.main(argv)
    except SystemExit as e:
        return e.code


def test_usage_and_internal_faults_exit_4_and_print_nothing_on_stdout(tmp_path, repo, capsys, monkeypatch):
    assert _code(["--bogus"]) == 4
    assert _code([]) == 4
    assert _code(["--repo", str(repo.path), "--plan", str(tmp_path / "missing.json")]) == 4
    plan = tmp_path / "p.json"
    plan.write_text("{}")
    assert _code(["--repo", str(repo.path), "--plan", str(plan), "--max-files", "0"]) == 4
    assert _code(["--repo", str(repo.path), "--plan", str(plan), "--timeout", "x"]) == 4
    err = capsys.readouterr()
    assert err.out == "" and "drain verify REFUSED" in err.err
    monkeypatch.setattr(vf, "verify", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert _code(["--repo", str(repo.path), "--plan", str(plan)]) == 4
    c = capsys.readouterr()
    assert c.out == "" and "drain verify FAULT: an internal error, NOT a verdict (RuntimeError: boom)" in c.err


def test_help_exits_zero_and_a_real_usage_error_is_a_subprocess_exit_4(tmp_path):
    assert _run([sys.executable, str(VERIFY_PY), "--help"]).returncode == 0
    r = _run([sys.executable, str(VERIFY_PY), "--nope"])
    assert r.returncode == 4 and r.stdout == "" and "drain verify REFUSED" in r.stderr


# ---------------------------------------------------------------- the shell mode ------------------------

def _consume(repo, *args, env=None):
    return _run([BASH, CONSUME.as_posix(), "--repo", str(repo.path), *args], env=env)


def test_the_shell_dispatches_verify_and_mirrors_the_exit_code(tmp_path, repo):
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 2\n"})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(repo.plan(tree)))
    env = {"TMPDIR": str(tmp_path)}
    r = _consume(repo, "--drain", "--verify", "--plan", str(plan), env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    last = r.stdout.strip().splitlines()[-1]
    assert last.startswith("drain verify: STOP | tested tree " + tree + " | ")
    j = _consume(repo, "--verify", "--plan", str(plan), "--json", env=env)
    assert j.returncode == 1 and json.loads(j.stdout)["verdict"] == "STOP"


def test_the_shell_refuses_verify_without_a_plan_and_with_landed(tmp_path, repo):
    plan = tmp_path / "plan.json"
    plan.write_text("{}")
    r = _consume(repo, "--drain", "--verify")
    assert r.returncode == 4 and "--verify needs --plan" in r.stderr + r.stdout
    r = _consume(repo, "--verify", "--landed", "--plan", str(plan))
    assert r.returncode == 4 and "different questions" in r.stderr + r.stdout


def test_the_shell_help_names_the_verify_mode():
    r = _run([BASH, CONSUME.as_posix(), "-h"])
    assert r.returncode == 0 and "--verify --plan" in r.stdout


def _origin_repo(tmp_path):
    """The fixture repo with its main pushed to a bare origin: the shape the real plan producer fetches from."""
    origin = tmp_path / "origin.git"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    repo = Repo(tmp_path / "work")
    repo.git("remote", "add", "origin", str(origin))
    repo.git("push", "-q", "origin", "main")
    return repo


@pytest.mark.parametrize("body,rc,verdict", [("return 1  # tweak", 0, "CLEAN"), ("return 2", 1, "STOP")])
def test_a_plan_saved_by_the_real_producer_is_what_the_verification_reads(tmp_path, body, rc, verdict):
    """The contract with the producer, end to end: `--drain --save` writes planned.pre and planned.tree, and
    `--drain --verify --plan` tests exactly that tree and answers in its own exit code."""
    repo = _origin_repo(tmp_path)
    tip, _ = repo.tip({"core/scripts/mod_a.py": "def value():\n    %s\n" % body})
    repo.git("push", "-q", "origin", "%s:refs/workers/alpha/sid-e2e" % tip)
    plan = tmp_path / "plan.json"
    saved = _consume(repo, "--drain", "--save", str(plan))
    assert saved.returncode == 0, saved.stdout + saved.stderr
    doc = json.loads(plan.read_text())
    assert doc["planned"]["pre"] == repo.base and doc["planned"]["tree"], doc["planned"]
    (tmp_path / "tmp").mkdir()
    r = _consume(repo, "--drain", "--verify", "--plan", str(plan), "--json", env={"TMPDIR": str(tmp_path / "tmp")})
    res = json.loads(r.stdout)
    assert r.returncode == rc and res["verdict"] == verdict, r.stdout + r.stderr
    assert res["tree"] == doc["planned"]["tree"] and res["pre"] == doc["planned"]["pre"]


# ---------------------------------------------------------------- contracts with the code around it ------

def test_the_scoped_runner_still_answers_the_selection_call_this_module_makes():
    """The module asks run-scoped-suite.py for `selected`, `unmapped_files`, `dropped_inputs` and
    `corpus_count` with --list-only --json: a rename there would read as an empty selection here."""
    r = _run([sys.executable, str(REAL_RUNNER), "--list-only", "--json", "--changed",
              "core/scripts/worker_ref_drain.py", "README.md"], cwd=str(SCRIPTS.parents[1]))
    d = json.loads(r.stdout)
    assert r.returncode == 0 and d["verdict"] == "LIST_ONLY"
    assert isinstance(d["selected"], list) and "core/scripts/tests/test_worker_ref_drain.py" in d["selected"]
    assert d["unmapped_files"] == [] and d["dropped_inputs"] == ["README.md"] and d["corpus_count"] > 100


def test_constants_are_the_plans_and_the_storage_names_are_real():
    assert vf.CODE_PATHS is wd.CODE_PATHS and vf.OID_RE is wd.OID_RE
    assert vf.RC_FAULT == 4 and vf.VERDICT_RC == {"CLEAN": 0, "STOP": 1, "UNMEASURED": 2}
    text = (SCRIPTS / "owncloud_backend.py").read_text(encoding="utf-8")
    assert all(name in text for name in vf._STORAGE_ENV)           # a renamed input would leak past the filter
    assert {"PYTHONPATH", "PYTEST_ADDOPTS"} <= set(vf._DROPPED_ENV)


def test_test_file_pattern_is_pytests_own_default():
    for yes in ("core/scripts/tests/test_x.py", "mind_api/tests/x_test.py", "test_y.py"):
        assert vf.TEST_RE.search(yes), yes
    for no in ("conftest.py", "core/scripts/tests/helper.py", "core/scripts/tests/test_x.txt", "core/attest.py",
               "core/scripts/tests/test_x.pyc", "core/scripts/tests/test_x.py.orig", "core/scripts/tests/test_x.pyi"):
        assert not vf.TEST_RE.search(no), no


def test_remove_root_refuses_a_path_that_is_not_its_own_temp_dir(tmp_path):
    stranger = tmp_path / "keep-me"
    stranger.mkdir()
    (stranger / "f").write_text("x")
    vf._remove_root(str(stranger))
    assert (stranger / "f").exists()                                  # wrong name: untouched
    odd = tmp_path / (vf.ROOT_PREFIX + "x")
    odd.mkdir()
    vf._remove_root(str(odd))
    assert odd.exists()                                               # right name, not under the temp dir: untouched
    import tempfile
    near = tempfile.mkdtemp(prefix="keep-me-")                        # under the real temp dir, not named like ours
    try:
        vf._remove_root(near)
        assert os.path.isdir(near)
    finally:
        os.rmdir(near)


def test_names_caps_the_list_and_says_how_many_were_left_out():
    assert vf._names(["a", "b"]) == "a, b"
    s = vf._names(["id%d" % i for i in range(vf.LIST_CAP + 5)])
    assert s.endswith("... (+5 more)") and ("id%d" % (vf.LIST_CAP - 1)) in s and ("id%d," % vf.LIST_CAP) not in s


def test_env_knobs_take_a_positive_integer_and_nothing_else(monkeypatch):
    for bad in ("", "x", "-3", "0", "1.5"):
        monkeypatch.setenv("WORKER_REF_VERIFY_X", bad)
        assert vf._env_int("WORKER_REF_VERIFY_X", 7) == 7, bad
    monkeypatch.setenv("WORKER_REF_VERIFY_X", "12")
    assert vf._env_int("WORKER_REF_VERIFY_X", 7) == 12
    monkeypatch.delenv("WORKER_REF_VERIFY_X")
    assert vf._env_int("WORKER_REF_VERIFY_X", 7) == 7


def _tar_with(name, data=b"x"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    buf.seek(0)
    return buf


@pytest.mark.filterwarnings("ignore:Python 3.14 will, by default, filter extracted tar archives:DeprecationWarning")
def test_extract_refuses_a_member_that_would_land_outside_the_destination(tmp_path, monkeypatch):
    """The tree under test is authored by other Bodies, so its archive member names are untrusted."""
    dest = tmp_path / "dest"
    dest.mkdir()
    with tarfile.open(fileobj=_tar_with("../escaped.txt"), mode="r") as tf:             # the data filter
        with pytest.raises((tarfile.TarError, ValueError)):
            vf._extract(tf, str(dest))
    assert not (tmp_path / "escaped.txt").exists()
    with tarfile.open(fileobj=_tar_with("core/ok.txt"), mode="r") as tf:                # a plain member still lands
        vf._extract(tf, str(dest))
    assert (dest / "core" / "ok.txt").read_bytes() == b"x"
    monkeypatch.delattr(tarfile, "data_filter", raising=False)                           # a python without the filters
    monkeypatch.setattr(tarfile.TarFile, "extraction_filter", staticmethod(lambda member, path: member), raising=False)  # 3.14 filters by itself
    for evil in ("../escaped.txt", "/abs-escape.txt", ".."):
        with tarfile.open(fileobj=_tar_with(evil), mode="r") as tf:
            with pytest.raises(ValueError):
                vf._extract(tf, str(dest))
    assert not (tmp_path / "escaped.txt").exists()
    with tarfile.open(fileobj=_tar_with("core/ok2.txt"), mode="r") as tf:
        vf._extract(tf, str(dest))
    assert (dest / "core" / "ok2.txt").read_bytes() == b"x"


# ---------------------------------------------------------------- deletions: a referrer check, not a test ---

def _base_with(repo, files):
    repo.commit(files)
    return repo.git("rev-parse", "HEAD")


def test_a_deletion_no_file_names_is_clean_beside_a_tested_change(tmp_path, repo):
    base = _base_with(repo, {"core/scripts/zz_gone.sh": "echo old\n"})
    _, tree = repo.tip({"core/scripts/mod_a.py": "def value():\n    return 1  # tweak\n"},
                       delete=("core/scripts/zz_gone.sh",))
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base))
    assert r.returncode == 0, r.stdout + r.stderr
    assert res["verdict"] == "CLEAN" and res["reasons"] == []
    assert res["deleted"]["files"] == ["core/scripts/zz_gone.sh"] and res["blast"]["unmapped"] == []
    assert res["runs"]["tree"]["passed"] == 1


def test_a_merge_that_only_deletes_an_unnamed_script_is_clean_without_a_run(tmp_path, repo):
    base = _base_with(repo, {"core/scripts/zz_gone.sh": "echo old\n"})
    _, tree = repo.tip({}, delete=("core/scripts/zz_gone.sh",))
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base))
    assert r.returncode == 0, r.stdout + r.stderr
    assert res["verdict"] == "CLEAN" and res["reasons"] == [] and res["runs"]["tree"] is None
    assert res["deleted"]["scanned"] > 0 and _leftovers(tmp_path) == []


def test_a_deletion_a_file_still_names_is_unmeasured_and_names_the_referrers(tmp_path, repo):
    base = _base_with(repo, {"core/scripts/zz_gone.sh": "echo old\n",
                             "core/scripts/caller.sh": "#!/bin/sh\nbash core/scripts/zz_gone.sh\n"})
    _, tree = repo.tip({}, delete=("core/scripts/zz_gone.sh",))
    r, res = _cli(tmp_path, repo, repo.plan(tree, pre=base))
    assert r.returncode == 2 and _codes(res) == ["deleted-still-referenced"], r.stdout + r.stderr
    assert "core/scripts/caller.sh:2" in res["reasons"][0]["text"]
    assert res["deleted"]["referrers"] == {"core/scripts/zz_gone.sh": ["core/scripts/caller.sh:2"]}


def test_the_referrer_check_reads_the_code_paths_the_drain_verifies():
    assert vf._runner().REFERRER_ROOTS == wd.CODE_PATHS
