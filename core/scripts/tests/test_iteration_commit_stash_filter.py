"""test_iteration_commit_stash_filter.py -  regression test.

Verifies iteration-commit.sh's stash-overlap filter: when a `git stash`
entry contains paths that also appear in the committer's staged set, those
paths are dropped from the commit and a warning names the stash SHA so the
original author can recover under their own signature.

Origin incident: rb-1127 / 3c4a61c4 (2026-05-22). Alpha stashed work at
12:15 (creating stash 92543f81); the LLM later restored files via
`git checkout 92543f81 -- <files>`; bravo's iteration-commit at 12:26 swept
the restored files under bravo's signature in commit 3c4a61c4. Net effect:
alpha's authorship lost. The filter below catches that incident shape by
probing `git stash list` and refusing to commit any path that also lives in
a stash entry.

Cases covered:
  1. Stash entry overlaps committer's staged set -> filtered with warning
  2. No stash present -> filter inactive (existing behavior preserved)
  3. Stash entry exists but no overlap with staged set -> all files included
  4. All staged files filtered by stash -> graceful "nothing to commit" exit

Pattern: subprocess + tempdir + scripted git init. Mirrors
test_iteration_commit_untracked_filter.py.

Cross-references: agents/zeta/reports/g-115-1127-iteration-commit-stash-clobber-analysis.md
Recommendation C; iteration-commit.sh lines ~880-925 (stash-overlap filter block).
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
ITERATION_COMMIT_SH = CORE_SCRIPTS / "iteration-commit.sh"

PROJECT_TMP = SCRIPT_DIR / "_tmp_iteration_commit_stash_test"


def _to_bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402


def _run_bash(args, env=None, cwd=None):
    cmd = [GIT_BASH] + [_to_bash_path(a) for a in args]
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(
        cmd, env=full_env, cwd=cwd,
        capture_output=True, text=True, timeout=30,
    )


def _setup_repo(tmpdir: Path) -> Path:
    """Initialize a minimal git repo with alpha+echo agent dirs."""
    repo = tmpdir / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=10)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    (repo / "agents").mkdir()
    for a in ("alpha", "echo"):
        d = repo / "agents" / a
        d.mkdir()
        (d / "self.md").write_text(f"# {a}\n")
    core_scripts = repo / "core" / "scripts"
    core_scripts.mkdir(parents=True)
    (core_scripts / ".gitkeep").write_text("")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    return repo


def _shim_iteration_commit(tmpdir: Path) -> Path:
    """Copy iteration-commit.sh into tmpdir; the cross-agent uncommitted
    filter is sensitive to claimed_at — we don't seed a team-state shim
    because the stash-overlap filter is orthogonal to that flow. With no
    team-state shim present, team-state-read.sh sibling lookup falls back
    to "no claimed_at" which deactivates the cross-agent filter — exactly
    what we want for this isolated test.
    """
    shim_dir = tmpdir / "scripts"
    shim_dir.mkdir()
    target = shim_dir / "iteration-commit.sh"
    target.write_bytes(ITERATION_COMMIT_SH.read_bytes())
    target.chmod(0o755)
    # iteration-commit.sh sources _python_launcher.sh beside itself ().
    launcher = ITERATION_COMMIT_SH.parent / "_python_launcher.sh"
    (shim_dir / launcher.name).write_bytes(launcher.read_bytes())
    # Mock team-state-read.sh to return null (no in_flight claimed_at) so
    # the cross-agent mtime filter is fail-open. This isolates the
    # stash-overlap filter as the only active filter for these tests.
    shim = shim_dir / "team-state-read.sh"
    shim.write_text("#!/usr/bin/env bash\necho 'null'\nexit 0\n")
    shim.chmod(0o755)
    return target


def _stash_files(repo: Path, paths: list[str]) -> str:
    """Create + stash the given files. Returns the stash SHA."""
    for p in paths:
        target = repo / p
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# stash content for {p}\n")
    # Track them so stash will pick them up
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    # Stash with -u (include untracked) — but we already added, so plain stash works
    subprocess.run(["git", "stash", "push", "-m", "WIP test stash"],
                   cwd=repo, check=True)
    # Get the SHA
    result = subprocess.run(
        ["git", "stash", "list", "--format=%H"],
        cwd=repo, capture_output=True, text=True, check=True,
    )
    sha = result.stdout.strip().split("\n")[0]
    assert len(sha) == 40, f"Expected 40-char SHA, got: {sha!r}"
    return sha


def _restore_from_stash(repo: Path, sha: str, paths: list[str]):
    """Restore files from a stash SHA without popping (mimics rb-1127 flow)."""
    subprocess.run(
        ["git", "checkout", sha, "--"] + paths,
        cwd=repo, check=True,
    )


def test_stash_overlap_filters_matching_files():
    """Files in stash AND in committer's staged set -> filtered; other own
    files survive and appear in the stage list."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # Alpha stashes one file
        stash_paths = ["core/scripts/alpha-feature.py"]
        sha = _stash_files(repo, stash_paths)
        _restore_from_stash(repo, sha, stash_paths)

        # Echo's OWN edit on a different path — must survive the filter so the
        # dry-run actually reaches the stage-list output. Without this, the
        # script short-circuits via the "all candidate files filtered" branch.
        own = repo / "core" / "scripts" / "echo-own.py"
        own.write_text("# echo own work — not in any stash\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-01", "--title", "Apply: test",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (stash-overlap)" in combined, (
            f"Expected stash-overlap filter to catch alpha-feature.py. "
            f"stderr={result.stderr!r} stdout={result.stdout!r}"
        )
        assert "alpha-feature.py" in combined, (
            f"Filtered file path missing in output. stderr={result.stderr!r}"
        )
        assert sha[:8] in combined, (
            f"Stash SHA prefix should appear in warning for recovery. "
            f"stderr={result.stderr!r}"
        )
        # Dry-run stage list MUST be reached now (echo-own survives)
        assert "files to stage (git add):" in result.stdout, (
            f"Dry-run header missing. stdout={result.stdout!r}"
        )
        # Own file appears in the stage list
        assert "echo-own.py" in result.stdout, (
            f"Echo's own file should be staged. stdout={result.stdout!r}"
        )
        # Filtered file MUST NOT appear in the stage list (stdout, not stderr)
        assert "alpha-feature.py" not in result.stdout, (
            f"alpha-feature.py should NOT appear in stdout stage list. "
            f"stdout={result.stdout!r}"
        )


