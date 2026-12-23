""" -- iteration-push.sh brings a clone over when origin purged a path from its history.

The defect this closes: after a purge on the remote (git-history-purge.sh) every commit that
followed the bad one has a new id there, while each clone still holds the old ones. The next
sync would merge the remote's new line into the clone's old one, and the remote refuses the
push that carries the purged object back, so the box could not publish again until someone ran
the purge on it by hand. iteration-push.sh now calls history-purge-check.sh after its fetch and
before any merge.

Hermetic: a bare origin and plain clones under tmp_path. The purge on origin is made with the
tool itself. Each "did not move" assertion has a run on the same fixture that does move.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push_tick_age_floor import (  # noqa: E402,F401
    PUSH_SH, _commit_file, _env, _git, _must, _out, _probe, _tip, dead_daemon_hop)

TOOL = CORE_SCRIPTS / "git-history-purge.py"
REG = "core/config/history-purges.tsv"
BIG = "big/blob.bin"


class Fx:
    pass


def _clone(fx, name):
    c = fx.root / name
    subprocess.run(["git", "clone", "-q", str(fx.origin), str(c)], capture_output=True, text=True, check=True)
    _must(c, "config", "user.name", f"test-{name}")
    _must(c, "config", "user.email", f"{name}@test.local")
    return c


@pytest.fixture()
def fx(tmp_path):
    """origin: A - BAD(adds the big file) - C - D(lists the purge ahead of it), and one clone at D."""
    f = Fx()
    f.root = tmp_path
    f.origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(f.origin)], capture_output=True, text=True, check=True)
    _must(f.origin, "config", "receive.denyNonFastForwards", "true")
    seed = _clone(f, "seed")
    _commit_file(seed, "base.txt", "base\n", "A")
    _commit_file(seed, BIG, "x" * 5000 + "\n", "BAD adds the big file")
    f.bad = _tip(seed)
    _commit_file(seed, "notes.txt", "one\n", "C")
    _commit_file(seed, REG, "# purges\n%s\t%s\n" % (f.bad, BIG), "D lists the purge")
    f.d = _tip(seed)
    _must(seed, "push", "-q", "-u", "origin", "main")
    f.box = _clone(f, "box")
    return f


def _purge_origin(fx):
    p = subprocess.run([sys.executable, str(TOOL), "--repo", str(fx.origin), "--bad", fx.bad, "--path", BIG, "--apply"],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    return _must(fx.origin, "rev-parse", "refs/heads/main")


def _peer_pushes(fx, rel="peer.txt"):
    """A box that is already on the new line commits and pushes: what the clone under test must take in."""
    peer = _clone(fx, "peer-" + rel.replace(".", "-"))
    _commit_file(peer, rel, "peer\n", "F from a peer")
    _must(peer, "push", "-q", "origin", "main")
    return _tip(peer)


def _holds_bad(fx, repo, rev="HEAD"):
    return _git(repo, "merge-base", "--is-ancestor", fx.bad, rev).returncode == 0


def _run(repo, *args, env=None):
    return subprocess.run([BASH, str(PUSH_SH), "--repo", str(repo), "--fetch-interval-min", "0", *args],
                          capture_output=True, text=True, timeout=180, env=_env(env))


def test_the_tick_migrates_an_idle_clone_and_then_fast_forwards_it(fx, tmp_path):
    env, _ = _probe(tmp_path, "noloop - no loop runs on this box")
    r = _run(fx.box, "--ff-only", env=env)
    assert "history-purge" not in _out(r), "origin made no purge yet, so the list is only a list: " + _out(r)
    assert _tip(fx.box) == fx.d
    _purge_origin(fx)
    newest = _peer_pushes(fx)
    r = _run(fx.box, "--ff-only", env=env)
    out = _out(r)
    assert r.returncode == 0 and "history-purge: migrated" in out, out
    assert _tip(fx.box) == newest == _must(fx.origin, "rev-parse", "refs/heads/main"), out
    assert not _holds_bad(fx, fx.box) and not (fx.box / BIG).exists()
    assert _must(fx.box, "status", "--porcelain") == ""
    assert _must(fx.box, "rev-list", "--merges", "--count", "HEAD") == "0", "the old and new lines were joined: " + out


def test_a_loop_push_migrates_first_and_the_unpushed_commit_lands_as_a_fast_forward(fx):
    _commit_file(fx.box, "mine.txt", "mine\n", "E, not pushed")
    new_main = _purge_origin(fx)
    r = _run(fx.box, "--min-commits", "1", "--strict")
    out = _out(r)
    assert r.returncode == 0 and "history-purge: migrated" in out and "push OK" in out, out
    landed = _must(fx.origin, "rev-parse", "refs/heads/main")
    assert landed == _tip(fx.box) and _must(fx.origin, "rev-parse", "refs/heads/main~1") == new_main, out
    assert _must(fx.origin, "log", "-1", "--format=%s", "refs/heads/main") == "E, not pushed"
    assert not _holds_bad(fx, fx.origin, "refs/heads/main")


def test_dry_run_only_says_so_and_no_fetch_still_migrates_before_its_merge(fx):
    new_main = _purge_origin(fx)
    _must(fx.box, "fetch", "-q", "origin")          # origin/main here is now the new line
    refs = _must(fx.box, "for-each-ref")
    r = _run(fx.box, "--dry-run")
    assert "history-purge: dry-run" in _out(r), _out(r)
    assert _must(fx.box, "for-each-ref") == refs and (fx.box / BIG).exists()
    # --no-fetch skips the fetch, not the merge of the last-known origin ref: left unchecked it
    # would join the two lines (measured on this fixture before the check covered it).
    r = _run(fx.box, "--no-fetch")
    assert "history-purge: migrated" in _out(r), _out(r)
    assert _tip(fx.box) == new_main and not _holds_bad(fx, fx.box)
    assert _must(fx.box, "rev-list", "--merges", "--count", "HEAD") == "0", _out(r)


def test_a_purge_that_cannot_be_applied_yet_ends_the_run_before_any_merge(fx):
    _purge_origin(fx)
    newest = _peer_pushes(fx)
    marker = fx.box / ".git" / "CHERRY_PICK_HEAD"
    marker.write_text(fx.d + "\n", encoding="utf-8")
    r = _run(fx.box, "--no-push", "--strict")
    out = _out(r)
    assert r.returncode == 0, out
    assert "history-purge: PENDING" in out and "no merge and no push in this run" in out, out
    assert _tip(fx.box) == fx.d and (fx.box / BIG).exists(), "HEAD moved under a pending purge: " + out
    assert not (fx.box / ".git" / "MERGE_HEAD").exists()
    # CONTROL: the operation is over, and the same run migrates and takes the peer's commit in
    marker.unlink()
    r = _run(fx.box, "--no-push", "--strict")
    out = _out(r)
    assert "history-purge: migrated" in out and _tip(fx.box) == newest, out
    assert _must(fx.box, "rev-list", "--merges", "--count", "HEAD") == "0", out


def test_the_seat_publish_keeps_its_promise_that_head_does_not_move(fx, tmp_path):
    _purge_origin(fx)
    _must(fx.box, "fetch", "-q", "origin")
    refs = _must(fx.box, "for-each-ref")
    env, _ = _probe(tmp_path, "noloop - no loop runs on this box")
    for mode in ("--publish-assistant", "--publish-worker"):
        r = _run(fx.box, mode, "--worker-ref-agent", "alpha", "--worker-ref-sid", "sid-1", env=env)
        assert "history-purge" not in _out(r), mode + " moved toward a migration: " + _out(r)
        assert _must(fx.box, "for-each-ref") == refs and _tip(fx.box) == fx.d
