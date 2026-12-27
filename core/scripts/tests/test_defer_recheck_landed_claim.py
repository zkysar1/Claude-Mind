"""test_defer_recheck_landed_claim.py - .

A free-form defer that states a landing fact is printed (never cleared) when the cited commit or
pull request contradicts the text. Fixtures: the two measured shapes (a defer that says a commit
landed while it sits on no path to the target; a defer that waits for a pull request the host reads
merged) and a control of each whose cited fact is true.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _mod():
    spec = importlib.util.spec_from_file_location("defer_recheck_landed_mod", CORE_SCRIPTS / "defer-recheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a.txt").write_text("one\n")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-q", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "checkout", "-q", "-b", "side")
    (tmp_path / "b.txt").write_text("two\n")
    _git(tmp_path, "add", "b.txt")
    _git(tmp_path, "commit", "-q", "-m", "side only")
    side = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "checkout", "-q", "main")
    return base, side


def test_sha_landed_three_states(tmp_path, monkeypatch):
    m = _mod()
    base, side = _repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert m._sha_landed(base, "main") is True          # ancestor
    assert m._sha_landed(side, "main") is False         # on a side branch only
    assert m._sha_landed("deadbeefcafe", "main") is None  # control: unknown token says nothing


def test_sha_landed_squash_equivalent_counts_as_landed(tmp_path, monkeypatch):
    m = _mod()
    base, side = _repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "cherry-pick", side)  # same change, new sha, on main
    assert m._sha_landed(side, "main") is True


def test_landed_text_with_unlanded_sha_is_flagged(monkeypatch):
    m = _mod()
    monkeypatch.setattr(m, "_sha_landed", lambda sha, target=m.LANDED_TARGET_REF: False)
    out = m._landed_claim_mismatch("code is landed (commit abf8d99bf7), waiting on review")
    assert out == [{"kind": "sha_not_landed", "cited": "abf8d99bf7", "target": "origin/main"}]


def test_landed_text_with_landed_sha_is_not_flagged(monkeypatch):
    m = _mod()
    monkeypatch.setattr(m, "_sha_landed", lambda sha, target=m.LANDED_TARGET_REF: True)
    assert m._landed_claim_mismatch("code is landed (commit abf8d99bf7)") == []


def test_waiting_text_with_merged_pr_is_flagged(monkeypatch):
    m = _mod()
    monkeypatch.setattr(m, "_pr_owner", lambda: "acme")
    seen = []
    monkeypatch.setattr(m, "_pr_merged", lambda path, n: seen.append((path, n)) or True)
    out = m._landed_claim_mismatch("awaits a TURN for Widget-App PR 1438")
    assert out == [{"kind": "pr_already_merged", "cited": "Widget-App PR 1438"}]
    assert seen == [("acme/Widget-App", 1438)]


def test_waiting_text_with_open_or_unread_pr_is_not_flagged(monkeypatch):
    m = _mod()
    monkeypatch.setattr(m, "_pr_owner", lambda: "acme")
    for state in (False, None):
        monkeypatch.setattr(m, "_pr_merged", lambda path, n, s=state: s)
        assert m._landed_claim_mismatch("waits for Widget-App PR 1438 to merge") == []


def test_text_without_landing_or_waiting_words_is_not_probed(monkeypatch):
    m = _mod()
    monkeypatch.setattr(m, "_sha_landed", lambda *a, **k: (_ for _ in ()).throw(AssertionError("probed")))
    monkeypatch.setattr(m, "_pr_merged", lambda *a, **k: (_ for _ in ()).throw(AssertionError("probed")))
    assert m._landed_claim_mismatch("see abf8d99bf7 and Widget-App PR 1438 for context") == []
