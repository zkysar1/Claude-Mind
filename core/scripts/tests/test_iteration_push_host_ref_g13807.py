""" — the --ff-only sync tick reports its box to origin as refs/hosts/<name>.

The per-Body cutover lane (store-cutover-check.py) judges a host with no live Body by
its newest Body carrier. A box that only runs the cron tick publishes no carrier, so the
lane read it as an unproven host once its last (closed) Body's base went stale. The tick
is the one process that runs there, so it now pushes `git merge-base HEAD origin/main`,
the value a carrier publishes as `main_base`, to refs/hosts/<hostname>.

Everything here runs the real script against HERMETIC tmp repos (a bare origin and two
clones), so nothing touches the live tree or the real remote. The host name is pinned
through ITERATION_PUSH_HOST_REF_NAME so the result does not depend on the box.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "core" / "scripts" / "iteration-push.sh"

# guard-580/581: never a bare "bash" argv[0], never str(Path) for a script path.
sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))
from _bash_helpers import BASH  # noqa: E402

HOST = "box-a"
REF = f"refs/hosts/{HOST}"


def _git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, check=check)


def _out(repo, *args):
    return _git(repo, *args).stdout.strip()


def _commit(repo, rel, content, msg):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", msg, "--", rel)


def _remote_ref(origin, ref):
    out = subprocess.run(["git", "-C", str(origin), "for-each-ref", "--format=%(objectname)", ref],
                         capture_output=True, text=True, check=True).stdout.strip()
    return out or None


def _pair(tmp_path):
    """A bare origin with one commit, clone `a` (the box under test), clone `b` (a peer)."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
    clones = []
    for name in ("a", "b"):
        c = tmp_path / name
        subprocess.run(["git", "clone", "-q", str(origin), str(c)],
                       capture_output=True, text=True, check=True)
        _git(c, "config", "user.name", f"t-{name}")
        _git(c, "config", "user.email", f"{name}@test.local")
        clones.append(c)
    a, b = clones
    _commit(a, "base.txt", "base\n", "base")
    _git(a, "push", "-q", "-u", "origin", "main")
    _git(b, "pull", "-q", "origin", "main")
    _git(b, "branch", "-q", "--set-upstream-to=origin/main", "main")
    return origin, a, b


def _env(**extra):
    env = os.environ.copy()
    # guard-955: never let a test inherit own-cloud.
    env["STORAGE_BACKEND"] = "local"
    env["ITERATION_PUSH_HOST_REF_NAME"] = HOST
    env.update(extra)
    return env


def _tick(repo, *flags, env=None):
    return subprocess.run(
        [BASH, SCRIPT.as_posix(), "--repo", str(repo), "--ff-only",
         "--fetch-interval-min", "0", *flags],
        capture_output=True, text=True, timeout=120, env=env or _env())


def _advance_origin(b, name="peer.txt"):
    """The peer lands one more commit on origin/main; returns the new tip."""
    _commit(b, name, "x\n", f"peer {name}")
    _git(b, "push", "-q", "origin", "main")
    return _out(b, "rev-parse", "HEAD")


# --- what the tick reports ----------------------------------------------------------
def test_the_tick_reports_its_box_to_origin_after_a_fast_forward(tmp_path):
    origin, a, b = _pair(tmp_path)
    tip = _advance_origin(b)
    assert _remote_ref(origin, REF) is None, "precondition: nothing reported yet"
    r = _tick(a)
    assert r.returncode == 0, r.stderr
    assert _out(a, "rev-parse", "HEAD") == tip, "the tick fast-forwarded"
    assert _remote_ref(origin, REF) == tip
    assert f"host-ref: {REF}" in r.stderr


def test_the_report_follows_the_checkout_not_the_tip_of_origin(tmp_path):
    """The positive control for the whole feature. A tick that cannot fast-forward (here a
    merge in progress, which the tick logs and leaves alone) still reports, and what it
    reports is the checkout's own base. Reporting origin's tip would say a box is current
    that is not, which is the false all-clear the lane exists to prevent."""
    origin, a, b = _pair(tmp_path)
    old = _out(a, "rev-parse", "HEAD")
    tip = _advance_origin(b)
    Path(_out(a, "rev-parse", "--absolute-git-dir"), "MERGE_HEAD").write_text(old + "\n")
    r = _tick(a)
    assert r.returncode == 0, r.stderr
    assert "merge is in progress" in r.stderr
    assert _out(a, "rev-parse", "HEAD") == old, "nothing moved"
    assert _remote_ref(origin, REF) == old
    assert _remote_ref(origin, REF) != tip
    # Control: once the box can fast-forward the report follows it to the tip.
    Path(_out(a, "rev-parse", "--absolute-git-dir"), "MERGE_HEAD").unlink()
    r = _tick(a)
    assert r.returncode == 0, r.stderr
    assert _remote_ref(origin, REF) == tip


def test_local_commits_origin_lacks_are_not_reported(tmp_path):
    """The base is a commit of origin/main, never the box's own HEAD, so another box can
    resolve it. A report naming a commit only this box holds would read as unreadable."""
    origin, a, _ = _pair(tmp_path)
    base = _out(a, "rev-parse", "HEAD")
    _commit(a, "local.txt", "mine\n", "local only")
    assert _out(a, "rev-parse", "HEAD") != base
    r = _tick(a)
    assert r.returncode == 0, r.stderr
    assert _remote_ref(origin, REF) == base


