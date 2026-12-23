""" -- worker-own-merge.sh start brings a clone over when origin purged a path from its history.

The defect this closes: after a purge on the remote (git-history-purge.sh) every commit that followed the
bad one has a new id there, while a clone still holds the old ones. start fetches origin/main and merges
it, so a clone that had not been brought over would merge the new line into its old one and push that
merge to its carrier ref, which carries the purged object back. The remote refuses the push, and the Body
reads the refusal as a merge wedge. start now runs history-purge-check.sh after its fetch, before it takes
the tree lock and before any merge (iteration-push.sh does the same between its fetch and its merge).

The check reads a lock THIS session holds as its own suite running and answers PENDING. start takes its
own lock under this session's id, so the check has to run first, or it would refuse every migration.

Hermetic: the bare origin and the clone of test_iteration_push_history_purge.py under tmp_path; the purge
on origin is made with the tool itself. Each "did not move" assertion has a run on the same fixture that
does move.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push_history_purge import (  # noqa: E402,F401
    BIG, _git, _holds_bad, _must, _out, _peer_pushes, _purge_origin, _tip, fx)
from test_worker_own_merge import _run_own_merge  # noqa: E402

TREE_LOCK_SH = CORE_SCRIPTS / "tree-lock.sh"
WREF = "refs/workers/test-agent/sid-001"   # the slot of the agent and sid _run_own_merge runs as


def _has_ref(repo, ref):
    return _git(repo, "rev-parse", "--verify", "-q", ref).returncode == 0


def test_start_migrates_the_clone_before_it_merges_origin_main(fx):
    _purge_origin(fx)
    newest = _peer_pushes(fx)
    r = _run_own_merge(fx.box, "start")
    out = _out(r)
    assert r.returncode == 0 and "history-purge: migrated" in out, out
    assert not _holds_bad(fx, fx.box) and not (fx.box / BIG).exists(), out
    assert _git(fx.box, "merge-base", "--is-ancestor", newest, "HEAD").returncode == 0, \
        "origin/main was not taken in: " + out
    assert _must(fx.origin, "rev-parse", WREF) == _tip(fx.box), out
    assert not _holds_bad(fx, fx.origin, WREF), "the carrier holds the purged commit: " + out


def test_start_refuses_while_a_purge_cannot_be_applied_and_merges_nothing(fx):
    _purge_origin(fx)
    newest = _peer_pushes(fx)
    marker = fx.box / ".git" / "CHERRY_PICK_HEAD"
    marker.write_text(fx.d + "\n", encoding="utf-8")
    heads = _must(fx.box, "for-each-ref", "refs/heads")
    r = _run_own_merge(fx.box, "start")
    out = _out(r)
    assert r.returncode == 1 and "history-purge: PENDING" in out and "REFUSED" in out, out
    assert _tip(fx.box) == fx.d and (fx.box / BIG).exists(), "HEAD moved under a pending purge: " + out
    assert _must(fx.box, "for-each-ref", "refs/heads") == heads
    assert not (fx.box / ".git" / "MERGE_HEAD").exists(), "a merge was started: " + out
    assert not _has_ref(fx.origin, WREF), "a carrier was pushed: " + out
    # CONTROL: the operation is over, and the same call migrates and takes the peer's commit in
    marker.unlink()
    r = _run_own_merge(fx.box, "start")
    out = _out(r)
    assert r.returncode == 0 and "history-purge: migrated" in out, out
    assert _git(fx.box, "merge-base", "--is-ancestor", newest, "HEAD").returncode == 0, out
    assert not _holds_bad(fx, fx.origin, WREF), out


def test_a_lock_this_session_holds_for_its_suite_is_neither_migrated_under_nor_released(fx):
    _purge_origin(fx)
    _peer_pushes(fx)
    env = {**os.environ, "MIND_AGENT": "test-agent", "MIND_SID": "sid-001", "STORAGE_BACKEND": "local"}

    def lock(verb, *args):
        return subprocess.run([BASH, str(TREE_LOCK_SH), verb, *args, "--project-root", str(fx.box)],
                              capture_output=True, text=True, timeout=60, env=env)

    taken = lock("acquire", "--reason", "suite", "--ttl", "300")
    assert taken.returncode == 0, taken.stdout + taken.stderr
    r = _run_own_merge(fx.box, "start")
    out = _out(r)
    assert r.returncode == 1 and "this session's own suite holds the working tree" in out, out
    assert _tip(fx.box) == fx.d and (fx.box / BIG).exists(), "HEAD moved under a running suite: " + out
    assert lock("held-by-me").returncode == 0, "start released a lock it did not take: " + out
    # CONTROL: the suite is over, and the same call migrates
    assert lock("release").returncode == 0
    r = _run_own_merge(fx.box, "start")
    assert r.returncode == 0 and "history-purge: migrated" in _out(r), _out(r)
