"""test_iteration_push_conflict_selfheal.py — a merge-tree CONFLICT on a dirty
SELF-namespace file gets the churn self-heal once, before it is reported as a
TRUE conflict (g-306-595).

THE WEDGE (measured 2026-10-18/19: zc-06 13 of 13 real integrates, cc-16 2 of
2). A worker box's COMMITTED copy of a derived, own-cloud-synced file
(agents/<self>/experiential-index.yaml, merge=unspecified) is a stale snapshot
an earlier self-heal committed. Origin's recompute moved the same lines, and the
sync layer has already put origin's bytes in the working tree. Since
g-115-11674 the merge is computed OFF the working tree, so the conflict is
reported BEFORE the dirty-tree refusal that used to reach the churn self-heal.
Nothing ever replaced the snapshot, so every later integrate conflict-aborted
the same way and the box fell further behind.

Hermetic: a bare origin plus two clones under tmp_path, file:// only. "A" is the
wedged worker box (agent alpha), "B" is the reducer that pushes the recompute.

MUTATION OUTCOMES (guard-4166; predicted before the run, then measured on
2026-10-19 with --junit-xml, each mutant applied to iteration-push.sh by
core/scripts/mutation-proof-test.sh; only M3 differed from the prediction):
  M1 no heal (_ip_conflict_healable_paths prints nothing):
      RED   t1, t1b, t2, t4, t6, t8      (they need the heal to run)
      GREEN t3[*], t5                    (the "heal may not run" pins - controls)
  M2 any namespace (the agents/<self>/ test removed):
      RED   t3[other-agent-path], t3[outside-agents-path]
  M3 any conflicted path (the dirty test removed):
      RED   t3[clean-self-path]; measured also t1b and t2, whose clean-tree
            control runs then heal
  M4 any working copy (the existence test removed):
      RED   t3[deleted-self-path]
  M5 no synthesized blocking set (the TAB prefix removed, so git "named" nothing
     and every dirty path counts as blocking):
      RED   t8
  M6 the heal also runs in --dry-run:
      RED   t5
"""
from __future__ import annotations

import os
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
from test_iteration_push import (  # noqa: E402
    PUSH_SH, _clone_pair, _commit_file, _default_flags, _git, _must,
    _refusing_pre_commit_hook, _seed_and_sync, _tip,
)

INDEX = "agents/alpha/experiential-index.yaml"
BASE = "summary:\n  total: 1\nentries:\n- e1\n"
SNAPSHOT = "summary:\n  total: 2\nentries:\n- e1\n- local-e2\n"          # the stale self-heal snapshot (committed on A)
ORIGIN = "summary:\n  total: 3\nentries:\n- e1\n- local-e2\n- origin-e3\n"  # the reducer's recompute (pushed by B)
LOCAL = "summary:\n  total: 9\nentries:\n- e1\n- only-local\n"             # a working copy that disagrees with origin
STREAK = "iteration-push-defer-streak"


def _wedge(tmp_path, path=INDEX, extra=()):
    """A holds a committed stale snapshot of `path`; origin moved the same lines."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {path: BASE, **{p: BASE for p in extra}})
    for p in (path, *extra):
        _commit_file(a, p, SNAPSHOT, f"chore(alpha): pre-merge self-namespace churn (stale snapshot of {p})")
        _commit_file(b, p, ORIGIN, f"reducer recompute of {p}")
    _must(b, "push", "-q", "origin", "main")
    return origin, a, b


def _conflicts_at_the_committed_tip(a):
    """Control: the fixture really conflicts when only COMMITTED content is merged.
    Without it, a green heal test could be a fixture that never conflicted."""
    _must(a, "fetch", "-q", "origin", "main")
    r = _git(a, "merge-tree", "--write-tree", "--name-only", "HEAD", "origin/main")
    assert r.returncode == 1, f"fixture does not conflict at the committed tip: {r.stdout}{r.stderr}"
    return [ln for ln in r.stdout.splitlines()[1:] if ln and not ln.startswith(("Auto-merging", "CONFLICT"))]


def _integrate(a, *flags, agent="alpha"):
    """The worker loop's call: fetch + integrate, never push."""
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--no-push", *flags)],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "MIND_AGENT": agent},
    )


def _put(a, path, text):
    (a / path).write_text(text, encoding="utf-8", newline="\n")