def test_an_unchanged_base_pushes_nothing_and_says_nothing(tmp_path):
    origin, a, b = _pair(tmp_path)
    tip = _advance_origin(b)
    assert "host-ref:" in _tick(a).stderr
    again = _tick(a)
    assert again.returncode == 0, again.stderr
    assert "host-ref:" not in again.stderr, "a tick that changed nothing must stay quiet"
    assert _remote_ref(origin, REF) == tip


def test_a_tick_that_exits_nonzero_still_reports_and_keeps_its_exit_code(tmp_path):
    """An untracked file in the way makes `merge --ff-only` refuse (soft_exit 1, rc 1 under
    --strict). The trap must neither swallow that code nor skip the report."""
    origin, a, b = _pair(tmp_path)
    old = _out(a, "rev-parse", "HEAD")
    _commit(b, "in-the-way.txt", "theirs\n", "peer adds a file")
    _git(b, "push", "-q", "origin", "main")
    (a / "in-the-way.txt").write_text("mine, untracked\n")
    r = _tick(a, "--strict")
    assert r.returncode == 1, f"the tick's own refusal must survive the trap: rc={r.returncode}\n{r.stderr}"
    assert "refused" in r.stderr
    assert _remote_ref(origin, REF) == old


# --- when it does not report --------------------------------------------------------
def test_only_the_ff_only_tick_reports(tmp_path):
    origin, a, b = _pair(tmp_path)
    _advance_origin(b)
    env = _env(MIND_AGENT="testagent", MIND_SID="testsid-0000")
    for flags in (["--no-push"], ["--push-worker-ref"], []):
        r = subprocess.run([BASH, SCRIPT.as_posix(), "--repo", str(a), "--fetch-interval-min", "0",
                            *flags], capture_output=True, text=True, timeout=120, env=env)
        assert r.returncode == 0, (flags, r.stderr)
        assert _remote_ref(origin, REF) is None, f"{flags} reported a host ref"
        assert "host-ref:" not in r.stderr, flags


def test_a_dry_run_tick_reports_nothing(tmp_path):
    origin, a, b = _pair(tmp_path)
    _advance_origin(b)
    r = _tick(a, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert _remote_ref(origin, REF) is None
    assert "host-ref:" not in r.stderr


def test_an_unusable_host_name_reports_nothing_and_is_named(tmp_path):
    origin, a, _ = _pair(tmp_path)
    for bad in ("bad name", "../x", "-x", ".x", "a..b", "x.lock", "x.", "unknown", "a/b", "a~b"):
        r = _tick(a, env=_env(ITERATION_PUSH_HOST_REF_NAME=bad))
        assert r.returncode == 0, (bad, r.stderr)
        assert "not a usable host name" in r.stderr, bad
    out = subprocess.run(["git", "-C", str(origin), "for-each-ref", "refs/hosts/"],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == "", f"a refused name still reached origin: {out}"


# --- when the push cannot land ------------------------------------------------------
def test_an_unreachable_origin_is_logged_and_the_tick_still_succeeds(tmp_path):
    origin, a, _ = _pair(tmp_path)
    _git(a, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    r = _tick(a, "--strict")
    assert r.returncode == 0, r.stderr
    assert f"host-ref: push of {REF} FAILED" in r.stderr
    assert _remote_ref(origin, REF) is None


def test_a_remote_that_declines_the_ref_reads_as_a_failed_push_not_as_a_checkout_behind(tmp_path):
    """Only a non-fast-forward refusal means the checkout is behind its own last report. A
    remote that declines the update for another reason (a hook, a permission) also prints
    "rejected", and calling that "BEHIND" would send the reader to the wrong box."""
    origin, a, _ = _pair(tmp_path)
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nwhile read old new ref; do\n"
                    "  case \"$ref\" in refs/hosts/*) echo 'declined by the test hook' >&2; exit 1;; esac\n"
                    "done\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    r = _tick(a)
    assert r.returncode == 0, r.stderr
    assert f"host-ref: push of {REF} FAILED" in r.stderr
    assert "BEHIND" not in r.stderr and "NOT lowered" not in r.stderr
    assert _remote_ref(origin, REF) is None


def test_a_checkout_behind_its_own_report_cannot_lower_it_and_says_so(tmp_path):
    """The remote refuses to move a ref backwards, and the writer does not force. A box
    reset below its last report therefore keeps the NEWER value on origin; the log says
    so by name instead of pretending the report was updated."""
    origin, a, b = _pair(tmp_path)
    t1 = _out(a, "rev-parse", "HEAD")
    t2 = _advance_origin(b)
    assert _tick(a).returncode == 0
    assert _remote_ref(origin, REF) == t2
    _git(a, "reset", "-q", "--hard", t1)
    Path(_out(a, "rev-parse", "--absolute-git-dir"), "MERGE_HEAD").write_text(t1 + "\n")
    r = _tick(a)
    assert r.returncode == 0, r.stderr
    assert "NOT lowered" in r.stderr and "BEHIND its own last report" in r.stderr
    assert _remote_ref(origin, REF) == t2, "the report was force-lowered"
