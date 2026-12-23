"""test_iteration_commit_lock_liveness.py — regression test for .

Two defects in iteration-commit.sh's worktree lock, both reproduced against
production bytes before the fix (measured 2026-12-22):

  1. STEAL: the lock timestamp is written once at acquisition and never renewed.
     A run whose hold crosses ITERATION_COMMIT_LOCK_STALE_S (default 30s) while
     a long stage is still running — the session-scan ancestry walk, a large
     commit — is force-released by a concurrent run, which then takes a lock the
     first run still holds. Both runs proceed with no mutual exclusion.

  2. TRAP: the EXIT trap is an unconditional `rm -rf "$LOCK_DIR"`. When the
     stolen-from run finally exits, it deletes the NEW holder's lock, so the
     new holder runs with no lock at all.

The fix (this file's subject):
  - a liveness refresher renews the timestamp while the holder file still
    carries this run's per-run token AND the main process is still alive
    (kill -0 guard — an orphaned refresher must not immortalize a dead holder);
  - the holder file carries a per-run token, not the agent name, so two runs of
    the SAME agent are distinguishable;
  - the release trap removes the lock ONLY when the holder file still carries
    this run's token, so a run whose lock was taken deletes nothing on exit.

Outcomes under test (g-378-19314 verification outcome 2):
  (a) a run holding the lock PAST the stale threshold keeps it — a second run
      does NOT take it (it waits, or errors; it never force-releases);
  (b) a run whose lock was taken does NOT delete the new holder's lock on exit.

Both tests run iteration-commit.sh as PRODUCTION BYTES (copied verbatim, never
re-implemented), with a PATH shim that makes `git status` sleep so the hold
crosses the stale threshold while the run is still alive. The git shim passes
every non-status command through to the real git, so the run completes its dry
run normally.

Pattern mirrors g378-19314-lock-repro.sh (the reproduction) and
test_iteration_commit_worktree_index_lock.py (production-bytes discipline).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
ITERATION_COMMIT_SH = CORE_SCRIPTS / "iteration-commit.sh"

sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH  # noqa: E402

SID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"


def _git(repo: Path, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, timeout=15,
                          capture_output=True, text=True).stdout


def _hermetic_env(**overrides) -> dict:
    prefixes = ("MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_",
                "RUNTIME_", "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_",
                "MIND_", "BODY_")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(prefixes) and k != "PROJECT_ROOT"}
    env.update(overrides)
    return env


def _make_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@test.com")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "agents" / "alpha" / "session").mkdir(parents=True)
    (repo / "agents" / "alpha" / "self.md").write_text("# alpha\n")
    (repo / "core" / "scripts").mkdir(parents=True)
    (repo / ".gitignore").write_text("**/session/\n__pycache__/\n")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    # A dirty file that THIS session's edit log records, so the session-scope
    # scan keeps it and the run lingers on the lock long enough to observe. An
    # unrecorded file is filtered 'not-this-session' and the run exits before
    # the lock can be watched.
    (repo / "dirty.txt").write_text("dirty\n")
    log = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
    import json
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"file": "dirty.txt", "mtime": int(time.time()),
                             "edit_ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                             "goal_id": "", "sid": SID_A}) + "\n")
    return repo


def _make_shim(tmp: Path) -> Path:
    """A dir holding a verbatim copy of iteration-commit.sh + its launcher +
    a null team-state shim + a PATH `git` that sleeps only for `git status`."""
    shim = tmp / "shim"
    shim.mkdir()
    target = shim / "iteration-commit.sh"
    target.write_bytes(ITERATION_COMMIT_SH.read_bytes())
    target.chmod(0o755)
    launcher = CORE_SCRIPTS / "_python_launcher.sh"
    shutil.copyfile(launcher, shim / launcher.name)
    ts = shim / "team-state-read.sh"
    ts.write_text("#!/usr/bin/env bash\necho null\nexit 0\n")
    ts.chmod(0o755)
    bin_dir = shim / "bin"
    bin_dir.mkdir()
    git_shim = bin_dir / "git"
    # The script calls `git -C "$REPO" status ...`, so the verb is NOT argv[1]:
    # scan every argument for the verb before deciding to sleep.
    git_shim.write_text(
        "#!/usr/bin/env bash\n"
        "for a in \"$@\"; do\n"
        "  if [[ \"$a\" == \"status\" ]]; then\n"
        "    sleep \"${GIT_STATUS_SHIM_SLEEP:-0}\"\n"
        "    break\n"
        "  fi\n"
        "done\n"
        "exec /usr/bin/git \"$@\"\n"
    )
    git_shim.chmod(0o755)
    return shim


def _run_bg(shim: Path, repo: Path, tag: str, status_sleep: float,
            out: Path, stale_s: int = 2, wait_s: int = 5):
    env = _hermetic_env(
        MIND_AGENT="alpha",
        ITERATION_COMMIT_LOCK_STALE_S=str(stale_s),
        ITERATION_COMMIT_LOCK_WAIT_S=str(wait_s),
        GIT_STATUS_SHIM_SLEEP=str(status_sleep),
        PATH=f"{shim / 'bin'}:{os.environ['PATH']}",
    )
    fh = out.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [BASH, str(shim / "iteration-commit.sh"),
         "--goal-id", f"g-378-19314-lock-{tag}",
         "--title", f"lock liveness {tag}",
         "--outcome", "deep", "--type", "fix",
         "--repo", str(repo),
         "--session-sid", SID_A, "--dry-run"],
        stdout=fh, stderr=subprocess.STDOUT, env=env,
    )
    return proc, fh


def _wait_for_lock(repo: Path, timeout: float = 10.0) -> bool:
    lock = repo / ".iteration-commit-lock"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if lock.is_dir():
            return True
        time.sleep(0.2)
    return False


def _lock_holder(repo: Path) -> str:
    holder = repo / ".iteration-commit-lock" / "holder"
    return holder.read_text(encoding="utf-8") if holder.exists() else ""


def _lock_age(repo: Path) -> float:
    ts = repo / ".iteration-commit-lock" / "timestamp"
    if not ts.exists():
        return -1.0
    return time.time() - float(ts.read_text(encoding="utf-8").strip())


def test_live_lock_past_threshold_is_not_stolen(tmp_path):
    """Outcome 2a: run A holds the lock well past the stale threshold (its
    `git status` sleeps); run B must NOT force-release it. With the refresher,
    A's timestamp is renewed every tick, so B waits out its max-wait and errors
    rc=2 instead of stealing. Against the pre-fix script B would WARN
    'stale lock detected' and take the lock."""
    repo = _make_repo(tmp_path)
    shim = _make_shim(tmp_path)
    out_a = tmp_path / "a.out"
    out_b = tmp_path / "b.out"

    # A: status sleeps 12s, stale threshold 2s -> A's hold crosses the threshold
    # many times over while A is still alive and mid-stage.
    proc_a, fh_a = _run_bg(shim, repo, "A", status_sleep=12.0, out=out_a)
    assert _wait_for_lock(repo), "run A never acquired the lock"
    holder_a = _lock_holder(repo)
    assert holder_a, "lock holder file is empty"

    # Let A's hold cross the stale threshold (age > 2s) while A is still alive.
    time.sleep(3)
    age_at_check = _lock_age(repo)
    # The refresher must have kept the timestamp young (age < stale threshold).
    assert age_at_check < 2.0, (
        f"refresher did not renew the timestamp: age={age_at_check:.1f}s "
        ">= stale threshold 2s — the lock would be force-released")

    # B: started while A's hold is (nominally) stale, max-wait only 3s — far
    # shorter than A's 12s hold. B must NOT steal: it waits out its window and
    # errors rc=2 while A still holds the lock. The pre-fix script would WARN
    # 'stale lock detected' and take the lock from under A.
    proc_b, fh_b = _run_bg(shim, repo, "B", status_sleep=0.0, out=out_b,
                           stale_s=2, wait_s=3)
    rc_b = proc_b.wait(timeout=30)
    fh_b.close()
    b_out = out_b.read_text(encoding="utf-8")

    # B must never see a 'stale lock' WARN naming A's live lock, and must not
    # have taken it: B's exit is rc=2 (max-wait exhausted).
    assert "stale lock detected" not in b_out, (
        f"run B force-released A's LIVE lock:\n{b_out}")
    assert rc_b == 2, (
        f"run B should have errored rc=2 after its max-wait, not succeeded: "
        f"rc={rc_b}\n{b_out}")

    # A is still mid-hold (12s status sleep). Clean up: let it finish.
    proc_a.wait(timeout=30)
    fh_a.close()

    # After both exit, the lock must be gone (A owned it and released it).
    assert not (repo / ".iteration-commit-lock").exists(), (
        "lock dir survived both runs' exit")


def test_taken_lock_is_not_deleted_by_the_old_holder(tmp_path):
    """Outcome 2b: a run whose lock was taken does NOT delete the new holder's
    lock on exit. Simulated deterministically: run A takes the lock, the test
    then force-replaces A's lock with run B's (as a steal would), and A exits.
    With the owner-check trap, A's trap sees a holder token that is NOT its own
    and removes nothing — B's lock survives. Against the pre-fix script A's
    unconditional trap would rm -rf B's lock."""
    repo = _make_repo(tmp_path)
    shim = _make_shim(tmp_path)
    out_a = tmp_path / "a.out"

    # A: status sleeps 4s so A holds the lock for the whole test.
    proc_a, fh_a = _run_bg(shim, repo, "A", status_sleep=4.0, out=out_a,
                           stale_s=30, wait_s=30)
    assert _wait_for_lock(repo), "run A never acquired the lock"
    holder_a = _lock_holder(repo)
    assert holder_a, "lock holder file is empty"

    # Simulate the steal: replace A's lock with B's token + fresh timestamp,
    # exactly as a force-releasing run B would leave it.
    lock = repo / ".iteration-commit-lock"
    (lock / "holder").write_text("bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb-runB")
    (lock / "timestamp").write_text(str(int(time.time())))

    # Let A exit. Its owner-check trap must see the foreign holder and no-op.
    rc_a = proc_a.wait(timeout=30)
    fh_a.close()

    # B's lock (the replaced one) must STILL exist: A did not delete it.
    assert (repo / ".iteration-commit-lock").is_dir(), (
        "run A's exit trap deleted the NEW holder's lock — the owner-check "
        "trap did not fire")
    assert _lock_holder(repo) == "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb-runB", (
        "the new holder's token was overwritten or removed")

    # Clean up the simulated B lock so the test leaves no residue.
    shutil.rmtree(repo / ".iteration-commit-lock", ignore_errors=True)


