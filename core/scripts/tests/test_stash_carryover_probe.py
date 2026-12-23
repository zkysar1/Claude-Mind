"""Controls for core/scripts/stash-carryover-probe.sh ().

The probe is REPORT-ONLY observability for `git stash` entries, which
`git status` does not show. Both directions are pinned: it fires when a stash
exists and stays quiet when none does, and it never exits non-zero.

Every fixture is a throwaway git repo in pytest's tmp_path: no Mind store is
read or written, so these tests are storage-backend agnostic.
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

REPO_ROOT = Path(__file__).resolve().parents[3]
PROBE = REPO_ROOT / "core" / "scripts" / "stash-carryover-probe.sh"
SKILL = REPO_ROOT / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md"


def _git(repo, *args):
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "probe-test", "GIT_AUTHOR_EMAIL": "probe@test",
        "GIT_COMMITTER_NAME": "probe-test", "GIT_COMMITTER_EMAIL": "probe@test",
    })
    r = subprocess.run(["git", "-C", str(repo), *args], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, f"fixture git {args} failed: {r.stderr}"
    return r


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "f.txt").write_text("one\n")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _stash(repo, n):
    for i in range(n):
        (repo / "f.txt").write_text(f"change {i}\n")
        _git(repo, "stash", "push", "-q", "-m", f"wip {i}")


def _run(repo):
    return subprocess.run([BASH, str(PROBE), "--repo", str(repo)],
                          capture_output=True, text=True)


def test_quiet_when_no_stash(tmp_path):
    r = _run(_repo(tmp_path))
    assert r.returncode == 0
    assert r.stdout == ""


def test_warns_with_count_and_entries(tmp_path):
    repo = _repo(tmp_path)
    _stash(repo, 2)
    r = _run(repo)
    assert r.returncode == 0
    lines = r.stdout.splitlines()
    assert lines[0].startswith("▸ ⚠ STASH CARRYOVER: 2 non-empty git stash(es)")
    assert lines[0].endswith("First 2:")
    assert lines[1].startswith("    stash@{0}:") and "wip 1" in lines[1]
    assert lines[2].startswith("    stash@{1}:") and "wip 0" in lines[2]
    assert "g-115-1127" in lines[3] and lines[3].startswith("    Recover via")
    assert len(lines) == 4


def test_lists_only_first_five(tmp_path):
    repo = _repo(tmp_path)
    _stash(repo, 7)
    lines = _run(repo).stdout.splitlines()
    assert "7 non-empty git stash(es)" in lines[0]
    assert lines[0].endswith("First 5:")
    assert sum(1 for x in lines if x.startswith("    stash@{")) == 5
    assert len(lines) == 7


def test_fail_open_outside_a_repo(tmp_path):
    r = _run(tmp_path / "not-a-repo")
    assert r.returncode == 0
    assert r.stdout == ""


def test_skill_runs_the_script():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("## Phase 0-pre.0c: Stash Carryover Probe")
    end = text.index("## Phase 0-pre.0c.5:")
    phase = text[start:end]
    assert "bash core/scripts/stash-carryover-probe.sh" in phase
    assert "git stash list" not in phase


def test_probe_is_executable():
    assert os.access(PROBE, os.X_OK)
