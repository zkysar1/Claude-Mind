""" -- a worker carrier is pushed whatever paths its commits touch.

The first answer to g-391-59 made _ip_push_worker_ref skip a HEAD whose commits off origin/main all
sit under agents/, on the premise that the stores already carry that content. Re-measured
2026-12-10 against origin/main f404fd8350 over the 21 unlanded worker refs, the premise is false: a
chore-only carrier delivers health-ledger lines and experience notes that neither origin/main nor the
store holds (the stranding detector's own record, written on the box that is stranding, reaches the
reducer only through this ref). So the push stays unconditional, and these tests pin that.

Each case commits ONLY agents/ paths, in one of the shapes the measurement found. The dry-run case
is the control that gives "the ref is on origin" its meaning: same harness, and the ref stays absent.
A control with a path outside agents/ shows the harness pushes at all.

The tests use a hermetic bare-repo "origin" plus a clone, so nothing touches the live tree or remote.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "core" / "scripts" / "iteration-push.sh"

sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))
from _bash_helpers import BASH  # noqa: E402

AGENT = "testagent"
SID = "testsid-g391-59-pin"
WREF = f"refs/workers/{AGENT}/{SID}"

# The agents/ shapes the 2026-12-10 measurement found on chore commits of unlanded worker refs.
AGENTS_ONLY_SHAPES = {
    "health-ledger-line": (
        "agents/test/health/2026-12-10.jsonl",
        '{"ts": "2026-12-10T05:46:33", "source": "iteration-push", "event": "integrate_defer_streak", '
        '"streak": 3, "since": "2026-12-10T04:40:21", "shape": "dirty-defer", "behind": "31", "ahead": "2"}\n',
    ),
    "experience-note": ("agents/test/experience/exp-note.md", "# a note no store holds\n"),
    "queue-ledger": ("agents/test/aspirations.jsonl", '{"id": "asp-001"}\n'),
}


def _git(cwd, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, check=check,
    )


def _env():
    env = os.environ.copy()
    # guard-955: never let a test inherit own-cloud -- an S3 key is derived from the filename, not
    # the tmp path, so a tmp write would hit the real store.
    env["STORAGE_BACKEND"] = "local"
    env["MIND_AGENT"] = AGENT
    env["MIND_SID"] = SID
    return env


@pytest.fixture
def clean_clone(tmp_path):
    """A clean clone with one base commit on origin/main, ready for local work."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"

    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)],
                   capture_output=True, check=True)
    subprocess.run(["git", "clone", str(origin), str(work)],
                   capture_output=True, check=True)
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    (work / "base.txt").write_text("base\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "base")
    _git(work, "push", "-u", "origin", "main")

    return {"origin": origin, "work": work}


def _commit_file(work, rel, text, subject):
    p = work / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    _git(work, "add", rel)
    _git(work, "commit", "-m", subject)


def _run_push(work, *extra):
    return subprocess.run(
        [BASH, SCRIPT.as_posix(), "--repo", str(work), "--push-worker-ref",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID,
         "--fetch-interval-min", "0", *extra],
        capture_output=True, text=True, env=_env(),
    )


def _wref_on_origin(origin):
    return _git(origin, "for-each-ref", "--format=%(objectname) %(refname)", WREF,
                check=False).stdout.strip()


@pytest.mark.parametrize("shape", sorted(AGENTS_ONLY_SHAPES))
def test_a_head_whose_commits_all_sit_under_agents_still_pushes(clean_clone, shape):
    """THE REGRESSION PIN (): an agents/-only HEAD carries content the stores lack, so it is pushed."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    rel, text = AGENTS_ONLY_SHAPES[shape]
    _commit_file(work, rel, text, f"chore(test): pre-merge churn ({shape})")
    head = _git(work, "rev-parse", "HEAD").stdout.strip()

    res = _run_push(work)
    combined = res.stdout + res.stderr

    ls = _wref_on_origin(origin)
    assert ls, (
        f"worker ref {WREF} is absent on origin although HEAD carries an agents/ {shape} that "
        f"origin/main lacks.\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert ls.split()[0] == head, f"worker ref points at {ls.split()[0]}, expected HEAD {head}"
    assert "pushed HEAD" in combined, f"the push was not logged.\n{combined}"
    assert res.returncode == 0, f"script exited {res.returncode}.\n{combined}"


def test_a_head_with_a_path_outside_agents_pushes(clean_clone):
    """CONTROL: the harness pushes at all, so the agents/-only cases above are not passing on a no-op."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    _commit_file(work, "core/scripts/newfeature.py", "# new feature\n", "feat: newfeature")
    head = _git(work, "rev-parse", "HEAD").stdout.strip()

    res = _run_push(work)

    ls = _wref_on_origin(origin)
    assert ls, f"worker ref {WREF} is absent despite a non-agents/ commit.\n{res.stdout}\n{res.stderr}"
    assert ls.split()[0] == head, f"worker ref points at {ls.split()[0]}, expected HEAD {head}"


def test_dry_run_leaves_the_ref_absent(clean_clone):
    """CONTROL: with the same agents/-only HEAD, --dry-run pushes nothing, so 'ref present' discriminates."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    rel, text = AGENTS_ONLY_SHAPES["health-ledger-line"]
    _commit_file(work, rel, text, "chore(test): pre-merge churn (health-ledger-line)")

    res = _run_push(work, "--dry-run")
    combined = res.stdout + res.stderr

    assert "dry-run" in combined and "would push HEAD" in combined, (
        f"dry-run did not report the WOULD-push decision.\n{combined}"
    )
    assert not _wref_on_origin(origin), f"dry-run pushed {WREF}.\n{combined}"
