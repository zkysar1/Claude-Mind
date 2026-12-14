""" — closing a blocker must ANNOUNCE each released dependent.

THE DEFECT. Both writers silently strip `blocked_by` references when a
blocker reaches a terminal status. The strip makes a dependent selectable
again, but nothing told the closer that a hold had lifted: a goal that stood
blocked for an approval could be unblocked by an unrelated goal's close with
zero signal. The fix prints one line per released dependent — id, status,
intended_agent, and whether any block edge remains — in BOTH writers.

WHY BOTH MIRRORS ARE PINNED IN ONE FILE (guard-547/guard-2323, same
rationale as test_clear_stale_blockers_status_restore.py). The daemon copy
(`mind_api/src/endpoints/aspirations_write.py::_clear_stale_blockers_inline`)
is the live path; the CLI copy
(`core/scripts/aspirations.py::_clear_stale_blockers`) is its documented
twin. A test that pins only one cannot tell you the pair diverged — the
failure mode these guards exist for.

OUTCOME 2 (silence where silence belongs): a close with no dependents prints
no release line, and a reference HELD by the delivery gate is not announced
as a release — the hold line already named it.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load(path: pathlib.Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _daemon_clear():
    # Package import, NOT a file-path load: aspirations_write.py uses
    # relative imports (same constraint as the status-restore twin test).
    from mind_api.src.endpoints import aspirations_write as AW
    return AW._clear_stale_blockers_inline


def _cli_clear():
    if str(ROOT / "core/scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "core/scripts"))
    mod = _load(ROOT / "core/scripts/aspirations.py", "_g18483_cli")
    fn = mod._clear_stale_blockers
    # delivery_gate=False keeps the pure-notice tests free of the gate;
    # the hold test below flips it on with a fake module.
    return lambda items, resolved: fn(items, resolved, delivery_gate=False)


BOTH = pytest.mark.parametrize(
    "clear,prefix",
    [pytest.param(_daemon_clear, "[daemon]", id="daemon"),
     pytest.param(_cli_clear, "[aspirations]", id="cli")],
)


def _items(goal: dict):
    return [{"id": "asp-1", "goals": [goal]}]


def _goal(**over):
    g = {"id": "g-1-1", "status": "blocked", "blocked_by": ["g-1-0"],
         "blocked_since": "2026-08-30T00:00:00", "intended_agent": "worker-7"}
    g.update(over)
    return g


def _run(clear, items, resolved):
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        clear()(items, resolved)
    return buf.getvalue()


@BOTH
def test_release_notice_names_the_released_dependent(clear, prefix):
    """The  core: sole blocker resolves, the dependent's line
    carries its id, post-release status, intended agent, and edge state."""
    items = _items(_goal())
    err = _run(clear, items, {"g-1-0"})
    assert (f"{prefix} released: g-1-1 "
            f"(status pending, intended_agent worker-7) "
            f"was blocked by g-1-0 — no edges remain") in err


@BOTH
def test_remaining_edges_are_named(clear, prefix):
    """Partial release: one of two predecessors drops; the line must say
    which edge still holds the goal."""
    items = _items(_goal(blocked_by=["g-1-0", "g-1-2"],
                         intended_agent=None))
    err = _run(clear, items, {"g-1-0"})
    assert (f"{prefix} released: g-1-1 "
            f"(status blocked, intended_agent unspecified) "
            f"was blocked by g-1-0 — blocked_by remaining: g-1-2") in err


@BOTH
def test_missing_intended_agent_reads_unspecified(clear, prefix):
    """The notice must never print None for an agent — the field is optional
    on older records and 'unspecified' is the documented fallback."""
    items = _items(_goal(intended_agent=None))
    err = _run(clear, items, {"g-1-0"})
    assert "intended_agent unspecified" in err


@BOTH
def test_close_with_no_dependents_prints_nothing(clear, prefix):
    """Outcome 2: a close whose resolved id matches no blocked_by must not
    emit a release line (and must not crash on an empty cascade)."""
    items = _items(_goal(blocked_by=[]))
    err = _run(clear, items, {"g-9-9"})
    assert "released:" not in err
    items2 = _items(_goal())
    err2 = _run(clear, items2, {"g-9-9"})
    assert "released:" not in err2


@BOTH
def test_one_line_per_released_dependent(clear, prefix):
    """Two dependents blocked by the same resolving goal: both are announced,
    exactly one line each."""
    items = [{"id": "asp-1", "goals": [
        _goal(id="g-1-1"), _goal(id="g-1-2", intended_agent="worker-9")]}]
    err = _run(clear, items, {"g-1-0"})
    released = [ln for ln in err.splitlines() if "released:" in ln]
    assert len(released) == 2
    assert any("g-1-1" in ln for ln in released)
    assert any("g-1-2" in ln for ln in released)


@BOTH
def test_status_reflected_is_the_post_release_status(clear, prefix):
    """The line reports the status AFTER the strip, not the pre-release one:
    a fully-released blocked goal is announced as 'pending'."""
    items = _items(_goal(status="blocked"))
    err = _run(clear, items, {"g-1-0"})
    assert "(status pending," in err


def test_delivery_hold_is_not_announced_as_release(monkeypatch):
    """Outcome 2, hold side: when the delivery gate HOLDS the only resolved
    blocker, the hold line names it and NO release line is printed — a hold
    is not a release. CLI twin only; the daemon copy has no gate arm."""
    fake = types.ModuleType("_delivery_gate")
    fake.held_blocker_ids = lambda lookup, resolved: (
        {"g-1-0"}, {"g-1-0": "deliverable unreachable"})
    monkeypatch.setitem(sys.modules, "_delivery_gate", fake)
    if str(ROOT / "core/scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "core/scripts"))
    mod = _load(ROOT / "core/scripts/aspirations.py", "_g18483_hold_cli")
    items = _items(_goal())
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        mod._clear_stale_blockers(items, {"g-1-0"}, delivery_gate=True)
    err = buf.getvalue()
    assert "delivery-hold: g-1-1 keeps blocked_by g-1-0" in err
    assert "released:" not in err
    assert items[0]["goals"][0]["blocked_by"] == ["g-1-0"]