def test_no_stash_present_no_filter_fires():
    """No stash entries -> filter inactive, all files staged normally."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # Just add a file (no stash)
        target = repo / "core" / "scripts" / "echo-feature.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# echo own work\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-02", "--title", "Apply: test",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (stash-overlap)" not in combined, (
            f"Filter should NOT fire when no stash present. "
            f"stderr={result.stderr!r}"
        )
        # File should appear in stage list
        assert "echo-feature.py" in result.stdout, (
            f"File should be staged. stdout={result.stdout!r}"
        )


def test_stash_present_but_no_overlap_all_included():
    """Stash exists but its paths don't overlap committer's set -> all included."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # Alpha stashes work on path X
        _stash_files(repo, ["core/scripts/alpha-stashed.py"])
        # (intentionally do NOT restore — the stashed file isn't in the working tree)

        # Echo edits a DIFFERENT path
        target = repo / "core" / "scripts" / "echo-feature.py"
        target.write_text("# echo own work\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-03", "--title", "Apply: test",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (stash-overlap)" not in combined, (
            f"Filter should NOT fire when paths don't overlap. "
            f"stderr={result.stderr!r}"
        )
        assert "echo-feature.py" in result.stdout, (
            f"Echo's own file should be staged. stdout={result.stdout!r}"
        )


