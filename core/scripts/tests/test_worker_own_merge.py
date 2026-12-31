"""test_worker_own_merge.py — coverage for worker-own-merge.sh ().

Black-box subprocess tests against HERMETIC tmp git repos (bare origin + clone).
Never touches the real repo's remotes, never hits the network (file:// clones).

Scenarios:
  1. Clean merge (no conflicts)   → exit 0, OWN-MERGE CLEAN
  2. Framework-only conflicts     → exit 2 RESOLVE, then continue → exit 0 DONE
  3. Shared-store conflict (agents/**)  → exit 1 REFUSED
  4. Abort cancels an in-progress merge → exit 0, no MERGE_HEAD
  5. Continue with conflict markers still present → exit 1 REFUSED
  6. Missing worker context → exit 1 REFUSED
  7. Start while merge in progress → exit 1 REFUSED
  8. Carrier ahead of HEAD (HEAD moved back) → folded in, then origin/main, exit 0
  9. Continue ignores markdown "=======" in non-conflict file
 10. OWN_MERGE_PATHS written at RESOLVE and removed after DONE/abort
 11. Scoped tests INCONCLUSIVE → continue logs the runner's counts and commits
 12. origin/main unchanged after every operation
 13. A commit another seat pushed onto the slot → folded in, origin/main merged, carrier pushed
 14. That commit already merged origin/main (the measured shape) → folded, nothing left to merge
 15. A fold that conflicts → exit 2 naming the file; continue commits it AND merges origin/main
 16. abort on a conflicting fold → checkout as it was; start reaches the same RESOLVE again
 17. A fold that conflicts on a shared store → exit 1 REFUSED, merge aborted
 18. origin/main already merged → exit 0, carrier pushed (no "nothing to commit" failure)
 19. The slot moves again during the fold → exit 1 naming the next step; the next start lands it
 20. A fold that would drop append-only ledger rows → exit 1 before anything is merged
 21. A dirty-tree overlap on a shared store with a merge driver wired → names ONLY the blocking path, prints a
     pathspec-limited commit in the git-drift probe's self-heal subject; following it lets start go through (g-115-14936)
 22. The same overlap on an UNTRACKED store file origin also added: committed when a driver is wired, escalated when none is
 23. A custom driver counts as wired only when both legs (attribute and .git/config) are present
 24. A non-store overlap routes to clear-leftovers, never to the store commit
 25. A dirty experiential index origin/main also rewrote (g-378-19573): the printed commit lets start finish with the
     newer copy; without the route start offers only the escalation
 26. A rebase left in the checkout → start clears it: under a branch it goes on to the merge; stopped half way it
     keeps the tree and exits 1 naming the switch back; an autostash is kept; a git am is left alone

Guards exercised:
  - guard-1023: merge, never rebase (verified: no 'rebase' in a normal run's stdout/stderr; 26 only ever quits one)
  - guard-5768: carrier ref resolved via ls-remote (the script does this internally)
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from git_attributes_block import release_lines  # noqa: E402

OWN_MERGE_SH = CORE_SCRIPTS / "worker-own-merge.sh"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=60,
    )


def _must(repo: Path, *args: str) -> str:
    r = _git(repo, *args)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"
    return r.stdout.strip()


def _commit_file(repo: Path, rel: str, content: str, msg: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _must(repo, "add", rel)
    _must(repo, "commit", "-q", "-m", msg, "--", rel)


def _tip(repo: Path, ref: str = "HEAD") -> str:
    return _must(repo, "rev-parse", ref)


def _setup_repos(tmp_path: Path):
    """Create bare origin + worker clone with a base commit on main."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(origin)],
        capture_output=True, text=True, check=True,
    )
    worker = tmp_path / "worker"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(worker)],
        capture_output=True, text=True, check=True,
    )
    _must(worker, "config", "user.name", "test-worker")
    _must(worker, "config", "user.email", "worker@test.local")

    # Seed commit so main exists on origin.
    _commit_file(worker, "base.txt", "base\n", "base commit")
    _must(worker, "push", "-q", "-u", "origin", "main")

    return origin, worker


def _run_own_merge(
    repo: Path,
    subcmd: str,
    *,
    agent: str = "test-agent",
    sid: str = "sid-001",
    env_extra: dict | None = None,
    script: Path = OWN_MERGE_SH,
    args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    """Run worker-own-merge.sh with the given subcommand."""
    env = {
        **os.environ,
        "MIND_AGENT": agent,
        "MIND_SID": sid,
        "WORKER_OWN_MERGE_REPO": str(repo),
        # Disable tree-lock (no tree-lock.sh in tmp repos).
        "WORKER_OWN_MERGE_TIMEOUT_S": "30",
        # Override STORAGE_BACKEND to avoid daemon dependency.
        "STORAGE_BACKEND": "local",
    }
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [BASH, str(script), subcmd, *args],
        capture_output=True, text=True, timeout=120,
        env=env,
    )


def _push_carrier(repo: Path, origin: Path, agent: str = "test-agent",
                  sid: str = "sid-001") -> None:
    """Push the worker's HEAD to its carrier ref on origin."""
    wref = f"refs/workers/{agent}/{sid}"
    _must(repo, "push", str(origin), f"HEAD:{wref}")


def _origin_main_sha(origin: Path) -> str:
    """Return the SHA of refs/heads/main on the bare origin."""
    r = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "refs/heads/main"],
        capture_output=True, text=True, timeout=10,
    )
    assert r.returncode == 0, f"could not resolve origin main: {r.stderr}"
    return r.stdout.strip()


def _gitdir(repo: Path) -> Path:
    d = Path(_must(repo, "rev-parse", "--git-dir"))
    if not d.is_absolute():
        d = repo / d
    return d


def _advance_main_on_origin(origin: Path, tmp_path: Path, file_rel: str,
                            content: str, msg: str) -> None:
    """Make a commit on origin/main by cloning, committing, and pushing."""
    import tempfile
    # A fresh (empty) clone dir per call: removing the previous clone fails on Windows, where git's
    # object files are read-only (PermissionError, WinError 5).
    scratch = Path(tempfile.mkdtemp(prefix="scratch-clone-", dir=tmp_path))
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(scratch)],
        capture_output=True, text=True, check=True,
    )
    _must(scratch, "config", "user.name", "test-main-author")
    _must(scratch, "config", "user.email", "main@test.local")
    _commit_file(scratch, file_rel, content, msg)
    _must(scratch, "push", "-q", "origin", "main")


def _carrier_sha(origin: Path, agent: str = "test-agent", sid: str = "sid-001") -> str:
    """Return the SHA the worker's carrier ref (its slot) holds on the bare origin."""
    r = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", f"refs/workers/{agent}/{sid}"],
        capture_output=True, text=True, timeout=10,
    )
    assert r.returncode == 0, f"could not resolve the carrier ref: {r.stderr}"
    return r.stdout.strip()


def _is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return _git(repo, "merge-base", "--is-ancestor", older, newer).returncode == 0


def _other_seat_at_carrier(origin: Path, tmp_path: Path, agent: str = "test-agent",
                           sid: str = "sid-001") -> Path:
    """A second clone (another seat) checked out, detached, at the worker's slot."""
    import tempfile
    seat = Path(tempfile.mkdtemp(prefix="other-seat-", dir=tmp_path))
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(seat)],
        capture_output=True, text=True, check=True,
    )
    _must(seat, "config", "user.name", "other-seat")
    _must(seat, "config", "user.email", "seat@test.local")
    _must(seat, "fetch", "-q", "origin", f"refs/workers/{agent}/{sid}")
    _must(seat, "checkout", "-q", "--detach", "FETCH_HEAD")
    return seat


def _other_seat_pushes_onto_carrier(origin: Path, tmp_path: Path, file_rel: str | None,
                                    content: str, msg: str) -> str:
    """Another seat adds one commit to the worker's slot and pushes it back (a fast-forward, so
    no force): the worker's checkout now LACKS a commit its own slot holds. file_rel=None makes
    that commit a merge of origin/main, the shape measured on two boxes (g-378-18853).
    Returns the slot's new tip."""
    seat = _other_seat_at_carrier(origin, tmp_path)
    if file_rel is None:
        _must(seat, "merge", "-q", "--no-ff", "-m", msg, "origin/main")
    else:
        _commit_file(seat, file_rel, content, msg)
    _must(seat, "push", "-q", "origin", "HEAD:refs/workers/test-agent/sid-001")
    return _tip(seat)


