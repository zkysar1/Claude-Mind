"""Behavioural pins for the offload tree guard in run-full-suite.sh ( fix (a)).

An offloaded full-suite run executes inside the pod's own checkout, and nothing in
the offload path updates that tree, so a remote verdict described another tree
(guard-7755). The job the wrapper builds now compares the pod checkout's code trees
(HEAD:core, HEAD:.claude, HEAD:mind_api, HEAD:pytest.ini) with the requesting
tree's, and prints `VERDICT: INVALID (tested-another-tree)` and exits 2 -- before
any test runs -- when they differ, when the requesting tree has an uncommitted
change under those paths, or when a tree is unreadable.

Hermetic. The REAL wrapper is copied into a throwaway git repo (the requesting
tree), so `$SCRIPT_DIR/../..` resolves there. A stub _paths.sh points WORLD_PATH at
a tmp dir whose stub scripts/batch-job.sh runs the job text the wrapper built, with
the pod prefix /var/lib/batch-offload rewritten to a tmp dir: that rewrite is the
one seam, because the real prefix is a pod path. Each tree's
core/scripts/run-full-suite.py is a stub that prints where it ran, so every case
asserts WHICH tree executed, not only the exit code. No suite runs.

GIT_CEILING_DIRECTORIES is load-bearing: when the tmp dir sits inside a checkout
(TMPDIR under an agent scratch dir), git would otherwise find the ENCLOSING repo
from a plain dir, and the unreadable case would compare that repo's trees instead.

The guard cases' stub takes the remote leg whatever BATCH_OFFLOAD_ENABLED says,
which models a caller that opts in with BATCH_OFFLOAD_ENABLED=true. The last two
cases use a stub that decides like the real wrapper, and pin the runner's default:
the flag reaches the wrapper as false unless the caller set it (fix (6)).
"""

import os
import shutil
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

INVALID = "VERDICT: INVALID (tested-another-tree)"
STUB_PY = (
    "import os, sys\n"
    "print('STUB-RAN ' + os.path.realpath(os.getcwd()))\n"
    "sys.exit(0)\n"
)
# The offload chokepoint, stubbed: run the job text exactly as the wrapper built
# it, with only the pod prefix pointed at the test's stand-in directory.
BATCH_JOB_STUB = (
    'job="${3//\\/var\\/lib\\/batch-offload/$POD_STANDIN}"\n'
    'bash -c "$job"\n'
)
# The chokepoint deciding as the real wrapper does: any flag value but "true"
# takes the local leg (the pod prefix points nowhere), and the flag it received
# is printed.
DECIDING_STUB = (
    'echo "FLAG=${BATCH_OFFLOAD_ENABLED-unset}"\n'
    'pod="$POD_STANDIN"\n'
    'if [ "${BATCH_OFFLOAD_ENABLED:-true}" != "true" ]; then pod="$POD_STANDIN/not-here"; fi\n'
    'job="${3//\\/var\\/lib\\/batch-offload/$pod}"\n'
    'bash -c "$job"\n'
)