def test_sigkill_holder_does_not_immortalize_the_lock(tmp_path):
    """The kill -0 guard: a SIGKILLed main script never runs its trap, and an
    orphaned refresher left unguarded would refresh a DEAD holder's timestamp
    forever — an immortal lock. With the guard, the refresher exits when the
    main process dies, so the lock goes stale on the normal threshold."""
    repo = _make_repo(tmp_path)
    shim = _make_shim(tmp_path)
    out_a = tmp_path / "a.out"

    proc_a, fh_a = _run_bg(shim, repo, "A", status_sleep=10.0, out=out_a,
                           stale_s=2, wait_s=30)
    assert _wait_for_lock(repo), "run A never acquired the lock"

    # SIGKILL the main script (no trap runs). The refresher is orphaned.
    proc_a.kill()
    proc_a.wait(timeout=10)
    fh_a.close()

    # The lock dir still exists (no trap ran), but the refresher must stop
    # renewing once it notices the main PID is gone. Wait past a few ticks.
    time.sleep(4)
    age = _lock_age(repo)
    assert age > 0, "timestamp file vanished"
    # The refresher's sleep is 1s; after the kill it should notice within ~2s
    # and stop. By 4s the timestamp must be at least ~3s old (not renewed).
    assert age >= 3.0, (
        f"orphaned refresher is still renewing a DEAD holder's timestamp: "
        f"age={age:.1f}s — the lock would be immortal")

    # Clean up.
    shutil.rmtree(repo / ".iteration-commit-lock", ignore_errors=True)