def _worker_with_a_foreign_commit_on_its_slot(tmp_path, foreign_rel, foreign_content,
                                              local_rel, local_content):
    """The worker pushes its slot, another seat pushes one commit onto it, and the worker
    commits on, unaware. Returns (origin, worker, the slot's tip)."""
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/w1.sh", "#!/bin/bash\necho w1\n", "worker: w1.sh")
    _push_carrier(worker, origin)
    foreign = _other_seat_pushes_onto_carrier(origin, tmp_path, foreign_rel, foreign_content,
                                              "other seat: a commit on the worker's slot")
    _commit_file(worker, local_rel, local_content, "worker: a local commit the slot lacks")
    return origin, worker, foreign


# --------------------------------------------------------------------------- #
# 1. Clean merge (no conflicts) → exit 0, OWN-MERGE CLEAN
# --------------------------------------------------------------------------- #
def test_clean_merge(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Worker commits on a framework file.
    _commit_file(worker, "core/scripts/example.sh", "#!/bin/bash\necho worker\n",
                 "worker: add example.sh")
    # Push worker's carrier ref.
    _push_carrier(worker, origin)

    # Advance origin/main on a DIFFERENT file (no conflict).
    _advance_main_on_origin(origin, tmp_path, "core/scripts/other.sh",
                            "#!/bin/bash\necho main\n", "main: add other.sh")

    main_before = _origin_main_sha(origin)

    # Worker is now behind origin/main but no conflict.
    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected clean merge (rc=0), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE CLEAN" in r.stderr

    # Verify: worker HEAD is a merge commit with both parents.
    parents = _must(worker, "log", "--format=%P", "-1").split()
    assert len(parents) == 2, f"expected merge commit with 2 parents, got {parents}"

    # Verify: no rebase (guard-1023).
    assert "rebase" not in r.stderr.lower()
    assert "rebase" not in r.stdout.lower()

    # Verify: origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 2. Framework-only conflicts → exit 2 RESOLVE, then continue → exit 0 DONE
# --------------------------------------------------------------------------- #
def test_framework_conflict_resolve_continue(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Both sides edit the same framework file.
    _commit_file(worker, "core/scripts/shared.sh", "#!/bin/bash\necho worker-version\n",
                 "worker: edit shared.sh")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/scripts/shared.sh",
                            "#!/bin/bash\necho main-version\n", "main: edit shared.sh")

    main_before = _origin_main_sha(origin)

    # Start → should get RESOLVE (exit 2).
    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE RESOLVE" in r.stderr
    assert "core/scripts/shared.sh" in r.stderr

    # Verify: MERGE_HEAD exists.
    gd = _gitdir(worker)
    assert (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should exist after RESOLVE"

    # Verify: OWN_MERGE_PATHS written with the conflicted path.
    omp = gd / "OWN_MERGE_PATHS"
    assert omp.exists(), "OWN_MERGE_PATHS should exist after RESOLVE"
    omp_content = omp.read_text(encoding="utf-8")
    assert "core/scripts/shared.sh" in omp_content

    # Resolve the conflict manually: pick worker's version.
    conflict_file = worker / "core/scripts/shared.sh"
    conflict_file.write_text("#!/bin/bash\necho merged-version\n",
                             encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/shared.sh")

    # Continue → should succeed (exit 0).
    r2 = _run_own_merge(worker, "continue")
    assert r2.returncode == 0, f"expected DONE (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "OWN-MERGE DONE" in r2.stderr

    # MERGE_HEAD should be gone.
    assert not (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should be gone after DONE"

    # OWN_MERGE_PATHS should be removed after DONE.
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after DONE"

    # Verify: no rebase (guard-1023).
    for r_check in (r, r2):
        assert "rebase" not in r_check.stderr.lower()
        assert "rebase" not in r_check.stdout.lower()

    # Verify: origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 3. Shared-store conflict (agents/**) → exit 1 REFUSED
# --------------------------------------------------------------------------- #
def test_shared_store_conflict_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Both sides edit the same agents/** file.
    _commit_file(worker, "agents/alpha/aspirations.jsonl",
                 '{"id":"asp-1","status":"active"}\n',
                 "worker: edit aspirations")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "agents/alpha/aspirations.jsonl",
                            '{"id":"asp-1","status":"completed"}\n',
                            "main: edit aspirations")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE REFUSED" in r.stderr
    assert "shared-store" in r.stderr.lower()

    # Verify: merge was aborted (no MERGE_HEAD).
    gd = _gitdir(worker)
    assert not (gd / "MERGE_HEAD").exists(), "merge should have been aborted"

    # Verify: origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 3b. Dirty-tree overlap: refused, with the blocking files and the remedy named ()
# --------------------------------------------------------------------------- #
def test_dirty_tree_overlap_names_the_blocking_files_and_the_remedy(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/overlap.sh", "#!/bin/bash\necho one\n", "worker: add overlap.sh")
    _must(worker, "push", "-q", "origin", "main")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/overlap.sh", "#!/bin/bash\necho upstream\n", "main: change overlap.sh")

    # An UNCOMMITTED local edit to the same file: git refuses the merge itself, with no unmerged paths.
    (worker / "core/scripts/overlap.sh").write_text("#!/bin/bash\necho local\n", encoding="utf-8", newline="\n")

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "dirty-tree overlap" in r.stderr, r.stderr
    assert "core/scripts/overlap.sh" in r.stderr, r.stderr
    assert "git commit -m" in r.stderr and "Remedy" in r.stderr, r.stderr
    assert not (_gitdir(worker) / "MERGE_HEAD").exists()
    # The local edit is untouched: the refusal commits and stashes nothing.
    assert "echo local" in (worker / "core/scripts/overlap.sh").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# 3c. Dirty-tree overlap: the remedy by path class ()
# --------------------------------------------------------------------------- #
def _self_heal_subject_grep() -> str:
    """The git-drift probe's non-work subject grep (a git BASIC regex), read from its one definition."""
    src = (CORE_SCRIPTS / "agent-watchdog.py").read_text(encoding="utf-8")
    m = re.search(r'^_SELF_HEAL_SUBJECT_GREP = r"([^"\n]+)"', src, re.M)
    assert m, "the git-drift probe's self-heal subject grep moved: update this reader"
    return m.group(1)


# The store commit start prints. The other remedy's `git add -- <path> && git commit -m '<message>'` line never opens its
# subject with chore(, so this does not match it.
_SELF_HEAL_COMMIT = re.compile(
    r"git add -- (?P<add>\S.*?) && git commit -m '(?P<msg>chore\([^']*)' -- (?P<spec>\S.*?)\s*$", re.M)


def _follow_printed_commit(worker: Path, stderr: str):
    """Run the store commit exactly as start printed it. Returns its subject."""
    m = _SELF_HEAL_COMMIT.search(stderr)
    assert m, f"start printed no store commit:\n{stderr}"
    assert m.group("add") == m.group("spec"), "the add and the commit pathspec must name the same paths"
    done = subprocess.run([BASH, "-c", m.group(0)], cwd=worker, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return m.group("msg")


def _store_ledger_overlap(tmp_path, attributes):
    """An own ledger that is tracked and dirty on a file origin/main also changed, plus a partner ledger that is
    dirty but untouched upstream. attributes: the .gitattributes text that routes the ledgers, or None."""
    origin, worker = _setup_repos(tmp_path)
    if attributes is not None:
        _commit_file(worker, ".gitattributes", attributes, "worker: merge attributes")
    _commit_file(worker, "agents/test-agent/aspirations.jsonl", '{"id":"g-1"}\n', "worker: own ledger")
    _commit_file(worker, "agents/partner/aspirations.jsonl", '{"id":"p-1"}\n', "worker: partner ledger")
    _must(worker, "push", "-q", "origin", "main")
    _advance_main_on_origin(origin, tmp_path, "agents/test-agent/aspirations.jsonl",
                            '{"id":"g-1"}\n{"id":"g-up"}\n', "main: own ledger row")
    (worker / "agents/test-agent/aspirations.jsonl").write_text('{"id":"g-1"}\n{"id":"g-local"}\n', encoding="utf-8", newline="\n")
    (worker / "agents/partner/aspirations.jsonl").write_text('{"id":"p-1"}\n{"id":"p-local"}\n', encoding="utf-8", newline="\n")
    return origin, worker


def _untracked_store_clash(tmp_path, attributes):
    """origin/main adds a store file this checkout also holds, untracked: git's 'untracked working tree files would be
    overwritten' class. attributes: the .gitattributes text, or None."""
    origin, worker = _setup_repos(tmp_path)
    if attributes is not None:
        _commit_file(worker, ".gitattributes", attributes, "worker: merge attributes")
        _must(worker, "push", "-q", "origin", "main")
    _advance_main_on_origin(origin, tmp_path, "agents/test-agent/health/2026-12-01.jsonl", '{"row":"up"}\n', "main: health row")
    p = worker / "agents/test-agent/health/2026-12-01.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"row":"local"}\n', encoding="utf-8", newline="\n")
    return origin, worker


def test_dirty_overlap_names_only_the_blocking_store_path_and_following_the_remedy_lets_start_go_through(tmp_path):
    origin, worker = _store_ledger_overlap(tmp_path, "agents/*/aspirations.jsonl merge=union\n")
    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "dirty-tree overlap" in r.stderr, r.stderr
    assert "agents/test-agent/aspirations.jsonl" in r.stderr, r.stderr
    # The named refusal takes the generic arm's place (outcome 1 of : "instead of the generic arm").
    assert "no unmerged paths reported" not in r.stderr, r.stderr
    # A store path is offered the commit and never the clear route: clear-leftovers refuses agents/**, and a clear drops a
    # partner's state. The refusal ends on the step that follows the remedy.
    assert "clear-leftovers" not in r.stderr, r.stderr
    assert "Then run start again" in r.stderr, r.stderr
    # The partner's ledger is dirty too, but the merge does not touch it: it is no part of the blocking set or the remedy.
    assert "agents/partner/aspirations.jsonl" not in r.stderr, r.stderr
    assert not (_gitdir(worker) / "MERGE_HEAD").exists()

    subject = _follow_printed_commit(worker, r.stderr)
    # The commit holds the one blocking path and nothing else; the partner's edit is still uncommitted.
    shown = [ln for ln in _must(worker, "show", "--name-only", "--format=%s", "HEAD").splitlines() if ln]
    assert shown == [subject, "agents/test-agent/aspirations.jsonl"], shown
    assert "agents/partner/aspirations.jsonl" in _must(worker, "status", "--porcelain")
    # The printed subject is one the git-drift probe counts as no work.
    counted = _must(worker, "log", "--format=%s", f"--grep={_self_heal_subject_grep()}", "-n", "5").splitlines()
    assert subject in counted, (subject, counted)

    r2 = _run_own_merge(worker, "start")
    assert r2.returncode == 0 and "OWN-MERGE CLEAN" in r2.stderr, r2.stderr
    rows = (worker / "agents/test-agent/aspirations.jsonl").read_text(encoding="utf-8")
    assert '"g-local"' in rows and '"g-up"' in rows, rows
    assert '"p-local"' in (worker / "agents/partner/aspirations.jsonl").read_text(encoding="utf-8")


def test_untracked_store_file_origin_also_added_is_committed_when_a_driver_is_wired(tmp_path):
    origin, worker = _untracked_store_clash(tmp_path, "agents/*/health/*.jsonl merge=union\n")
    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "agents/test-agent/health/2026-12-01.jsonl" in r.stderr, r.stderr
    _follow_printed_commit(worker, r.stderr)
    r2 = _run_own_merge(worker, "start")
    assert r2.returncode == 0 and "OWN-MERGE CLEAN" in r2.stderr, r2.stderr
    rows = (worker / "agents/test-agent/health/2026-12-01.jsonl").read_text(encoding="utf-8")
    assert '"local"' in rows and '"up"' in rows, rows


def test_untracked_store_file_origin_also_added_is_escalated_when_no_driver_is_wired(tmp_path):
    origin, worker = _untracked_store_clash(tmp_path, None)
    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "agents/test-agent/health/2026-12-01.jsonl" in r.stderr, r.stderr
    assert "NO merge driver wired" in r.stderr and "merge-wedge" in r.stderr, r.stderr
    # Neither a commit (it would meet an add/add start refuses on a store) nor a clear (it drops a partner's state).
    assert _SELF_HEAL_COMMIT.search(r.stderr) is None, r.stderr
    assert "clear-leftovers" not in r.stderr, r.stderr
    assert (worker / "agents/test-agent/health/2026-12-01.jsonl").read_text(encoding="utf-8") == '{"row":"local"}\n'


@pytest.mark.parametrize("driver_in_config", [False, True])
def test_a_custom_merge_driver_counts_as_wired_only_when_both_legs_are_present(tmp_path, driver_in_config):
    origin, worker = _store_ledger_overlap(tmp_path, "agents/*/aspirations.jsonl merge=ayoai-ledger\n")
    if driver_in_config:
        _must(worker, "config", "merge.ayoai-ledger.driver", "true")
    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert (_SELF_HEAL_COMMIT.search(r.stderr) is not None) == driver_in_config, r.stderr
    assert ("NO merge driver wired" in r.stderr) == (not driver_in_config), r.stderr


@pytest.mark.parametrize("routed", [True, False])
def test_a_dirty_experiential_index_main_also_rewrote_no_longer_stops_the_worker(tmp_path, routed):
    """, the shape that left one box 564 commits behind: its experiential index is dirty and origin/main holds
    another rewrite of it. On the release's own routes and the real driver, the commit start prints lets the next start
    finish with the newer copy, whole. Unrouted (the control), start has nothing to offer but the escalation."""
    def index(total, correct):
        return (f'last_updated: "2026-12-21"\nsummary:\n  total_resolved: {total}\n  total_correct: {correct}\n')

    rel = "agents/test-agent/experiential-index.yaml"
    route = "agents/*/experiential-index.yaml merge=ayoai-ledger"
    lines = release_lines(PROJECT_ROOT)
    assert route in lines, "the release no longer routes the experiential index"
    if not routed:
        lines = [ln for ln in lines if ln != route]
    origin, worker = _setup_repos(tmp_path)
    driver = (CORE_SCRIPTS / "git-merge-ayoai-ledger.sh").as_posix()
    _must(worker, "config", "merge.ayoai-ledger.driver", f"bash {driver} %O %A %B %P")
    _commit_file(worker, ".gitattributes", "\n".join(lines) + "\n", "worker: the release's merge attributes")
    _commit_file(worker, rel, index(1790, 1080), "worker: experiential index")
    _must(worker, "push", "-q", "origin", "main")
    _advance_main_on_origin(origin, tmp_path, rel, index(1807, 1092), "main: another box's rewrite")
    newer = index(1808, 1087)
    (worker / rel).write_text(newer, encoding="utf-8", newline="\n")

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1 and "dirty-tree overlap" in r.stderr and rel in r.stderr, r.stderr
    if not routed:
        assert _SELF_HEAL_COMMIT.search(r.stderr) is None and "NO merge driver wired" in r.stderr, r.stderr
        return
    _follow_printed_commit(worker, r.stderr)
    r2 = _run_own_merge(worker, "start")
    assert r2.returncode == 0 and "OWN-MERGE CLEAN" in r2.stderr, r2.stderr
    assert _is_ancestor(worker, _origin_main_sha(origin), "HEAD"), "origin/main was not merged"
    assert (worker / rel).read_text(encoding="utf-8") == newer


def test_overlap_on_a_non_store_path_routes_to_clear_leftovers_not_to_the_store_commit(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/new_tool.py", "landed\n", "main: add new_tool")
    (worker / "core/scripts").mkdir(parents=True, exist_ok=True)
    (worker / "core/scripts/new_tool.py").write_text("local draft\n", encoding="utf-8", newline="\n")
    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "clear-leftovers core/scripts/new_tool.py" in r.stderr, r.stderr
    assert _SELF_HEAL_COMMIT.search(r.stderr) is None, r.stderr
    assert (worker / "core/scripts/new_tool.py").read_text(encoding="utf-8") == "local draft\n"


# --------------------------------------------------------------------------- #
# 4. Abort cancels an in-progress merge
# --------------------------------------------------------------------------- #
def test_abort_cancels_merge(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Create a framework conflict so start leaves a merge in progress.
    _commit_file(worker, ".claude/rules/test-rule.md",
                 "# Worker version\n", "worker: add rule")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, ".claude/rules/test-rule.md",
                            "# Main version\n", "main: add rule")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"

    gd = _gitdir(worker)
    assert (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should exist before abort"

    # OWN_MERGE_PATHS should exist after RESOLVE.
    omp = gd / "OWN_MERGE_PATHS"
    assert omp.exists(), "OWN_MERGE_PATHS should exist after RESOLVE"

    # Abort.
    r2 = _run_own_merge(worker, "abort")
    assert r2.returncode == 0, f"expected clean abort (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "merge aborted" in r2.stderr.lower()

    # MERGE_HEAD gone.
    assert not (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should be gone after abort"

    # OWN_MERGE_PATHS removed after abort.
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after abort"

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 5. Continue with conflict markers still present → exit 1 REFUSED
# --------------------------------------------------------------------------- #
def test_continue_with_markers_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Create a framework conflict.
    _commit_file(worker, "core/config/test.yaml",
                 "key: worker-value\n", "worker: add test.yaml")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/config/test.yaml",
                            "key: main-value\n", "main: add test.yaml")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2)\nstderr: {r.stderr}"

    # "Resolve" by staging the file WITH conflict markers still in it.
    conflict_file = worker / "core/config/test.yaml"
    conflict_file.write_text(
        "<<<<<<< HEAD\nkey: worker-value\n=======\nkey: main-value\n>>>>>>> origin/main\n",
        encoding="utf-8", newline="\n",
    )
    _must(worker, "add", "core/config/test.yaml")

    # Continue should refuse because of the markers.
    r2 = _run_own_merge(worker, "continue")
    assert r2.returncode == 1, f"expected REFUSED (rc=1) due to markers, got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "conflict markers" in r2.stderr.lower()

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# Additional: missing worker context → exit 1
# --------------------------------------------------------------------------- #
def test_missing_worker_context_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    r = _run_own_merge(worker, "start", agent="", sid="")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "not a worker body context" in r.stderr.lower()


# --------------------------------------------------------------------------- #
# Additional: start while merge already in progress → exit 1
# --------------------------------------------------------------------------- #
def test_start_while_merge_in_progress_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Create a framework conflict and start (leaves merge in progress).
    _commit_file(worker, "core/scripts/dup.sh", "#!/bin/bash\necho worker\n",
                 "worker: dup.sh")
    _push_carrier(worker, origin)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/dup.sh",
                            "#!/bin/bash\necho main\n", "main: dup.sh")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2  # RESOLVE

    # Second start should be refused.
    r2 = _run_own_merge(worker, "start")
    assert r2.returncode == 1, f"expected REFUSED (rc=1), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "merge is already in progress" in r2.stderr.lower()

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# A rebase left in the checkout: start clears it (the deny list refuses the quit to a Body)
# --------------------------------------------------------------------------- #
REBASES = [("pull", "--rebase", "origin", "main"), ("rebase", "--apply", "origin/main")]


def _stopped_rebase(tmp_path, how):
    """This Body's fix and a peer's edit touch one line; a rebase onto origin/main stops there."""
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/dup.sh", "echo worker\n", "worker: dup.sh")
    own = _tip(worker)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/dup.sh", "echo main\n", "main: dup.sh")
    _must(worker, "fetch", "-q", "origin")
    assert _git(worker, *how).returncode != 0, "setup: the rebase did not stop"
    assert _git(worker, "symbolic-ref", "-q", "HEAD").returncode != 0, "setup: HEAD is not detached"
    return worker, own


def _rebase_left(worker):
    return any((_gitdir(worker) / d).exists() for d in ("rebase-merge", "rebase-apply"))


@pytest.mark.parametrize("how", REBASES)
def test_start_clears_a_rebase_left_under_a_branch_and_goes_on(tmp_path, how):
    worker, own = _stopped_rebase(tmp_path, how)
    _must(worker, "checkout", "-q", "-f", "main")
    assert _rebase_left(worker)

    r = _run_own_merge(worker, "start")

    assert "cleared the rebase left in this checkout" in r.stderr, r.stderr
    assert not _rebase_left(worker)
    assert r.returncode == 2 and "core/scripts/dup.sh" in r.stderr, r.stderr  # the merge it was asked for
    assert _tip(worker) == own


@pytest.mark.parametrize("how", REBASES)
def test_start_clears_a_stopped_rebase_keeps_the_tree_and_names_the_way_back(tmp_path, how):
    worker, own = _stopped_rebase(tmp_path, how)
    dup = worker / "core/scripts/dup.sh"
    dup.write_text("echo half resolved\n", encoding="utf-8", newline="\n")
    before = _tip(worker), _must(worker, "ls-files", "-s")

    r = _run_own_merge(worker, "start")

    assert r.returncode == 1 and not _rebase_left(worker), r.stderr
    assert (_tip(worker), _must(worker, "ls-files", "-s")) == before
    assert dup.read_text(encoding="utf-8") == "echo half resolved\n"
    assert _tip(worker, "refs/heads/main") == own
    named = re.search(r"^\[worker-own-merge\] +(git switch -f main)\b", r.stderr, re.M)
    assert named, r.stderr
    # A second start without the switch must not publish the detached HEAD, which lacks this Body's commit.
    for resolved in (False, True):
        if resolved:
            _must(worker, "add", "-A")
            _must(worker, "commit", "-q", "-m", "resolved on the detached HEAD")
        r2 = _run_own_merge(worker, "start")
        assert r2.returncode == 1 and "HEAD is detached" in r2.stderr, r2.stderr
        assert "commits HEAD lacks are on: main;" in r2.stderr, r2.stderr
        slot = _git(tmp_path / "origin.git", "rev-parse", "-q", "--verify", "refs/workers/test-agent/sid-001")
        assert slot.returncode != 0, "the detached HEAD reached the carrier slot"
    # The way back it names works, and the next start reaches the merge.
    _must(worker, *named.group(1).split()[1:])
    r = _run_own_merge(worker, "start")
    assert r.returncode == 2 and _tip(worker) == own, r.stderr


def test_start_keeps_the_autostash_of_the_rebase_it_clears(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/dup.sh", "echo worker\n", "worker: dup.sh")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/dup.sh", "echo main\n", "main: dup.sh")
    (worker / "base.txt").write_text("an uncommitted line\n", encoding="utf-8", newline="\n")
    assert _git(worker, "pull", "--rebase", "--autostash", "origin", "main").returncode != 0

    r = _run_own_merge(worker, "start")

    assert r.returncode == 1 and "autostash is now on the stash list" in r.stderr, r.stderr
    assert "an uncommitted line" in _must(worker, "stash", "show", "-p", "stash@{0}")


def test_start_refuses_a_detached_head_and_a_new_branch_is_a_way_on(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _must(worker, "checkout", "-q", "--detach")
    _commit_file(worker, "core/scripts/own.sh", "echo worker\n", "worker: own.sh, on no branch")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/dup.sh", "echo main\n", "main: dup.sh")
    own = _tip(worker)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1 and "HEAD is detached" in r.stderr and "are on: none;" in r.stderr, r.stderr
    assert _tip(worker) == own

    _must(worker, "switch", "-q", "-c", "kept")
    r = _run_own_merge(worker, "start")
    assert r.returncode == 0 and "OWN-MERGE CLEAN" in r.stderr, r.stderr
    assert _carrier_sha(origin) == _tip(worker, "refs/heads/kept") and _is_ancestor(worker, own, "HEAD")


def test_start_leaves_a_git_am_alone(tmp_path):
    _, worker = _setup_repos(tmp_path)
    applying = _gitdir(worker) / "rebase-apply" / "applying"
    applying.parent.mkdir()
    applying.write_text("", encoding="utf-8")
    r = _run_own_merge(worker, "start")
    assert r.returncode == 1 and "git am is in progress" in r.stderr, r.stderr
    assert applying.exists()


# --------------------------------------------------------------------------- #
# 8. Carrier ahead of HEAD (HEAD moved back) → folded in, then origin/main
# --------------------------------------------------------------------------- #
def test_carrier_ahead_of_head_is_folded_in(tmp_path):
    """HEAD moved back behind the slot. The slot only advances, so the one way forward is to
    merge its tip back in: start does that, then merges origin/main (g-378-18853; this case
    was a refusal with no next step)."""
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/c.sh", "#!/bin/bash\necho v1\n",
                 "worker: c.sh")
    _push_carrier(worker, origin)
    slot_before = _carrier_sha(origin)

    # HEAD goes back BEHIND the carrier ref.
    _must(worker, "reset", "--hard", "HEAD~1")

    _advance_main_on_origin(origin, tmp_path, "core/scripts/d.sh",
                            "#!/bin/bash\necho main\n", "main: d.sh")
    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected fold + clean merge (rc=0), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE FOLDED" in r.stderr and "OWN-MERGE CLEAN" in r.stderr
    # The slot's commit and origin/main are both in HEAD, and the slot advanced to HEAD.
    assert (worker / "core/scripts/c.sh").exists() and (worker / "core/scripts/d.sh").exists()
    assert _is_ancestor(worker, slot_before, "HEAD")
    assert _carrier_sha(origin) == _tip(worker)
    assert "rebase" not in r.stderr.lower()
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 9. Continue ignores markdown "=======" in non-conflict file
# --------------------------------------------------------------------------- #
def test_continue_ignores_markdown_separator(tmp_path):
    """A resolved file containing a bare '=======' (markdown heading underline)
    must NOT be treated as a conflict marker. Only '^<{7} ' and '^>{7} ' are
    real markers (git writes a label after these)."""
    origin, worker = _setup_repos(tmp_path)

    # Both sides edit the same framework file to create a conflict.
    _commit_file(worker, "core/config/doc.md",
                 "# Title\nworker content\n",
                 "worker: doc.md")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/config/doc.md",
                            "# Title\nmain content\n",
                            "main: doc.md")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"

    # Resolve: write content that includes a bare '=======' line (markdown).
    resolved = worker / "core/config/doc.md"
    resolved.write_text(
        "# Title\n=======\nMerged content with a heading underline\n",
        encoding="utf-8", newline="\n",
    )
    _must(worker, "add", "core/config/doc.md")

    # Continue should succeed — the bare '=======' is NOT a conflict marker.
    r2 = _run_own_merge(worker, "continue")
    assert r2.returncode == 0, f"expected DONE (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "OWN-MERGE DONE" in r2.stderr

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 10. OWN_MERGE_PATHS lifecycle: written at RESOLVE, removed after DONE/abort
# --------------------------------------------------------------------------- #
def test_own_merge_paths_lifecycle(tmp_path):
    """OWN_MERGE_PATHS is written at RESOLVE, contains the conflicted paths,
    and is cleaned up after both DONE and abort."""
    origin, worker = _setup_repos(tmp_path)

    # Create conflicts on two framework files.
    _commit_file(worker, "core/scripts/a.sh", "#!/bin/bash\necho wa\n",
                 "worker: a.sh")
    _commit_file(worker, "core/config/b.yaml", "key: wv\n",
                 "worker: b.yaml")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/scripts/a.sh",
                            "#!/bin/bash\necho ma\n", "main: a.sh")
    _advance_main_on_origin(origin, tmp_path, "core/config/b.yaml",
                            "key: mv\n", "main: b.yaml")

    main_before = _origin_main_sha(origin)

    # Start → RESOLVE
    r = _run_own_merge(worker, "start")
    assert r.returncode == 2

    gd = _gitdir(worker)
    omp = gd / "OWN_MERGE_PATHS"

    # OWN_MERGE_PATHS written with both conflict paths.
    assert omp.exists(), "OWN_MERGE_PATHS should exist after RESOLVE"
    paths_content = omp.read_text(encoding="utf-8")
    assert "core/scripts/a.sh" in paths_content
    assert "core/config/b.yaml" in paths_content

    # Abort clears OWN_MERGE_PATHS.
    r2 = _run_own_merge(worker, "abort")
    assert r2.returncode == 0
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after abort"

    # Start again, resolve, continue, verify DONE clears it.
    r3 = _run_own_merge(worker, "start")
    assert r3.returncode == 2
    assert omp.exists(), "OWN_MERGE_PATHS should exist after second RESOLVE"

    # Resolve both files.
    (worker / "core/scripts/a.sh").write_text(
        "#!/bin/bash\necho merged-a\n", encoding="utf-8", newline="\n")
    (worker / "core/config/b.yaml").write_text(
        "key: merged\n", encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/a.sh", "core/config/b.yaml")

    r4 = _run_own_merge(worker, "continue")
    assert r4.returncode == 0, f"expected DONE (rc=0), got rc={r4.returncode}\nstderr: {r4.stderr}"
    assert "OWN-MERGE DONE" in r4.stderr
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after DONE"

    # origin/main unchanged throughout.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 11. Scoped tests INCONCLUSIVE → continue logs the runner's counts and commits
# --------------------------------------------------------------------------- #
def test_continue_commits_when_scoped_tests_inconclusive(tmp_path):
    """rc=2 from the scoped runner logs its summary counts and still commits.

    That branch runs only when REPO is PROJECT_ROOT, which the tests above
    never satisfy, so run a COPY of the script beside a stub runner that prints
    the real runner's VERDICT and summary lines. The first version grepped for
    'selected_count=', matched nothing, and set -e + pipefail killed the script
    with rc=1 on exactly this path. The stub's VERDICT reason carries its own
    'selected: 1', so a first-match parse would log the wrong count.
    """
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/shared.sh", "#!/bin/bash\necho w\n",
                 "worker: edit shared.sh")
    _push_carrier(worker, origin)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/shared.sh",
                            "#!/bin/bash\necho m\n", "main: edit shared.sh")
    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"
    (worker / "core/scripts/shared.sh").write_text(
        "#!/bin/bash\necho merged\n", encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/shared.sh")

    # No _paths.sh or tree-lock.sh beside the copy: PROJECT_ROOT comes from
    # the env and the lock is skipped.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script_copy = scripts / "worker-own-merge.sh"
    script_copy.write_text(OWN_MERGE_SH.read_text(encoding="utf-8"),
                           encoding="utf-8", newline="\n")
    # Copy the shared lib the script sources ( extraction).
    (scripts / "_git_untrack.sh").write_text(
        (CORE_SCRIPTS / "_git_untrack.sh").read_text(encoding="utf-8"),
        encoding="utf-8", newline="\n")
    stub = scripts / "run-scoped-suite.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$@\" > \"$STUB_ARGS_LOG\"\n"
        "echo 'VERDICT: PASS_WITH_GAPS — 2 test file(s) selected: 1 pytest-collected and green'\n"
        "echo '  changed: 1 file(s)  selected: 2 of 812 (0.2% of corpus)'\n"
        "exit 2\n",
        encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    args_log = tmp_path / "runner-args.txt"

    r2 = _run_own_merge(worker, "continue", script=script_copy, env_extra={
        "PROJECT_ROOT": str(worker), "STUB_ARGS_LOG": str(args_log)})
    assert r2.returncode == 0, f"expected DONE (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "selected=2, changed=1" in r2.stderr
    assert "OWN-MERGE DONE" in r2.stderr
    # The runner was called in the shape it accepts (--changed FILE).
    assert args_log.read_text(encoding="utf-8").split() == [
        "--changed", "core/scripts/shared.sh"]

    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 13-18. clear-leftovers (): an EARLIER unit's uncommitted leftovers
# block the integrate on a worker's own checkout, which only that Body can
# clear. Each path is archived and verified, then restored to HEAD.
# --------------------------------------------------------------------------- #
def _clear(repo: Path, archive_root: Path, *paths: str, **kw) -> subprocess.CompletedProcess:
    env_extra = {"WORKER_OWN_MERGE_ARCHIVE_ROOT": str(archive_root), **kw.pop("env_extra", {})}
    return _run_own_merge(repo, "clear-leftovers", args=paths, env_extra=env_extra, **kw)


def _archives(archive_root: Path) -> list[Path]:
    return sorted(archive_root.glob("checkout-leftovers-*")) if archive_root.exists() else []


def _sha_lines_ok(adir: Path) -> bool:
    import hashlib
    lines = (adir / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    assert lines, "SHA256SUMS is empty"
    for ln in lines:
        digest, name = ln.split(maxsplit=1)
        if hashlib.sha256((adir / name.lstrip("*")).read_bytes()).hexdigest() != digest:
            return False
    return True


def test_clear_leftovers_archives_restores_and_unblocks_the_merge(tmp_path):
    """The incident shape: a fix another Body already landed, redone locally and never
    committed, plus a staged test edit, block every integrate."""
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/tree.py", "v1\n", "tree v1")
    _commit_file(worker, "core/scripts/tests/test_walk.py", "def test_a(): pass\ndef test_b(): pass\n", "walk tests")
    _must(worker, "push", "-q", "origin", "main")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/tree.py", "v2-landed\n", "the landed fix")
    _must(worker, "fetch", "-q", "origin")
    (worker / "core/scripts/tree.py").write_text("v1-local-duplicate\n", encoding="utf-8", newline="\n")
    (worker / "core/scripts/tests/test_walk.py").write_text("def test_a(): pass\n", encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/tests/test_walk.py")

    blocked = _git(worker, "merge", "--no-edit", "origin/main")
    assert blocked.returncode != 0 and "would be overwritten" in (blocked.stdout + blocked.stderr)

    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "core/scripts/tree.py", "core/scripts/tests/test_walk.py")
    assert r.returncode == 0, r.stderr
    assert "OWN-MERGE CLEARED 2 leftover path(s)" in r.stderr

    [adir] = _archives(archive_root)
    for name in (".archive-marker", "RECEIPT.md", "SHA256SUMS", "PATHS.tsv"):
        assert (adir / name).is_file(), name
    assert (adir / "core__scripts__tree.py.worktree").read_text(encoding="utf-8") == "v1-local-duplicate\n"
    assert (adir / "core__scripts__tests__test_walk.py.index").read_text(encoding="utf-8") == "def test_a(): pass\n"
    assert "-def test_b(): pass" in (adir / "core__scripts__tests__test_walk.py.headdiff").read_text(encoding="utf-8")
    assert _sha_lines_ok(adir)
    receipt = (adir / "RECEIPT.md").read_text(encoding="utf-8")
    assert "status: archived, verified, restored to HEAD" in receipt
    assert "core/scripts/tree.py\t1\t1" in receipt

    assert _must(worker, "status", "--porcelain") == ""
    assert (worker / "core/scripts/tree.py").read_text(encoding="utf-8") == "v1\n"
    assert _git(worker, "merge", "--no-edit", "origin/main").returncode == 0
    assert (worker / "core/scripts/tree.py").read_text(encoding="utf-8") == "v2-landed\n"
    assert (worker / "core/scripts/tests/test_walk.py").read_text(encoding="utf-8").count("def test_") == 2


def test_clear_leftovers_removes_an_untracked_file_that_origin_now_adds(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/new_tool.py", "landed\n", "add new_tool")
    _must(worker, "fetch", "-q", "origin")
    (worker / "core/scripts").mkdir(parents=True, exist_ok=True)
    (worker / "core/scripts/new_tool.py").write_text("local draft\n", encoding="utf-8", newline="\n")
    assert _git(worker, "merge", "--no-edit", "origin/main").returncode != 0

    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "core/scripts/new_tool.py")
    assert r.returncode == 0, r.stderr
    [adir] = _archives(archive_root)
    assert (adir / "core__scripts__new_tool.py.worktree").read_text(encoding="utf-8") == "local draft\n"
    assert not (adir / "core__scripts__new_tool.py.index").exists()
    assert not (adir / "core__scripts__new_tool.py.headdiff").exists()
    assert _sha_lines_ok(adir)
    assert not (worker / "core/scripts/new_tool.py").exists()
    assert _git(worker, "merge", "--no-edit", "origin/main").returncode == 0


def test_clear_leftovers_refuses_a_shared_store_path_and_touches_nothing(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "agents/test-agent/state.jsonl", "{}\n", "state")
    _commit_file(worker, "core/scripts/x.py", "x\n", "x")
    (worker / "agents/test-agent/state.jsonl").write_text('{"a": 1}\n', encoding="utf-8", newline="\n")
    (worker / "core/scripts/x.py").write_text("x-local\n", encoding="utf-8", newline="\n")

    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "core/scripts/x.py", "agents/test-agent/state.jsonl")
    assert r.returncode == 1
    assert "REFUSED — nothing cleared" in r.stderr and "shared store" in r.stderr
    assert (worker / "core/scripts/x.py").read_text(encoding="utf-8") == "x-local\n"
    assert (worker / "agents/test-agent/state.jsonl").read_text(encoding="utf-8") == '{"a": 1}\n'
    assert _archives(archive_root) == []


@pytest.mark.parametrize("bad", ["../outside.txt", "/etc/hostname", "core/../../x", "core/scripts"])
def test_clear_leftovers_refuses_a_path_outside_the_checkout_or_a_directory(tmp_path, bad):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/x.py", "x\n", "x")
    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, bad)
    assert r.returncode == 1 and "REFUSED — nothing cleared" in r.stderr
    assert _archives(archive_root) == []


def test_clear_leftovers_on_a_clean_path_is_a_no_op(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "base.txt")
    assert r.returncode == 0 and "OWN-MERGE NOTHING-TO-CLEAR" in r.stderr
    assert _archives(archive_root) == []


def test_clear_leftovers_refuses_outside_a_worker_or_during_a_merge(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    (worker / "base.txt").write_text("dirty\n", encoding="utf-8", newline="\n")
    archive_root = tmp_path / "agent-temp"

    r = _clear(worker, archive_root, "base.txt", sid="")
    assert r.returncode == 1 and "not a worker Body context" in r.stderr
    r = _clear(worker, archive_root, "base.txt")
    assert r.returncode == 0 and "OWN-MERGE CLEARED 1 leftover path(s)" in r.stderr, r.stderr

    (worker / "base.txt").write_text("dirty again\n", encoding="utf-8", newline="\n")
    (_gitdir(worker) / "MERGE_HEAD").write_text(_tip(worker) + "\n", encoding="utf-8")
    r = _clear(worker, tmp_path / "agent-temp-2", "base.txt")
    assert r.returncode == 1 and "merge or rebase is in progress" in r.stderr
    assert (worker / "base.txt").read_text(encoding="utf-8") == "dirty again\n"
    assert _archives(tmp_path / "agent-temp-2") == []


# --------------------------------------------------------------------------- #
# 13-19. The slot holds a commit this checkout lacks ()
# --------------------------------------------------------------------------- #

def test_foreign_commit_on_carrier_is_folded_then_main_merged(tmp_path):
    origin, worker, foreign = _worker_with_a_foreign_commit_on_its_slot(
        tmp_path, "core/scripts/x.sh", "#!/bin/bash\necho x\n",
        "core/scripts/w2.sh", "#!/bin/bash\necho w2\n")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/m.sh",
                            "#!/bin/bash\necho main\n", "main: m.sh")
    main_before = _origin_main_sha(origin)
    # Control: the push this Body would make is refused, because HEAD lacks the slot's tip.
    assert _git(worker, "push", str(origin), "HEAD:refs/workers/test-agent/sid-001").returncode != 0

    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected fold + clean merge (rc=0), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE FOLDED" in r.stderr and "OWN-MERGE CLEAN" in r.stderr
    # The log names what was folded, so the Body can see whose commit it took.
    assert "other seat: a commit on the worker's slot" in r.stderr
    for rel in ("w1.sh", "w2.sh", "x.sh", "m.sh"):
        assert (worker / "core/scripts" / rel).exists(), rel
    assert _is_ancestor(worker, foreign, "HEAD")
    assert _carrier_sha(origin) == _tip(worker)
    assert "rebase" not in r.stderr.lower()
    assert _origin_main_sha(origin) == main_before


def test_fold_whose_commit_already_merged_main(tmp_path):
    """The measured shape: the commit pushed onto the slot IS a merge of origin/main. After the
    fold nothing is left to merge, and that must end in a push, not in 'nothing to commit'."""
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/w1.sh", "#!/bin/bash\necho w1\n", "worker: w1.sh")
    _push_carrier(worker, origin)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/m.sh",
                            "#!/bin/bash\necho main\n", "main: m.sh")
    foreign = _other_seat_pushes_onto_carrier(origin, tmp_path, None, "",
                                              "other seat: merge origin/main into the slot")
    _commit_file(worker, "core/scripts/w2.sh", "#!/bin/bash\necho w2\n", "worker: w2.sh")
    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected rc=0, got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE FOLDED" in r.stderr
    assert "already merged" in r.stderr and "commit failed" not in r.stderr
    for rel in ("w1.sh", "w2.sh", "m.sh"):
        assert (worker / "core/scripts" / rel).exists(), rel
    assert _is_ancestor(worker, foreign, "HEAD")
    assert _carrier_sha(origin) == _tip(worker)
    assert _origin_main_sha(origin) == main_before


