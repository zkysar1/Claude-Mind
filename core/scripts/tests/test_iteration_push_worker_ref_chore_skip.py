""" -- the worker carrier skips a HEAD whose off-main commits are all chore ledger commits.

The defect: iteration-push.sh --push-worker-ref pushed HEAD unconditionally, so a Body whose
commits off origin/main touch ONLY agents/ ledger JSONL (aspirations.jsonl, changelog.jsonl)
would create a phantom carrier ref. Those commits deliver nothing the stores lack: agents/ IS
an own-cloud sync root (owncloud_backend.py:1086 agents_root->"agents"), experience/ is NOT
excluded from sync, and the ledger JSONL files are store-synced.

Measured 2026-12-10 (g-391-56 census): 3 chore-only refs, 19 commits, all agents/ ledger JSONL;
positive control cf385a466d touches 3 paths outside agents/ (postcompact-restore.py + 2 tests).

The fix: _ip_push_worker_ref now counts commits changing a path outside agents/ (the same
predicate as _ip_seat_publish worker, g-115-16427); when count==0 it skips the push and logs why.
Fail-OPEN: if the count is non-numeric/empty, push anyway — a skip that silently strands framework
edits is the failure mode guard-1145/g-115-16427 was written against.

These tests use a hermetic bare-repo "origin" + clone, so nothing touches the live tree or remote.
Every "did not push" assertion carries a positive control (guard-4166).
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
SID = "testsid-g391-59"
WREF = f"refs/workers/{AGENT}/{SID}"


def _git(cwd, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, check=check,
    )


def _env():
    env = os.environ.copy()
    # guard-955: never let a test inherit own-cloud — an S3 key is derived from
    # the filename, not the tmp path, so a tmp write would hit the real store.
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


def _commit_ledger_only(work, rel="agents/test/aspirations.jsonl"):
    """A commit touching only agents/ ledger JSONL."""
    p = work / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"test": true}\n', encoding="utf-8")
    _git(work, "add", rel)
    _git(work, "commit", "-m", f"chore: {rel}")


def _commit_nonagents(work, rel="core/scripts/newfeature.py"):
    """A commit touching a path outside agents/."""
    p = work / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# new feature\n", encoding="utf-8")
    _git(work, "add", rel)
    _git(work, "commit", "-m", f"feat: {rel}")


def _run_push(work):
    return subprocess.run(
        [BASH, SCRIPT.as_posix(), "--repo", str(work), "--push-worker-ref",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID,
         "--fetch-interval-min", "0"],
        capture_output=True, text=True, env=_env(),
    )


def test_a_ledger_only_head_skips_the_push(clean_clone):
    """THE REGRESSION PIN: a HEAD whose commits off origin/main touch only agents/ does not push."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    _commit_ledger_only(work, "agents/test/aspirations.jsonl")
    head = _git(work, "rev-parse", "HEAD").stdout.strip()

    res = _run_push(work)
    combined = res.stdout + res.stderr

    # The ref must be absent on origin
    ls = _git(origin, "for-each-ref", "--format=%(objectname) %(refname)", WREF,
              check=False).stdout.strip()
    assert not ls, (
        f"worker ref {WREF} is present on origin despite a ledger-only HEAD.\n"
        f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )

    # The skip must be logged
    assert "SKIP" in combined and "no commit off origin/main changes a path outside agents/" in combined, (
        f"the skip was not logged.\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert res.returncode == 0, f"script exited {res.returncode} on a skip.\n{combined}"


def test_a_nonagents_commit_still_pushes(clean_clone):
    """CONTROL (guard-4166): a HEAD touching a path outside agents/ still pushes."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    _commit_nonagents(work, "core/scripts/newfeature.py")
    head = _git(work, "rev-parse", "HEAD").stdout.strip()

    res = _run_push(work)
    combined = res.stdout + res.stderr

    # The ref must be present on origin at HEAD
    ls = _git(origin, "for-each-ref", "--format=%(objectname) %(refname)", WREF).stdout.strip()
    assert ls, (
        f"worker ref {WREF} is absent on origin despite a non-agents/ commit.\n"
        f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert ls.split()[0] == head, (
        f"worker ref points at {ls.split()[0]}, expected HEAD {head}"
    )
    assert "pushed HEAD" in combined, f"the push was not logged.\n{combined}"


def test_a_mixed_head_pushes(clean_clone):
    """CONTROL: a HEAD with both ledger and non-agents/ commits pushes."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    _commit_ledger_only(work, "agents/test/aspirations.jsonl")
    _commit_nonagents(work, "core/scripts/feature.py")
    head = _git(work, "rev-parse", "HEAD").stdout.strip()

    res = _run_push(work)
    ls = _git(origin, "for-each-ref", "--format=%(objectname) %(refname)", WREF).stdout.strip()
    assert ls, (
        f"worker ref {WREF} is absent despite a mixed HEAD.\n"
        f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert ls.split()[0] == head, f"worker ref points at {ls.split()[0]}, expected HEAD {head}"


def test_the_skip_does_not_mask_a_real_framework_edit(clean_clone):
    """The skip predicate is the same as _ip_seat_publish: a path outside agents/ unblocks it."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    _commit_ledger_only(work, "agents/test/aspirations.jsonl")
    # Now add a framework edit
    _commit_nonagents(work, "core/scripts/iteration-close.sh")
    head = _git(work, "rev-parse", "HEAD").stdout.strip()

    res = _run_push(work)
    ls = _git(origin, "for-each-ref", "--format=%(objectname) %(refname)", WREF).stdout.strip()
    assert ls, (
        f"a framework edit after a ledger commit was not pushed.\n"
        f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert ls.split()[0] == head, f"worker ref points at {ls.split()[0]}, expected HEAD {head}"


def test_dry_run_still_reports_before_the_skip_logic(clean_clone):
    """Dry-run is unchanged: it reports the WOULD-push decision without counting."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    _commit_ledger_only(work, "agents/test/aspirations.jsonl")

    res = subprocess.run(
        [BASH, SCRIPT.as_posix(), "--repo", str(work), "--push-worker-ref",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID,
         "--fetch-interval-min", "0", "--dry-run"],
        capture_output=True, text=True, env=_env(),
    )
    combined = res.stdout + res.stderr
    assert "dry-run" in combined and "would push HEAD" in combined, (
        f"dry-run did not report the WOULD-push decision.\n{combined}"
    )
    # The ref must be absent (dry-run never pushes)
    ls = _git(origin, "for-each-ref", "--format=%(objectname) %(refname)", WREF,
              check=False).stdout.strip()
    assert not ls, f"dry-run pushed {WREF}.\n{combined}"