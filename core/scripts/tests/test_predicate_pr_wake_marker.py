"""pr_merged and pr_ready honor the handoff-watch wake marker ().

REGRESSION PIN for the fourth occurrence of the HANDOFF MISSED (wait) class.

The miss: a goal hidden only by a pr_merged (or pr_ready) wait on its own open
TURN's PR stayed hidden AFTER the TURN's wake ended the wait. wake() rewrites
the stored wait with the wake marker `anchor=<wake time>` + `delay_seconds=0`,
the same marker command_succeeds honors since g-370-12308, but _eval_pr_merged
and _eval_pr_ready never read those fields — so the wait re-probed gh forever
and the goal stayed invisible through the selector's precondition gate.

The pin asserts the wake marker ENDS the wait: a pr_merged (or pr_ready)
predicate with a parseable anchor and delay_seconds == 0 passes WITHOUT
probing gh — the wake already decided the wait is over. On the pre-fix code
the marker was ignored and the PR was probed (or the probe failed), so the
goal stayed hidden.
"""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "core" / "scripts"))

import predicate  # noqa: E402


def _pr_merged(**extra):
    p = {"id": "pc-wake", "type": "pr_merged",
         "repo": "example-owner/example-repo", "pr": 1390}
    p.update(extra)
    return p


def _pr_ready(**extra):
    p = {"id": "pc-wake", "type": "pr_ready",
         "repo": "example-owner/example-repo", "pr": 1390}
    p.update(extra)
    return p


def _never_probes(monkeypatch):
    """Any subprocess call fails the test: a woken wait must not probe gh."""
    def fake_run(*args, **kwargs):
        raise AssertionError("a woken pr_merged/pr_ready must not probe gh")
    monkeypatch.setattr(subprocess, "run", fake_run)


# ── pr_merged tests ──────────────────────────────────────────────────────────

def test_pr_merged_wake_marker_ends_the_wait_without_probing(monkeypatch):
    _never_probes(monkeypatch)
    p = _pr_merged(anchor="2026-12-15T14:00:00", delay_seconds=0)
    res = predicate.evaluate(p)
    assert res.passed, f"the wake marker must end the wait, got {res.reason!r}"
    assert res.type == "pr_merged"
    assert "woken by handoff-watch" in res.reason


def test_pr_merged_unwoken_wait_still_probes_and_fails(monkeypatch):
    """Over-reach guard: a plain pr_merged with no marker still probes gh."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN"}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_merged())
    assert not res.passed
    assert "woken" not in res.reason
    assert "OPEN" in res.reason or "not merged" in res.reason


def test_pr_merged_merged_still_passes_without_marker(monkeypatch, tmp_path):
    """A genuinely merged PR passes even without a wake marker."""
    # Redirect the cache to a clean tmp file so stale entries from other tests
    # do not shadow the probe.
    cache_file = tmp_path / "pr_cache.json"
    monkeypatch.setattr(predicate, "_pr_cache_path", lambda: cache_file)
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"MERGED"}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_merged())
    assert res.passed
    assert "woken" not in res.reason


def test_pr_merged_zero_delay_without_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: delay_seconds=0 alone is not the marker."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN"}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_merged(delay_seconds=0))
    assert "woken" not in res.reason


def test_pr_merged_nonzero_delay_with_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: the wake's delay is exactly 0."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN"}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_merged(anchor="2026-12-15T14:00:00", delay_seconds=300))
    assert "woken" not in res.reason


def test_pr_merged_unparseable_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: a malformed anchor is not the marker."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN"}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_merged(anchor="not-a-date", delay_seconds=0))
    assert "woken" not in res.reason


# ── pr_ready tests ───────────────────────────────────────────────────────────

def test_pr_ready_wake_marker_ends_the_wait_without_probing(monkeypatch):
    _never_probes(monkeypatch)
    p = _pr_ready(anchor="2026-12-15T14:00:00", delay_seconds=0)
    res = predicate.evaluate(p)
    assert res.passed, f"the wake marker must end the wait, got {res.reason!r}"
    assert res.type == "pr_ready"
    assert "woken by handoff-watch" in res.reason


def test_pr_ready_unwoken_wait_still_probes_and_fails(monkeypatch):
    """Over-reach guard: a plain pr_ready with no marker still probes gh."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN","isDraft":true}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_ready())
    assert not res.passed
    assert "woken" not in res.reason


def test_pr_ready_ready_still_passes_without_marker(monkeypatch, tmp_path):
    """A ready (non-draft, open) PR passes even without a wake marker."""
    cache_file = tmp_path / "pr_cache.json"
    monkeypatch.setattr(predicate, "_pr_cache_path", lambda: cache_file)
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN","isDraft":false}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_ready())
    assert res.passed
    assert "woken" not in res.reason


def test_pr_ready_zero_delay_without_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: delay_seconds=0 alone is not the marker."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN","isDraft":true}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_ready(delay_seconds=0))
    assert "woken" not in res.reason


def test_pr_ready_nonzero_delay_with_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: the wake's delay is exactly 0."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN","isDraft":true}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_ready(anchor="2026-12-15T14:00:00", delay_seconds=300))
    assert "woken" not in res.reason


def test_pr_ready_unparseable_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: a malformed anchor is not the marker."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b'{"state":"OPEN","isDraft":true}', stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pr_ready(anchor="not-a-date", delay_seconds=0))
    assert "woken" not in res.reason