def test_all_staged_files_stash_filtered_exits_clean():
    """When EVERY staged file matches a stash entry, graceful no-op exit."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        stash_paths = ["core/scripts/only-stashed-file.py"]
        sha = _stash_files(repo, stash_paths)
        _restore_from_stash(repo, sha, stash_paths)

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-04", "--title", "Apply: test",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (stash-overlap)" in combined, (
            f"Expected stash filter to fire. stderr={result.stderr!r}"
        )
        assert "all candidate files filtered by stash-overlap" in combined, (
            f"Expected nothing-to-commit exit message. "
            f"stderr={result.stderr!r}"
        )
        assert result.returncode == 0, (
            f"Expected clean exit (rc=0), got rc={result.returncode}. "
            f"stderr={result.stderr!r}"
        )


# ---------------------------------------------------------------------------
# : the INVERSION. A partner stashed the committer's OWN work to
# clear the shared tree; the stash holds the committer's work. The old filter
# dropped precisely the files being recovered, on every retry, and its hint
# (`git checkout <stash-sha> -- <path>`) silently reverts upstream work that
# landed at the same anchor after the stash. The tests below pin both
# directions the goal's verification outcomes demand.
# ---------------------------------------------------------------------------


def _seed_own_log(repo: Path, agent: str, paths: list[str]):
    """Seed the committer's OWN session/uncommitted-edits.jsonl (the
    per-edit SSOT, g-115-828) with a fresh entry per path. A filtered path
    present here PROVES the committer authored it — the inversion signal."""
    session = repo / "agents" / agent / "session"
    session.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    lines = [
        json.dumps({"file": p, "edit_ts": ts, "mtime": time.time()})
        for p in paths
    ]
    (session / "uncommitted-edits.jsonl").write_text("\n".join(lines) + "\n")


def _stash_with_message(repo: Path, paths: list[str], message: str) -> str:
    """Like _stash_files but with a custom stash message (needed for the
    provisioning-label case)."""
    for p in paths:
        target = repo / p
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# stash content for {p}\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "stash", "push", "-m", message], cwd=repo, check=True)
    result = subprocess.run(
        ["git", "stash", "list", "--format=%H"],
        cwd=repo, capture_output=True, text=True, check=True,
    )
    sha = result.stdout.strip().split("\n")[0]
    assert len(sha) == 40
    return sha


def test_owner_recovery_override_retains_file_and_is_audited():
    """Direction 1 (owner recovery): with --override-stash-overlap and a
    justification, the stash-overlapping file IS committed (not dropped),
    the audit is recorded (stderr + output JSON stash_override field), and
    the stash stays INTACT — recovery is re-staging, never a drop."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # A partner stashed echo's work; echo restores it to recover.
        target = repo / "core" / "scripts" / "echo-recovery.py"
        sha = _stash_with_message(repo, [str(Path("core/scripts/echo-recovery.py"))],
                                  "partner: clearing shared tree")
        _restore_from_stash(repo, sha, ["core/scripts/echo-recovery.py"])
        _seed_own_log(repo, "echo", ["core/scripts/echo-recovery.py"])

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-6267", "--title", "Apply: recover",
             "--outcome", "deep", "--repo", str(repo),
             "--override-stash-overlap",
             "recovery: echo's own work a partner stashed (own-log hit)"],
            env={"MIND_AGENT": "echo"},
        )
        assert result.returncode == 0, (
            f"Override commit failed. rc={result.returncode} "
            f"stderr={result.stderr!r}")
        combined = result.stderr + result.stdout
        # The audit line, with the justification, on stderr.
        assert "AUDIT (g-115-6267 stash-overlap override)" in result.stderr, (
            f"Expected the audit line. stderr={result.stderr!r}")
        assert "recovery: echo's own work a partner stashed (own-log hit)" in combined
        assert "the stash stays intact" in combined
        # The file was COMMITTED under the committer's signature. (The own-log
        # seed file under agents/echo/session/ legitimately stages too — assert
        # the recovery file by membership, not exact list.)
        last_json = result.stdout.strip().splitlines()[-1]
        rec = json.loads(last_json)
        assert "core/scripts/echo-recovery.py" in rec["files_committed"], rec
        # Audited in the JSON too: justification + count.
        assert rec["stash_override"] is not None, rec
        assert rec["stash_override"]["files_overridden"] == 1, rec
        assert "own work" in rec["stash_override"]["justification"], rec
        # AND the stash entry still exists — the filter NEVER drops a stash.
        remaining = subprocess.run(
            ["git", "stash", "list", "--format=%H"],
            cwd=repo, capture_output=True, text=True, check=True,
        ).stdout.strip().splitlines()
        assert sha in remaining, (
            f"The stash was dropped by the override — recovery must NOT "
            f"destroy the recovery pointer. remaining={remaining!r}")