def _git(ceiling, cwd, *args):
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(ceiling))
    r = subprocess.run(
        ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
        cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, f"git {args} failed in {cwd}: {r.stderr}"


def _commit(tmp_path, req, msg):
    _git(tmp_path, req, "add", "-A")
    _git(tmp_path, req, "commit", "-q", "-m", msg)


def _requesting_tree(tmp_path, git_init=True):
    req = tmp_path / "req"
    scripts = req / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(WRAPPER, scripts / "run-full-suite.sh")
    (scripts / "run-full-suite.py").write_text(STUB_PY, encoding="utf-8")
    world = tmp_path / "world"
    (world / "scripts").mkdir(parents=True)
    (world / "scripts" / "batch-job.sh").write_text(BATCH_JOB_STUB, encoding="utf-8")
    # Sets PATH (python3 on every platform, as in test_run_full_suite_wrapper.py)
    # and WORLD_PATH, which is what routes the wrapper into the offload block.
    (scripts / "_paths.sh").write_text(
        'command -v python3 >/dev/null 2>&1 || export PATH="%s:$PATH"\n'
        'export WORLD_PATH="%s"\n' % (SHIM_DIR.as_posix(), world.as_posix()),
        encoding="utf-8",
    )
    (req / ".claude").mkdir()
    (req / ".claude" / "rule.md").write_text("rule\n", encoding="utf-8")
    (req / "mind_api").mkdir()
    (req / "mind_api" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (req / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (req / "README.md").write_text("readme\n", encoding="utf-8")
    if git_init:
        _git(tmp_path, req, "init", "-q")
        _commit(tmp_path, req, "c1")
    return req


def _pod_checkout(tmp_path, req):
    checkout = tmp_path / "pod" / "checkout"
    checkout.parent.mkdir(parents=True)
    _git(tmp_path, tmp_path, "clone", "-q", str(req), str(checkout))
    return checkout


def _run(tmp_path, req, extra=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("WORLD_PATH", "WORLD_DIR", "MIND_WORLD", "MIND_AGENT", "MIND_SID",
                        "BATCH_OFFLOAD_ENABLED")}
    (tmp_path / "t").mkdir(exist_ok=True)
    env.update({
        "STORAGE_BACKEND": "local",  # guard-955
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "POD_STANDIN": (tmp_path / "pod").as_posix(),
        "TMPDIR": str(tmp_path / "t"),
    })
    env.update(extra or {})
    return subprocess.run(
        [BASH, str(req / "core" / "scripts" / "run-full-suite.sh")],
        capture_output=True, text=True, env=env, cwd=str(req), timeout=120,
    )


def _ran_in(r):
    return [l.split(" ", 1)[1] for l in r.stdout.splitlines() if l.startswith("STUB-RAN ")]


def _why(r):
    return f"rc={r.returncode}\nstdout={r.stdout[-2000:]}\nstderr={r.stderr[-1500:]}"


def test_pod_checkout_on_other_code_is_invalid_and_runs_nothing(tmp_path):
    req = _requesting_tree(tmp_path)
    _pod_checkout(tmp_path, req)                 # the pod holds c1 ...
    (req / "core" / "scripts" / "new_module.py").write_text("y = 2\n", encoding="utf-8")
    _commit(tmp_path, req, "c2")                 # ... the requester moved on
    r = _run(tmp_path, req)
    assert r.returncode == 2, _why(r)
    assert INVALID in r.stdout, _why(r)
    assert _ran_in(r) == [], "a suite ran on the pod's other tree:\n" + _why(r)
    assert "BATCH_OFFLOAD_ENABLED=false" in r.stdout, (
        "the INVALID line must name the valid re-run (guard-7755):\n" + _why(r))


@pytest.mark.parametrize("change", ["modified", "untracked"])
def test_uncommitted_code_change_is_invalid(tmp_path, change):
    req = _requesting_tree(tmp_path)
    _pod_checkout(tmp_path, req)                 # the pod holds the requester's HEAD ...
    if change == "modified":
        (req / "mind_api" / "app.py").write_text("x = 2\n", encoding="utf-8")
    else:
        (req / "core" / "scripts" / "test_new.py").write_text("def test_x(): pass\n",
                                                             encoding="utf-8")
    r = _run(tmp_path, req)                      # ... but not the change under test
    assert r.returncode == 2, _why(r)
    assert INVALID in r.stdout, _why(r)
    assert "with 1 uncommitted code path(s)" in r.stdout, _why(r)
    assert _ran_in(r) == [], _why(r)


def test_matching_clean_tree_runs_in_the_pod_checkout(tmp_path):
    req = _requesting_tree(tmp_path)
    checkout = _pod_checkout(tmp_path, req)
    r = _run(tmp_path, req)
    assert r.returncode == 0, _why(r)
    assert INVALID not in r.stdout, _why(r)
    assert _ran_in(r) == [os.path.realpath(checkout)], _why(r)


def test_a_commit_that_changes_no_code_path_still_runs(tmp_path):
    """Trees are compared, not commits: a pod at another commit with the same code
    trees tests exactly this code, so it must not be refused."""
    req = _requesting_tree(tmp_path)
    checkout = _pod_checkout(tmp_path, req)      # the pod holds c1
    (req / "README.md").write_text("readme v2\n", encoding="utf-8")
    _commit(tmp_path, req, "c2")                 # HEAD moved; no code tree did
    r = _run(tmp_path, req)
    assert r.returncode == 0, _why(r)
    assert INVALID not in r.stdout, _why(r)
    assert _ran_in(r) == [os.path.realpath(checkout)], _why(r)


def test_unreadable_trees_are_invalid_not_a_match(tmp_path):
    """Two unreadable sides compare equal as empty strings; that is not a match."""
    req = _requesting_tree(tmp_path, git_init=False)   # e.g. an exported tree, no .git
    shutil.copytree(req, tmp_path / "pod" / "checkout")
    r = _run(tmp_path, req)
    assert r.returncode == 2, _why(r)
    assert INVALID in r.stdout, _why(r)
    assert "the requesting tree is unreadable" in r.stdout, _why(r)
    assert _ran_in(r) == [], _why(r)


def test_local_leg_runs_this_tree_even_when_dirty(tmp_path):
    """No pod checkout means the job ran here: it tests THIS tree, so no guard."""
    req = _requesting_tree(tmp_path)
    (req / "mind_api" / "app.py").write_text("x = 2\n", encoding="utf-8")
    r = _run(tmp_path, req)
    assert r.returncode == 0, _why(r)
    assert INVALID not in r.stdout, _why(r)
    assert _ran_in(r) == [os.path.realpath(req)], _why(r)


def _stale_pod_with_deciding_wrapper(tmp_path):
    """The live shape: the pod holds an older commit, the requester moved on."""
    req = _requesting_tree(tmp_path)
    (tmp_path / "world" / "scripts" / "batch-job.sh").write_text(DECIDING_STUB, encoding="utf-8")
    _pod_checkout(tmp_path, req)
    (req / "core" / "scripts" / "new_module.py").write_text("y = 2\n", encoding="utf-8")
    _commit(tmp_path, req, "c2")
    return req


def test_the_framework_half_defaults_to_the_local_leg(tmp_path):
    """A caller that sets no flag gets this tree tested, not a stale pod's INVALID."""
    req = _stale_pod_with_deciding_wrapper(tmp_path)
    r = _run(tmp_path, req)
    assert "FLAG=false" in r.stdout.splitlines(), _why(r)
    assert r.returncode == 0, _why(r)
    assert INVALID not in r.stdout, _why(r)
    assert _ran_in(r) == [os.path.realpath(req)], _why(r)


def test_an_explicit_true_still_offers_the_remote_leg(tmp_path):
    req = _stale_pod_with_deciding_wrapper(tmp_path)
    r = _run(tmp_path, req, {"BATCH_OFFLOAD_ENABLED": "true"})
    assert "FLAG=true" in r.stdout.splitlines(), _why(r)
    assert r.returncode == 2, _why(r)
    assert INVALID in r.stdout, _why(r)
    assert _ran_in(r) == [], _why(r)
