"""test_iteration_push_head_moved_retry.py — a commit landing between the merge
computation and the landing no longer leaves the checkout behind (g-378-19991).

`_ip_merge_upstream` computes the merge off the working tree (`merge-tree
--write-tree`), lands it with `merge --ff-only`, and refuses when HEAD moved
underneath (g-378-19943 named the shape). g-378-19991 outcome 1: the refusal
must not end the iteration — the merge is recomputed from the NEW HEAD and
landed, under a bounded retry, so the checkout is not left behind by a race
another session's commit opened.

Hermetic: a bare origin plus two clones under tmp_path, file:// only, driven
through the same git shim shape test_iteration_push.py uses to plant the
commit mid-merge.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push import (  # noqa: E402
    _clone_pair, _commit_file, _default_flags, _must, _run_push_env,
    _run_push_shadowed, _seed_and_sync, _tip, _head_moves_shim, _streak_shape,
)


def test_head_moved_retry_recomputes_and_lands_in_the_same_run(tmp_path):
    """ outcome 1: a commit lands between merge-tree and the
    fast-forward. Pre-fix the integrate defers (head-moved) and the checkout is
    left behind until the NEXT iteration. Post-fix the bounded retry recomputes
    from the new HEAD and lands the merge in THIS run."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"core/scripts/live.sh": "echo v1\n"})
    _commit_file(b, "base.txt", "base v2\n", "B: base v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/mine.sh", "echo mine\n", "A: framework work")  # a true merge

    a_before = _tip(a)
    (a / "core/scripts/live.sh").write_text("echo a live edit\n", encoding="utf-8", newline="\n")

    # The shim commits in `a` just before the FIRST `merge --ff-only`: another
    # session's commit lands between commit-tree and the fast-forward.
    r = _run_push_shadowed(_head_moves_shim(tmp_path, a, "1"), a, *_default_flags("--strict"))

    moved = _tip(a)
    assert moved != a_before, "control: the other session's commit never landed"
    # The racer commit is in history; HEAD is the merge commit that landed it.
    assert _must(a, "log", "--format=%s") .count("other session") >= 1, r.stderr
    assert "Merge remote-tracking branch" in _must(a, "log", "-1", "--format=%s"), r.stderr

    # The race was detected (control: the head-moved shape fired at least once).
    assert "head-moved" in r.stderr, r.stderr

    # Outcome 1: the merge was RECOMPUTED and LANDED in this run, not deferred.
    assert r.returncode == 0, f"integrate should recompute and land, not defer:\n{r.stderr}"
    assert "push OK" in r.stderr, r.stderr

    # The merge commit carries both sides' work.
    assert "base v2" in _must(a, "show", "HEAD:base.txt"), r.stderr
    assert "echo mine" in _must(a, "show", "HEAD:core/scripts/mine.sh"), r.stderr
    # The live edit survives (the recompute ran off the working tree, not over it).
    assert (a / "core/scripts/live.sh").read_text() == "echo a live edit\n"
    # No defer streak: the race was resolved within the run.
    assert not (a / ".git" / "iteration-push-defer-streak").exists(), r.stderr


def test_head_moved_retry_is_bounded_a_persistent_racer_still_defers(tmp_path):
    """ outcome 1 (bounded): the retry is BOUNDED. A racer that
    commits on EVERY ff-only attempt exhausts the retry budget and the integrate
    defers with the head-moved shape — it does not spin forever."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"core/scripts/live.sh": "echo v1\n"})
    _commit_file(b, "base.txt", "base v2\n", "B: base v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/mine.sh", "echo mine\n", "A: framework work")

    # The shim commits before EVERY ff-only: a persistent racer.
    r = _run_push_shadowed(_head_moves_shim(tmp_path, a, "1 2 3 4 5"), a, *_default_flags("--strict"))

    # Bounded: the integrate gives up and defers with the head-moved shape.
    assert r.returncode == 1, f"a persistent racer must exhaust the budget and defer:\n{r.stderr}"
    assert "head-moved" in r.stderr, r.stderr
    # The defer is the head-moved shape, not a dirty-defer.
    assert _streak_shape(a) == ["1", "head-moved"], r.stderr


def test_head_moved_retry_next_run_lands_when_racer_stops(tmp_path):
    """ outcome 1: after a bounded defer, the NEXT run (racer gone)
    recomputes from the new HEAD and lands cleanly — the checkout is not left
    behind permanently."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"core/scripts/live.sh": "echo v1\n"})
    _commit_file(b, "base.txt", "base v2\n", "B: base v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/mine.sh", "echo mine\n", "A: framework work")

    # First run: the racer commits on every ff-only, exhausting the budget.
    r1 = _run_push_shadowed(_head_moves_shim(tmp_path, a, "1 2 3 4 5"), a, *_default_flags("--strict"))
    assert r1.returncode == 1 and "head-moved" in r1.stderr, r1.stderr

    # Second run: plain git (racer gone). The recompute from the new HEAD lands.
    r2 = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r2.returncode == 0, f"the next run should land cleanly:\n{r2.stderr}"
    assert "push OK" in r2.stderr, r2.stderr
    assert "base v2" in _must(a, "show", "HEAD:base.txt"), r2.stderr
    assert not (a / ".git" / "iteration-push-defer-streak").exists(), r2.stderr