def test_override_with_empty_justification_is_refused():
    """An unattributed override is the un-ownable case the flag exists to
    make ownable: a whitespace-only justification is a usage error (rc=1),
    not an audited action (g-115-11148 empty-id refusal pattern)."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)
        # An uncommitted change so the run reaches the stash block.
        (repo / "core" / "scripts" / "pending.py").write_text("# x\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-6267b", "--title", "Apply: x",
             "--outcome", "deep", "--repo", str(repo),
             "--override-stash-overlap", "   "],
            env={"MIND_AGENT": "echo"},
        )
        assert result.returncode == 1, (
            f"Whitespace-only justification must be refused, "
            f"got rc={result.returncode}. stderr={result.stderr!r}")
        assert "empty (whitespace-only) justification" in result.stderr, (
            result.stderr)


def test_hint_suppressed_when_bare_checkout_would_revert_upstream():
    """Direction 2 (the hint is correct or ABSENT): upstream moved at the
    same anchor after the stash. The bare-checkout remedy is NOT printed for
    this path — printing a wrong remedy with authority is the measured
    incident (512 lines of a partner's landed work reverted). A 3-way
    reconcile is suggested instead."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        f = "core/scripts/diverged.py"
        (repo / f).write_text("# v1\n")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "v1"], cwd=repo, check=True)
        # Stash captures the wip version of the file.
        (repo / f).write_text("# v2-wip\n")
        subprocess.run(["git", "stash", "push", "-m", "wip", "--", f],
                       cwd=repo, capture_output=True, text=True, check=True)
        # Upstream then LANDS a different version at the same anchor.
        (repo / f).write_text("# v3-landed\n")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "v3 landed"], cwd=repo, check=True)
        sha = subprocess.run(
            ["git", "stash", "list", "--format=%H"],
            cwd=repo, capture_output=True, text=True, check=True,
        ).stdout.strip().splitlines()[0]
        # Recover the stashed version — the filter now must fire on it.
        _restore_from_stash(repo, sha, [f])

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-6267c", "--title", "Apply: recover",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )
        combined = result.stderr + result.stdout
        assert "filtered (stash-overlap)" in combined, (
            f"Filter should fire on the restored file. "
            f"stderr={result.stderr!r}")
        # The divergent path must CARRY the danger, not the remedy.
        assert "DO NOT use bare" in combined, (
            f"Expected the divergent-upstream warning. stderr={result.stderr!r}")
        assert "REVERT landed work" in combined, (
            f"Expected the regression explanation. stderr={result.stderr!r}")
        assert "git apply --3way" in combined, (
            f"Expected the 3-way reconcile remedy. stderr={result.stderr!r}")
        # The safe-variant hint must NOT be printed for this path.
        assert "original author recovers via:" not in combined, (
            f"The bare-checkout hint is wrong for a diverged path. "
            f"combined={combined!r}")