def test_t1_a_dirty_self_file_conflict_is_healed_by_committing_the_working_copy(tmp_path):
    origin, a, b = _wedge(tmp_path)
    assert _conflicts_at_the_committed_tip(a) == [INDEX]
    _put(a, INDEX, ORIGIN)                      # the bytes the sync layer delivered
    r = _integrate(a, "--strict")
    err = r.stderr
    assert r.returncode == 0, err
    assert "running the churn self-heal once (g-306-595)" in err, err
    assert "committing 1 SELF-namespace file(s) pre-merge" in err, err
    assert "the merge retry landed clean (g-306-595)" in err, err
    assert "MERGE CONFLICT" not in err, err
    assert _git(a, "merge-base", "--is-ancestor", _tip(b), "HEAD").returncode == 0, err
    assert not (a / ".git" / "MERGE_HEAD").exists()
    assert (a / INDEX).read_text(encoding="utf-8") == ORIGIN
    assert _must(a, "show", f"HEAD:{INDEX}") == ORIGIN.strip()
    assert _must(a, "status", "--porcelain") == ""
    assert "chore(alpha): pre-merge self-namespace churn" in _must(a, "log", "--format=%s", "-6")
    assert not (a / ".git" / STREAK).exists()


def test_t1b_a_conflict_streak_resets_when_the_heal_lands(tmp_path):
    origin, a, b = _wedge(tmp_path)
    r1 = _integrate(a)                          # clean tree: nothing to heal, a TRUE conflict as far as this run can tell
    assert r1.returncode == 0, r1.stderr        # fail-soft
    assert "MERGE CONFLICT with" in r1.stderr, r1.stderr
    assert "g-306-595" not in r1.stderr, r1.stderr
    streak = a / ".git" / STREAK
    assert streak.is_file() and streak.read_text().split()[0] == "1"
    _put(a, INDEX, ORIGIN)
    r2 = _integrate(a, "--strict")
    assert r2.returncode == 0, r2.stderr
    assert "the merge retry landed clean (g-306-595)" in r2.stderr, r2.stderr
    assert not streak.exists(), "the streak must reset once the heal integrates"


def test_t2_a_heal_that_cannot_resolve_it_leaves_a_true_conflict_and_keeps_the_bytes(tmp_path):
    origin, a, b = _wedge(tmp_path)
    assert _conflicts_at_the_committed_tip(a) == [INDEX]
    _put(a, INDEX, LOCAL)                       # disagrees with origin: committing it cannot make the merge clean
    head_before = _tip(a)
    r = _integrate(a, "--strict")
    err = r.stderr
    assert r.returncode == 1, err
    assert "running the churn self-heal once (g-306-595)" in err, err
    assert "did not clear the conflict" in err, err
    assert "MERGE CONFLICT with" in err and "TRUE cross-machine content conflict" in err, err
    assert "merge DEFERRED (rc=" not in err, err      # the caller's dirty-tree defer line, not a conflict report
    assert not (a / ".git" / "MERGE_HEAD").exists()
    # the dirty bytes live in exactly ONE new commit, and the tree still holds them
    assert _must(a, "rev-list", "--count", f"{head_before}..HEAD") == "1"
    assert _must(a, "show", f"HEAD:{INDEX}") == LOCAL.strip()
    assert (a / INDEX).read_text(encoding="utf-8") == LOCAL
    assert (a / ".git" / STREAK).read_text().split()[0] == "1"
    # the file is clean now, so a second run has nothing to heal and adds no commit
    r2 = _integrate(a, "--strict")
    assert r2.returncode == 1, r2.stderr
    assert "running the churn self-heal once" not in r2.stderr, r2.stderr
    assert _must(a, "rev-list", "--count", f"{head_before}..HEAD") == "1"


@pytest.mark.parametrize("case", ["other-agent-path", "outside-agents-path", "clean-self-path", "deleted-self-path"])
def test_t3_a_conflict_the_heal_may_not_touch_is_reported_untouched(tmp_path, case):
    path = {"other-agent-path": "agents/zeta/experiential-index.yaml",
            "outside-agents-path": "core/derived-index.yaml"}.get(case, INDEX)
    origin, a, b = _wedge(tmp_path, path)
    assert _conflicts_at_the_committed_tip(a) == [path]
    if case == "deleted-self-path":
        (a / path).unlink()                     # no working copy: nothing was delivered that could be committed
    elif case != "clean-self-path":
        _put(a, path, ORIGIN)                   # dirty, and it would resolve the merge - the heal still must not run
    head_before = _tip(a)
    r = _integrate(a, "--strict")
    err = r.stderr
    assert r.returncode == 1, err
    assert "MERGE CONFLICT with" in err, err
    assert "g-306-595" not in err, f"the heal ran on a path it may not touch: {err}"
    assert _tip(a) == head_before
    assert not (a / ".git" / "MERGE_HEAD").exists()
    if case == "deleted-self-path":
        assert not (a / path).exists()
    elif case != "clean-self-path":
        assert (a / path).read_text(encoding="utf-8") == ORIGIN


