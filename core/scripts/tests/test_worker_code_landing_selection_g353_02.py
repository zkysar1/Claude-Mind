""": the worker code-landing gate selects only what its unit authored.

The first close on a box that had pulled the gate (g-306-705) was refused with
"cherry-pick ... is a merge but no -m option was given" for a unit that changed no
code. Three defects sat behind it, each pinned below against a throwaway git repo:

  1. _goal_record passed flags that aspirations-query.sh refuses (g-115-4733), so the
     claim time was never read and the ledger window was the whole ledger.
  2. A merge commit was selected; git cannot cherry-pick one without -m.
  3. A commit naming ANOTHER goal was attributed by ledger overlap alone, and a commit
     the target already carried stopped the pick as a conflict.

WCLG_GATE_UNDER_TEST points the same tests at another copy of the gate: pointed at the
copy from before g-353-02 they fail (the mutation proof, guard-1475).
"""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

GATE_PATH = Path(os.environ.get("WCLG_GATE_UNDER_TEST") or SCRIPTS / "worker-code-landing-gate.py")


def _load_gate():
    spec = importlib.util.spec_from_file_location("wclg_under_test", GATE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load_gate()

_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
_WHEN = datetime(2026, 12, 14, 3, 20)


def git(repo, *args, check=True):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=_ENV)
    if check and p.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed rc={p.returncode}: {p.stderr or p.stdout}")
    return p.stdout.strip()


def commit_file(repo, rel, text, msg):
    path = Path(repo) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", rel)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", ".")
    git(r, "symbolic-ref", "HEAD", "refs/heads/main")
    commit_file(r, "core/base.py", "base\n", "base")
    git(r, "branch", "target")
    git(r, "checkout", "-q", "-b", "work")
    return r


def _hand_resolved_merge(repo):
    """work edits core/x.py, target edits it differently; merge and resolve by hand, so the
    merge commit's own diff lists core/x.py (as the pull's merge listed a script a unit
    also edited). Returns (the work commit, the merge commit)."""
    w1 = commit_file(repo, "core/x.py", "work\n", "work edit")
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/x.py", "target\n", "target edit")
    git(repo, "checkout", "-q", "work")
    p = subprocess.run(["git", "-C", str(repo), "merge", "target"], capture_output=True,
                       text=True, env=_ENV)
    assert p.returncode != 0, "the fixture needs a conflicting merge"
    (Path(repo) / "core/x.py").write_text("both\n", encoding="utf-8")
    git(repo, "add", "core/x.py")
    git(repo, "commit", "-q", "--no-edit")
    merge = git(repo, "rev-parse", "HEAD")
    assert len(git(repo, "rev-list", "--parents", "-n", "1", merge).split()) == 3
    return w1, merge


def _detached_worktree(repo, tmp_path, ref):
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "--detach", str(wt), ref)
    return wt


def test_merge_commit_is_never_selected(repo):
    w1, merge = _hand_resolved_merge(repo)
    ledger = [("core/x.py", _WHEN)]
    shas, why = gate._select_unit_commits(str(repo), "target", "g-222-22", ledger, None)
    assert merge not in shas, why
    assert shas == [w1], why


def test_commit_naming_another_goal_is_not_attributed_by_ledger_overlap(repo):
    commit_file(repo, "core/a.py", "a\n", "feat(g-111-11): another goal's work")
    own = commit_file(repo, "core/b.py", "b\n", "fix(g-222-22): this goal's work")
    bare = commit_file(repo, "core/c.py", "c\n", "chore: no goal id")
    ledger = [(f, _WHEN) for f in ("core/a.py", "core/b.py", "core/c.py")]
    shas, why = gate._select_unit_commits(str(repo), "target", "g-222-22", ledger, None)
    assert shas == [own, bare], why


def test_goal_record_uses_the_query_flags_the_script_accepts(tmp_path, monkeypatch):
    stub = tmp_path / "core" / "scripts" / "aspirations-query.sh"
    stub.parent.mkdir(parents=True)
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "--goal-field" ] && [ "$2" = "id" ] && [ "$4" = "--full" ]; then\n'
        "  cat <<'JSON'\n"
        '[{"id": "g-222-22", "source": "agent", "claimed_at": "2026-12-14T01:00:00"},\n'
        ' {"id": "g-222-22", "source": "world", "claimed_at": "2026-12-14T03:19:18"}]\n'
        "JSON\n"
        "  exit 0\n"
        "fi\n"
        'echo "unknown option $1 - refusing" >&2\n'
        "exit 2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    rec = gate._goal_record("g-222-22", "world")
    assert rec is not None, "the store query refused the gate's flags"
    assert rec["claimed_at"] == "2026-12-14T03:19:18"


def test_commit_the_target_already_carries_is_skipped_not_a_conflict(repo, tmp_path):
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/z.py", "z\n", "landed copy")
    git(repo, "checkout", "-q", "work")
    local = commit_file(repo, "core/z.py", "z\n", "local original")  # same patch, other SHA
    wt = _detached_worktree(repo, tmp_path, "target")
    verdict, detail, tip = gate._land_commits(str(repo), str(wt), "target", [local])
    assert verdict == gate.NOOP, detail
    assert tip is None
    assert git(wt, "rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD", check=False) == ""


def test_a_new_commit_still_lands_beside_one_the_target_already_carries(repo, tmp_path):
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/z.py", "z\n", "landed copy")
    git(repo, "checkout", "-q", "work")
    old = commit_file(repo, "core/z.py", "z\n", "local original")
    new = commit_file(repo, "core/n.py", "n\n", "fresh work")
    wt = _detached_worktree(repo, tmp_path, "target")
    verdict, detail, tip = gate._land_commits(str(repo), str(wt), "target", [old, new])
    assert verdict == gate.LANDED, detail
    assert git(wt, "show", "HEAD:core/n.py") == "n"
    assert old[:10] in detail


def test_a_real_conflict_is_still_a_conflict(repo, tmp_path):
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/x.py", "target\n", "target edit")
    git(repo, "checkout", "-q", "work")
    local = commit_file(repo, "core/x.py", "work\n", "work edit")
    wt = _detached_worktree(repo, tmp_path, "target")
    verdict, detail, tip = gate._land_commits(str(repo), str(wt), "target", [local])
    assert verdict == gate.CONFLICT, detail
    assert git(wt, "rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD", check=False) == ""


def test_dry_run_selects_only_the_units_own_commit(repo, tmp_path):
    _hand_resolved_merge(repo)
    commit_file(repo, "core/a.py", "a\n", "feat(g-111-11): another goal's work")
    own = commit_file(repo, "core/b.py", "b\n", "fix(g-222-22): this goal's work")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("".join(json.dumps({"file": f, "edit_ts": "2026-12-14T03:20:00"}) + "\n"
                              for f in ("core/x.py", "core/a.py", "core/b.py")), encoding="utf-8")
    p = subprocess.run(
        [sys.executable, str(GATE_PATH), "--goal", "g-222-22", "--source", "world",
         "--repo", str(repo), "--target-ref", "target", "--ledger", str(ledger),
         "--no-fetch", "--dry-run", "--json"],
        capture_output=True, text=True, cwd=str(tmp_path),
        env=dict(_ENV, PYTHONPATH=str(SCRIPTS)))
    assert p.returncode == 0, p.stderr or p.stdout
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["verdict"] == "NOOP" and out["dry_run"] is True
    assert out["commits"][-1] == own
    assert len(out["commits"]) == 2, out["reason"]  # the work commit that edits core/x.py, and own