def test_conflicting_fold_names_the_file_and_continue_finishes_both(tmp_path):
    origin, worker, foreign = _worker_with_a_foreign_commit_on_its_slot(
        tmp_path, "core/scripts/shared.sh", "#!/bin/bash\necho seat-version\n",
        "core/scripts/shared.sh", "#!/bin/bash\necho worker-version\n")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/m.sh",
                            "#!/bin/bash\necho main\n", "main: m.sh")
    main_before = _origin_main_sha(origin)
    head_before = _tip(worker)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE RESOLVE" in r.stderr and "core/scripts/shared.sh" in r.stderr
    assert "(a fold)" in r.stderr
    gd = _gitdir(worker)
    # The open merge is with the slot's own commit, and nothing is lost: HEAD has not moved.
    assert (gd / "MERGE_HEAD").read_text(encoding="utf-8").strip() == foreign
    assert (gd / "OWN_MERGE_STAGE").read_text(encoding="utf-8").strip() == f"fold {foreign}"
    assert _tip(worker) == head_before

    (worker / "core/scripts/shared.sh").write_text("#!/bin/bash\necho both-versions\n",
                                                   encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/shared.sh")
    r2 = _run_own_merge(worker, "continue")
    assert r2.returncode == 0, f"expected rc=0, got rc={r2.returncode}\nstderr: {r2.stderr}"
    # continue committed the fold AND merged origin/main in the same call.
    assert "OWN-MERGE FOLDED" in r2.stderr and "OWN-MERGE CLEAN" in r2.stderr
    assert (worker / "core/scripts/m.sh").exists()
    assert not (gd / "MERGE_HEAD").exists()
    assert not (gd / "OWN_MERGE_STAGE").exists() and not (gd / "OWN_MERGE_PATHS").exists()
    assert _is_ancestor(worker, foreign, "HEAD") and _is_ancestor(worker, head_before, "HEAD")
    assert _carrier_sha(origin) == _tip(worker)
    assert _origin_main_sha(origin) == main_before


def test_conflicting_fold_abort_leaves_the_checkout_as_it_was(tmp_path):
    origin, worker, foreign = _worker_with_a_foreign_commit_on_its_slot(
        tmp_path, "core/scripts/shared.sh", "#!/bin/bash\necho seat-version\n",
        "core/scripts/shared.sh", "#!/bin/bash\necho worker-version\n")
    head_before = _tip(worker)
    assert _run_own_merge(worker, "start").returncode == 2

    r = _run_own_merge(worker, "abort")
    assert r.returncode == 0, r.stderr
    gd = _gitdir(worker)
    assert not (gd / "MERGE_HEAD").exists() and not (gd / "OWN_MERGE_STAGE").exists()
    assert _tip(worker) == head_before
    assert _must(worker, "status", "--porcelain") == ""
    # Still recoverable: start reaches the same RESOLVE again.
    r2 = _run_own_merge(worker, "start")
    assert r2.returncode == 2 and "core/scripts/shared.sh" in r2.stderr, r2.stderr


def test_fold_conflict_on_a_shared_store_is_refused(tmp_path):
    origin, worker, foreign = _worker_with_a_foreign_commit_on_its_slot(
        tmp_path, "agents/test-agent/state.yaml", "owner: seat\n",
        "agents/test-agent/state.yaml", "owner: worker\n")
    head_before = _tip(worker)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE REFUSED shared-store" in r.stderr
    # The refusal names the next step: only the reducer can land the slot.
    assert "merge-wedge" in r.stderr
    assert not (_gitdir(worker) / "MERGE_HEAD").exists()
    assert _tip(worker) == head_before


def test_start_with_main_already_merged_pushes_the_carrier(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/w1.sh", "#!/bin/bash\necho w1\n", "worker: w1.sh")

    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected rc=0, got rc={r.returncode}\nstderr: {r.stderr}"
    assert "already merged" in r.stderr and "commit failed" not in r.stderr
    assert _carrier_sha(origin) == _tip(worker)


def test_slot_moving_again_during_the_fold_is_refused_with_next_step(tmp_path):
    origin, worker, foreign = _worker_with_a_foreign_commit_on_its_slot(
        tmp_path, "core/scripts/x.sh", "#!/bin/bash\necho x\n",
        "core/scripts/w2.sh", "#!/bin/bash\necho w2\n")
    # A seat holds ONE more commit for the slot and pushes it the moment the fold is committed
    # (the worker's post-commit hook stands in for that seat's timing; it fires once).
    seat = _other_seat_at_carrier(origin, tmp_path)
    _commit_file(seat, "core/scripts/y.sh", "#!/bin/bash\necho y\n", "other seat: again")
    flag = tmp_path / "pushed-once"
    hook = _gitdir(worker) / "hooks" / "post-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        f'[ -e "{flag.as_posix()}" ] && exit 0\n'
        f': > "{flag.as_posix()}"\n'
        "unset $(git rev-parse --local-env-vars)\n"
        f'git -C "{seat.as_posix()}" push -q origin HEAD:refs/workers/test-agent/sid-001\n',
        encoding="utf-8", newline="\n")
    hook.chmod(0o755)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE FOLDED" in r.stderr and "moved again" in r.stderr
    assert "Run start again" in r.stderr
    # Nothing was forced and nothing is lost: the next start folds the new tip too.
    r2 = _run_own_merge(worker, "start")
    assert r2.returncode == 0, f"expected rc=0, got rc={r2.returncode}\nstderr: {r2.stderr}"
    for rel in ("w1.sh", "w2.sh", "x.sh", "y.sh"):
        assert (worker / "core/scripts" / rel).exists(), rel
    assert _carrier_sha(origin) == _tip(worker)


@pytest.mark.skipif(os.name == "nt", reason="the stand-in runs through bare python3, a stub on Windows")
def test_fold_that_would_drop_ledger_rows_is_refused_before_merging(tmp_path):
    """The fold takes the row count iteration-push takes before its own merges
    (row-loss-guard.py, g-378-18698). The count has its own tests; this pins the wiring with
    a stand-in that always reports a loss: refused, the path named, and nothing merged."""
    import shutil
    origin, worker, foreign = _worker_with_a_foreign_commit_on_its_slot(
        tmp_path, "core/scripts/x.sh", "#!/bin/bash\necho x\n",
        "core/scripts/w2.sh", "#!/bin/bash\necho w2\n")
    sdir = tmp_path / "scripts-with-stand-in"
    sdir.mkdir()
    shutil.copy(OWN_MERGE_SH, sdir / "worker-own-merge.sh")
    # Copy the shared lib the script sources ( extraction).
    shutil.copy(CORE_SCRIPTS / "_git_untrack.sh", sdir / "_git_untrack.sh")
    (sdir / "row-loss-guard.py").write_text(
        "import sys\nprint('agents/test-agent/journal.jsonl: 3 row(s) would be dropped')\nsys.exit(3)\n",
        encoding="utf-8", newline="\n")
    head_before = _tip(worker)

    r = _run_own_merge(worker, "start", script=sdir / "worker-own-merge.sh")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "would drop append-only ledger rows" in r.stderr
    assert "agents/test-agent/journal.jsonl: 3 row(s)" in r.stderr
    assert "OWN-MERGE FOLDED" not in r.stderr
    assert not (_gitdir(worker) / "MERGE_HEAD").exists()
    assert _tip(worker) == head_before and _carrier_sha(origin) == foreign


def test_fold_is_not_refused_for_a_ledger_row_the_slot_side_deleted(tmp_path, monkeypatch):
    """The real count, on two merge bases: one holds a row the slot's side later removed, the
    other never had it, and git names the other. The fold lands (g-378-19772)."""
    def dated(day):
        when = f"2026-12-{day:02d}T00:00:00Z"
        monkeypatch.setenv("GIT_AUTHOR_DATE", when)
        monkeypatch.setenv("GIT_COMMITTER_DATE", when)

    dated(1)
    origin, worker = _setup_repos(tmp_path)
    ledger = "agents/test-agent/journal.jsonl"
    r1, r2 = '{"id": "r1"}\n', '{"id": "r2"}\n'
    _commit_file(worker, ledger, r1, "seed the ledger")
    _must(worker, "push", "-q", "origin", "main")
    dated(2)
    _commit_file(worker, ledger, r1 + r2, "worker: append r2")
    with_r2 = _tip(worker)
    _push_carrier(worker, origin)
    dated(3)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/m.sh", "#!/bin/bash\n", "main moves on")
    dated(4)
    seat = _other_seat_at_carrier(origin, tmp_path)
    _must(seat, "merge", "-q", "--no-ff", "-m", "seat merges main", "origin/main")
    _commit_file(seat, ledger, r1, "seat: remove r2")
    _must(seat, "push", "-q", "origin", "HEAD:refs/workers/test-agent/sid-001")
    slot = _tip(seat)
    _must(worker, "fetch", "-q", "origin")
    _must(worker, "merge", "-q", "--no-ff", "-m", "worker merges main", "origin/main")
    _must(worker, "fetch", "-q", "origin", "refs/workers/test-agent/sid-001")
    main_tip = _origin_main_sha(origin)
    assert sorted(_must(worker, "merge-base", "--all", "HEAD", slot).split()) == sorted([with_r2, main_tip])
    assert _must(worker, "merge-base", "HEAD", slot) == main_tip  # the base that never had r2
    monkeypatch.delenv("GIT_AUTHOR_DATE")
    monkeypatch.delenv("GIT_COMMITTER_DATE")

    r = _run_own_merge(worker, "start")

    assert r.returncode == 0, f"rc={r.returncode}\nstderr: {r.stderr}"
    assert "would drop append-only ledger rows" not in r.stderr
    assert _is_ancestor(worker, slot, "HEAD")
    assert (worker / ledger).read_text(encoding="utf-8") == r1


# --------------------------------------------------------------------------- #
# : untrack-ahead before merge + post-merge agents/-ignore assert
# --------------------------------------------------------------------------- #
def test_untrack_ahead_prevents_modify_delete_conflict_in_own_merge(tmp_path):
    """ outcome 1+2: worker-own-merge.sh calls untrack-ahead BEFORE
    merging, so when origin/main deletes and ignores a path the worker still
    tracks (the modify/delete wedge shape, g-306-536), the merge does not
    conflict. The path is kept on disk, untracked and ignored.

    Mutation-proven: without the untrack-ahead call, this test FAILS with a
    modify/delete conflict (the merge aborts, rc=1, MERGE CONFLICT in stderr).
    With the call, the merge lands clean (rc=0, OWN-MERGE CLEAN)."""
    import hashlib
    origin, worker = _setup_repos(tmp_path)

    # Worker tracks a spool file on main (so origin/main has it) and pushes.
    spool_rel = "agents/test-agent/stats.spool"
    _commit_file(worker, spool_rel, "s1\n", "worker: initial spool")
    _must(worker, "push", "-q", "origin", "main")
    _push_carrier(worker, origin)

    # Origin untracks the spool AND ignores it (the  shape: git rm +
    # .gitignore line in one change). A fresh clone advances main.
    _advance_main_on_origin(origin, tmp_path, ".gitignore", "**/stats.spool\n", "upstream: add ignore rule")
    import tempfile
    scratch = Path(tempfile.mkdtemp(prefix="upstream-untrack-", dir=tmp_path))
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(scratch)],
        capture_output=True, text=True, check=True,
    )
    _must(scratch, "config", "user.name", "upstream")
    _must(scratch, "config", "user.email", "upstream@test.local")
    _must(scratch, "rm", "-q", "--", spool_rel)
    _must(scratch, "commit", "-q", "-m", "upstream: untrack the spool")
    _must(scratch, "push", "-q", "origin", "main")

    # Worker writes new content to the spool (the dirty-side shape: the worker
    # committed churn after the merge base, so the merge would hit modify/delete).
    _commit_file(worker, spool_rel, "s1\ns2-local\n", "worker: spool churn")

    # Record the worker's spool md5 BEFORE the merge (the file must survive on disk).
    spool_path = worker / spool_rel
    md5_before = hashlib.md5(spool_path.read_bytes()).hexdigest()

    # Run own-merge start. Pre-fix: modify/delete conflict, rc=1, MERGE CONFLICT.
    # Post-fix: untrack-ahead untracks the spool, merge lands clean, rc=0.
    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected clean merge (rc=0), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE CLEAN" in r.stderr, r.stderr
    assert "MERGE CONFLICT" not in r.stderr, r.stderr

    # The spool file survives on disk with its content unchanged (untracked + ignored).
    assert spool_path.exists(), "spool file was removed from disk"
    md5_after = hashlib.md5(spool_path.read_bytes()).hexdigest()
    assert md5_after == md5_before, f"spool content changed: {md5_before} -> {md5_after}"

    # The spool is now untracked (not in ls-files) and ignored (check-ignore matches).
    assert _git(worker, "ls-files", "--error-unmatch", "--", spool_rel).returncode != 0, \
        "spool is still tracked"
    assert _git(worker, "check-ignore", "-q", "--", spool_rel).returncode == 0, \
        "spool is not ignored"

    # The post-merge assert ran and found no tracked paths covered by agents/ ignore rules.
    # (The assert is non-blocking, so its absence does not fail the test; this just
    # confirms it ran by checking that no WARNING line appeared.)
    assert "post-merge assert found tracked paths" not in r.stderr, \
        "post-merge assert found a violation"