def test_hint_printed_when_bare_checkout_is_safe():
    """The CONTROL: the stash holds a file ABSENT from HEAD. Nothing can be
    regressed by restoring it — here the bare-checkout hint IS printed
    (correct-or-absent means 'correct', not 'never')."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        f = "core/scripts/newfile.py"   # absent from HEAD
        sha = _stash_with_message(repo, [f], "wip newfile")
        _restore_from_stash(repo, sha, [f])

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-6267d", "--title", "Apply: recover",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )
        combined = result.stderr + result.stdout
        assert "filtered (stash-overlap)" in combined, (
            f"Filter should fire. stderr={result.stderr!r}")
        assert "original author recovers via: git checkout" in combined, (
            f"For a HEAD-absent path the bare checkout IS safe and must be "
            f"said. combined={combined!r}")
        assert "DO NOT use bare" not in combined


def test_loud_orphan_stash_names_stash_age_stores_and_remedy():
    """The ZDS third ownership case: a provisioning-labelled stash (and/or
    >=7d old) intersecting live-store paths must be LOUD — name the stash,
    the stores dropped, and the archive-then-drop remedy. The generic
    partner-work HINT is exactly the surface that hid the 8-store incident."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        store = "world/aspirations.jsonl"
        (repo / "world").mkdir(exist_ok=True)
        (repo / store).write_text('{"status": "active"}\n')
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "store v1"], cwd=repo, check=True)
        # A provisioning-labelled stash touching the live store.
        (repo / store).write_text('{"status": "provisioning"}\n')
        sha = _stash_with_message(repo, [store], "clone-sanitize: donor residue")
        _restore_from_stash(repo, sha, [store])

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-6267e", "--title", "Apply: x",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )
        combined = result.stderr + result.stdout
        assert "LOUD: ORPHAN STASH INTERSECTS LIVE STORES" in result.stderr, (
            f"Expected the loud orphan-stash block. stderr={result.stderr!r}")
        assert sha[:8] in combined, "The stash sha8 must be named"
        assert "clone-sanitize: donor residue" in combined, \
            "The provisioning label must be named"
        assert store in combined, "The dropped live store must be named"
        assert "git stash drop" in combined, \
            "The remedy must be archive-THEN-drop"
        assert "^3" in combined, \
            ("The archive recipe must capture the untracked parent — "
             "tracked-only `git stash show -p` is the measured miss")


def test_partner_work_direction_still_blocked_with_ownership_aware_warn():
    """rb-1127 direction (control for the override): a staged file that is
    NOT in the committer's own-log and overlaps a stash is STILL dropped.
    The warning must not assume the stashed work is the committer's."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        f = "core/scripts/partner-work.py"
        sha = _stash_with_message(repo, [f], "partner wip")
        _restore_from_stash(repo, sha, [f])
        # NO own-log entry for echo — this is partner work.
        # A control file so the dry-run reaches the stage-list output (a
        # run whose ONLY file is filtered exits "nothing to commit" first).
        (repo / "core" / "scripts" / "echo-own.py").write_text("# echo own\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-6267f", "--title", "Apply: x",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "echo"},
        )
        combined = result.stderr + result.stdout
        assert "filtered (stash-overlap)" in combined, (
            f"rb-1127: partner work overlapping a stash must still be "
            f"dropped. stderr={result.stderr!r}")
        # The file must NOT reach the stage list; the control must.
        assert "files to stage (git add):" in result.stdout, result.stdout
        assert "echo-own.py" in result.stdout, result.stdout
        assert f not in result.stdout, (
            f"Partner work must not be staged. stdout={result.stdout!r}")
        # The ownership-aware WARN: ownership NOT assumed, and no
        # own-log-inversion note (echo never recorded this path).
        assert "Ownership of the stashed work is NOT assumed" in combined
        assert "this may be YOUR work a partner stashed" not in combined, (
            f"The inversion note must fire only on an own-log hit. "
            f"combined={combined!r}")