def test_t4_a_refused_heal_commit_reports_the_original_conflict_and_the_control_heals(tmp_path):
    origin, a, b = _wedge(tmp_path)
    _put(a, INDEX, ORIGIN)
    needle = "REFUSED-BY-HOOK-g-306-595"
    hook = _refusing_pre_commit_hook(a, needle)
    head_before = _tip(a)
    r = _integrate(a, "--strict")
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert needle in out, f"the hook's refusal text must reach the reader: {out}"
    assert "did not clear the conflict" in out, out
    assert "MERGE CONFLICT with" in out and "TRUE cross-machine content conflict" in out, out
    assert "merge DEFERRED (rc=" not in out, f"a refused heal was relabeled as the dirty-tree defer: {out}"
    assert _tip(a) == head_before
    assert (a / INDEX).read_text(encoding="utf-8") == ORIGIN
    # CONTROL (guard-3534): remove ONLY the hook and the same working tree heals.
    hook.unlink()
    r2 = _integrate(a, "--strict")
    out2 = r2.stdout + r2.stderr
    assert r2.returncode == 0, out2
    assert needle not in out2
    assert "the merge retry landed clean (g-306-595)" in out2, out2


def test_t5_dry_run_never_heals(tmp_path):
    origin, a, b = _wedge(tmp_path)
    _must(a, "fetch", "-q", "origin", "main")   # --dry-run never fetches: give it a commit to be behind on
    _put(a, INDEX, ORIGIN)
    head_before = _tip(a)
    r = _integrate(a, "--dry-run", "--strict")
    assert r.returncode == 0, r.stderr
    assert "WOULD merge before pushing" in r.stderr, r.stderr   # the dry-run guard was reached
    assert "g-306-595" not in r.stderr, r.stderr
    assert _tip(a) == head_before
    assert (a / INDEX).read_text(encoding="utf-8") == ORIGIN


def test_t6_a_mixed_conflict_is_narrowed_to_the_path_the_heal_cannot_fix(tmp_path):
    other = "agents/alpha/other-derived.yaml"
    origin, a, b = _wedge(tmp_path, INDEX, extra=(other,))
    assert sorted(_conflicts_at_the_committed_tip(a)) == sorted([INDEX, other])
    _put(a, INDEX, ORIGIN)                      # resolves its conflict
    _put(a, other, LOCAL)                       # does not
    r = _integrate(a, "--strict")
    err = r.stderr
    assert r.returncode == 1, err
    lines = [ln for ln in err.splitlines() if "conflicted paths (" in ln]
    assert lines, err
    assert "other-derived.yaml" in lines[-1] and "experiential-index.yaml" not in lines[-1], (
        f"the last conflict report must name only what the heal could not fix: {lines}")
    assert _must(a, "show", f"HEAD:{INDEX}") == ORIGIN.strip()
    assert not (a / ".git" / "MERGE_HEAD").exists()


def test_t8_unrelated_dirty_paths_neither_veto_the_heal_nor_get_touched(tmp_path):
    sibling, shared = "agents/zeta/notes.yaml", "core/shared.txt"
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {INDEX: BASE, sibling: BASE, shared: BASE})
    _commit_file(a, INDEX, SNAPSHOT, "chore(alpha): pre-merge self-namespace churn (stale snapshot)")
    _commit_file(b, INDEX, ORIGIN, "reducer recompute")
    _must(b, "push", "-q", "origin", "main")
    assert _conflicts_at_the_committed_tip(a) == [INDEX]
    _put(a, INDEX, ORIGIN)
    _put(a, sibling, LOCAL)                     # a sibling's churn: dirty, but not a path the conflict names
    _put(a, shared, LOCAL)                      # shared work in progress, likewise
    r = _integrate(a, "--strict")
    err = r.stderr
    assert r.returncode == 0, err
    assert "the merge retry landed clean (g-306-595)" in err, err
    assert "committing 1 SELF-namespace file(s) pre-merge" in err, err
    for p in (sibling, shared):
        assert (a / p).read_text(encoding="utf-8") == LOCAL, f"{p} was touched by the heal: {err}"
    assert sorted(_git(a, "status", "--porcelain").stdout.splitlines()) == [f" M {sibling}", f" M {shared}"]
