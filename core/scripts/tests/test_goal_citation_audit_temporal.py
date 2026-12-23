"""Temporal-lane tests for goal-citation-audit.py ().

The TEMPORAL verdict used to compare the cited path's last COMMIT DATE
against the goal's created_at and read `unchanged` when the date was older.
That is blind in the dangerous direction: a commit DATED before the filing
that LANDED on main after it (a worker-ref landing, a merge, a push) read
as 'nothing happened'. Measured case g-363-277: commit 7afed3354a dated
2026-10-29T21:33:41 against a filing of 2026-10-30T02:19:33, an ancestor of
origin/main only on 2026-11-08.

The fix anchors on the mainline SHA in force at filing
(`git rev-list -1 --first-parent --before=<created_at> HEAD`) and asks the
ANCESTRY question `git log X..HEAD -- <rel>`. These tests pin both controls
required by the goal's verification outcome 1, against a real git repo:

  1. a cited path whose only touching commit is DATED before created_at but
     is NOT an ancestor of the filing-time mainline sha reads
     CHANGED-SINCE(needs-hand-read);
  2. a path with no commit after that sha reads unchanged.
"""

import importlib.util
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "goal-citation-audit.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("_gca", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str, env: dict | None = None) -> str:
    full_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        **(env or {}),
    }
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True, env=full_env,
    )
    return (out.stdout or "").strip()


def _commit(repo: Path, name: str, when: datetime) -> str:
    """Create a file and commit it with a FIXED committer date.

    Content is made unique per commit so a second commit to the same path
    still registers as a change (git would otherwise see 'nothing to
    commit' and exit 1).
    """
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    iso = when.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    stamp = (repo / name).exists()
    (repo / name).write_text(
        f"content of {name} at {iso} (rev {int(stamp)})\n", encoding="utf-8"
    )
    _git(repo, "add", name)
    _git(repo, "commit", "-m", f"touch {name} @ {iso}",
         env={"GIT_COMMITTER_DATE": iso, "GIT_AUTHOR_DATE": iso})
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """A throwaway git repo whose PROJECT_ROOT the audit module reads.

    Returns (mod, repo): the freshly-loaded module with PROJECT_ROOT patched
    to the throwaway repo, and the repo path. Tests MUST use this module —
    reloading it fresh would drop the patch and read the real tree.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    mod = _load_module()
    monkeypatch.setattr(mod, "PROJECT_ROOT", repo)
    return mod, repo


def _audit(mod, description: str, created: datetime) -> dict:
    goal = {
        "id": "g-test",
        "description": description,
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%S"),
        "status": "pending",
    }
    return mod.audit_goal(goal)["citations"][0]


def test_dated_before_filing_but_landed_after_reads_changed(repo):
    """Control 1: the  hazard.

    Commit C1 is dated BEFORE created_at. Commit C2 (a LATER first-parent
    commit, so NOT an ancestor of the anchor) also touches the cited path.
    The anchor is the mainline SHA in force at filing; C1 is dated before
    the filing so C1 is the anchor, and C2 — a later commit — is outside
    the anchor..HEAD range and the verdict must be CHANGED-SINCE. The old
    commit-date comparison read `unchanged` here (last_commit date
    2026-10-29 < created 2026-10-30).
    """
    mod, repo = repo
    created = datetime(2026, 10, 30, 2, 19, 33)
    _commit(repo, "core/scripts/late_landing.py",
            datetime(2026, 10, 29, 21, 33, 41))        # C1 dated BEFORE filing
    _commit(repo, "core/scripts/late_landing.py",
            datetime(2026, 10, 30, 3, 0, 0))          # C2 dated AFTER filing
    entry = _audit(mod, "core/scripts/late_landing.py is the target file.",
                   created)
    assert entry["temporal"] == "CHANGED-SINCE(needs-hand-read)", (
        f"change landing after the filing must read changed, got "
        f"{entry['temporal']!r}"
    )


def test_dated_before_filing_landed_after_via_merge_reads_changed(repo):
    """Control 1b: the FAITHFUL  shape — a non-linear history where
    the touching commit is DATED before the filing but LANDS after it via a
    merge. This is the shape the old commit-date comparison was blind to and
    that a plain linear repo cannot reproduce (in a linear first-parent walk,
    `rev-list --before` returns the newest-dated commit <= created, which is
    HEAD itself when HEAD is already dated before created, so the range is
    empty).

    History: base (dated 2026-10-28, the anchor) on main -> branch feat with
    a commit dated 2026-10-29 touching the path -> main moves (dated
    2026-10-30T03:00) -> merge feat into main (merge dated 2026-10-30T04:00).
    The filing is 2026-10-30T02:19:33. The anchor is base (newest first-parent
    commit <= created on main at that point is the 2026-10-30T03:00 commit,
    but `--before=created` excludes it, so the anchor walks back to base).
    The merge brings feat's 2026-10-29 commit onto main AFTER the filing, so
    `anchor..HEAD` sees it and the verdict must be CHANGED-SINCE. The old
    code compared the path's last commit date (2026-10-29) against created
    (2026-10-30) and read `unchanged` — the dangerous silence.
    """
    mod, repo = repo
    created = datetime(2026, 10, 30, 2, 19, 33)
    # base on main, dated well before created — the anchor candidate.
    _commit(repo, "core/scripts/base.py", datetime(2026, 10, 28, 10, 0, 0))
    # Branch feat, commit dated BEFORE created, touching the path.
    _git(repo, "checkout", "-b", "feat")
    _commit(repo, "core/scripts/late_landing.py",
            datetime(2026, 10, 29, 21, 33, 41))
    # Back to main, move HEAD with a commit dated AFTER created.
    _git(repo, "checkout", "main")
    _commit(repo, "core/scripts/other.py",
            datetime(2026, 10, 30, 3, 0, 0))
    # Merge feat into main — the merge lands AFTER the filing, bringing the
    # 2026-10-29 commit onto main post-filing.
    _git(repo, "merge", "feat", "-m", "merge feat", "--no-ff")
    entry = _audit(mod, "core/scripts/late_landing.py is the target file.",
                   created)
    assert entry["temporal"] == "CHANGED-SINCE(needs-hand-read)", (
        f"dated-before-but-landed-after (merge) must read changed, got "
        f"{entry['temporal']!r}"
    )


def test_no_commit_after_anchor_reads_unchanged(repo):
    """Control 2: a path with no commit after the filing-time sha is
    unchanged — the range anchor..HEAD is empty for it."""
    mod, repo = repo
    created = datetime(2026, 10, 30, 2, 19, 33)
    _commit(repo, "core/scripts/stable.py",
            datetime(2026, 10, 25, 10, 0, 0))
    # A later commit to a DIFFERENT file moves HEAD but not this path.
    _commit(repo, "core/scripts/other.py",
            datetime(2026, 10, 30, 3, 0, 0))
    entry = _audit(mod, "core/scripts/stable.py is the target file.", created)
    assert entry["temporal"] == "unchanged", (
        f"path untouched after the anchor must read unchanged, got "
        f"{entry['temporal']!r}"
    )