def test_untrack_ahead_keeps_clean_copy_on_disk_in_own_merge(tmp_path):
    """ outcome 3 (the clean-side shape): the worker never touched the
    spool since the merge base, so the merge is a plain fast-forward. Pre-fix,
    the merge would DELETE the file from disk before it drained (the rb-12266
    shape). Post-fix, untrack-ahead keeps it on disk, untracked and ignored."""
    origin, worker = _setup_repos(tmp_path)

    # Worker tracks a spool file and pushes its carrier.
    spool_rel = "agents/test-agent/stats.spool"
    _commit_file(worker, spool_rel, "undrained-line\n", "worker: initial spool")
    _must(worker, "push", "-q", "origin", "main")
    _push_carrier(worker, origin)

    # Origin untracks the spool AND ignores it.
    import tempfile
    scratch = Path(tempfile.mkdtemp(prefix="upstream-untrack-", dir=tmp_path))
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(scratch)],
        capture_output=True, text=True, check=True,
    )
    _must(scratch, "config", "user.name", "upstream")
    _must(scratch, "config", "user.email", "upstream@test.local")
    _must(scratch, "rm", "-q", "--", spool_rel)
    (scratch / ".gitignore").write_text("**/stats.spool\n", encoding="utf-8", newline="\n")
    _must(scratch, "add", ".gitignore")
    _must(scratch, "commit", "-q", "-m", "upstream: untrack the spool")
    _must(scratch, "push", "-q", "origin", "main")

    # Worker does NOT touch the spool (the clean-side shape).
    # Run own-merge start. Pre-fix: fast-forward DELETES the spool from disk.
    # Post-fix: untrack-ahead keeps it on disk, untracked and ignored.
    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected clean merge (rc=0), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE CLEAN" in r.stderr, r.stderr

    # The spool file survives on disk with its content unchanged.
    spool_path = worker / spool_rel
    assert spool_path.exists(), "spool file was removed from disk"
    assert spool_path.read_text(encoding="utf-8") == "undrained-line\n", \
        "spool content changed"

    # The spool is now untracked and ignored.
    assert _git(worker, "ls-files", "--error-unmatch", "--", spool_rel).returncode != 0, \
        "spool is still tracked"
    assert _git(worker, "check-ignore", "-q", "--", spool_rel).returncode == 0, \
        "spool is not ignored"
