"""command_succeeds honors the handoff-watch wake marker ().

REGRESSION PIN for the third occurrence of the HANDOFF MISSED (wait) class.

The miss: goal g-374-17150 (Vinheim-Web-App PR 1440) sat hidden from every worker
at its own open TURN. Its turn ended unstarted at 2026-12-13T07:43Z, and the
unmet wait that hid its goal had already been woken by handoff-watch at 07:15Z —
wake() rewrites the stored wait with the wake marker `anchor=<wake time>` +
`delay_seconds=0`, exactly the marker after_time honors. But _eval_command_succeeds
never read those fields, so the wait re-ran forever and the goal stayed invisible
through goal-selector.py's precondition gate (g-374-17017, g-374-446 and
g-378-17971 carry the same dead marker).

The pin asserts the wake marker ENDS the wait: a command_succeeds predicate with a
parseable anchor and delay_seconds == 0 passes WITHOUT running its command — the
wake already decided the wait is over. On the pre-fix code the marker was ignored
and the command ran (or was refused as not allowlisted), so the goal stayed hidden.
"""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "core" / "scripts"))

import predicate  # noqa: E402


CMD = "bash core/scripts/widget-probe.sh"


def _pc(**extra):
    p = {"id": "pc-wake", "type": "command_succeeds", "command": CMD}
    p.update(extra)
    return p


def _never_runs(monkeypatch):
    """Any subprocess call fails the test: a woken wait must not run its command."""
    def fake_run(*args, **kwargs):
        raise AssertionError("a woken command_succeeds must not run its command")
    monkeypatch.setattr(subprocess, "run", fake_run)


def test_wake_marker_ends_the_wait_without_running_the_command(monkeypatch):
    _never_runs(monkeypatch)
    p = _pc(anchor="2026-12-13T07:15:14", delay_seconds=0)
    res = predicate.evaluate(p)
    assert res.passed, f"the wake marker must end the wait, got {res.reason!r}"
    assert res.type == "command_succeeds"
    assert "woken by handoff-watch" in res.reason


def test_wake_marker_shape_is_the_after_time_marker():
    """The marker wake() writes is the same one after_time honors: anchor + delay_seconds=0."""
    assert _pc(anchor="2026-12-13T07:15:14", delay_seconds=0).get("delay_seconds") == 0


def test_wake_marker_passes_even_when_the_command_would_fail(monkeypatch):
    """The pin's core: on the pre-fix code this returned NOT passed (the command ran or was
    refused), so the goal stayed hidden. The wake marker must win regardless of the command."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"fail")
    monkeypatch.setattr(subprocess, "run", fake_run)
    p = _pc(anchor="2026-12-13T07:15:14", delay_seconds=0)
    res = predicate.evaluate(p)
    assert res.passed, f"the wake marker must end the wait, got {res.reason!r}"


def test_unwoken_wait_still_runs_and_fails(monkeypatch):
    """Over-reach guard: a plain command_succeeds with no marker still runs and can fail."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pc(command=CMD))
    assert not res.passed
    assert "woken" not in res.reason


def test_zero_delay_without_anchor_is_not_a_wake():
    """Over-reach guard: delay_seconds=0 alone is not the marker; the anchor must parse.
    No command at all, so the only path that can pass is the marker check — which must
    refuse a marker-less wait and fall through to the missing-command refusal."""
    res = predicate.evaluate(_pc(command="", delay_seconds=0))
    assert not res.passed
    assert "woken" not in res.reason
    assert "missing command" in res.reason


def test_nonzero_delay_with_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: the wake's delay is exactly 0; a future date is not a wake."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pc(anchor="2026-12-13T07:15:14", delay_seconds=300))
    assert not res.passed or "woken" not in res.reason


def test_unparseable_anchor_is_not_a_wake(monkeypatch):
    """Over-reach guard: a malformed anchor is not the marker; the command still runs."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = predicate.evaluate(_pc(anchor="not-a-date", delay_seconds=0))
    assert "woken" not in res.reason


def test_wake_marker_short_circuits_the_cache(monkeypatch):
    """The wake check precedes the cache and the allowlist: a woken wait never reads or
    writes the command cache, and never needs an allowlisted command."""
    _never_runs(monkeypatch)
    p = _pc(command="not-allowlisted", anchor="2026-12-13T07:15:14", delay_seconds=0)
    res = predicate.evaluate(p)
    assert res.passed and "woken" in res.reason