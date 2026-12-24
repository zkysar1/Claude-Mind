"""ONE hypothesis time gate (resolves_no_earlier_than), and the selector reads it from the shared module.

core/scripts/_hypothesis_gate.py holds the parse and the predicate. goal-selector.py
uses them as ``_parse_rne_dt`` and ``_hypothesis_gate_until``, so collect_candidates
and collect_blocked cannot disagree, and a reader outside the hyphenated selector
asks the same question. The selector's behavioural pins (both date shapes, both
sites) stay in test_goal_selector_rne_time_gate.py.

Three groups:

  1. The predicate's own semantics (moved verbatim from the selector).
  2. IDENTITY: the selector's names are the shared function objects. A selector that
     kept a private copy fails here, whatever the copy returns.
  3. STRUCTURE: the selector carries no inline parse or comparison again.

Run: STORAGE_BACKEND=local python3 -m pytest \
    core/scripts/tests/test_hypothesis_gate_predicate.py -v
"""
import importlib
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _hypothesis_gate as HG  # noqa: E402

# goal-selector.py needs MIND_AGENT to load (paths derive AGENT_DIR). Capture and
# restore around the module-level mutation so collection-time env pollution cannot
# leak to other tests (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
GS = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


def _iso(hours_from_now):
    return (datetime.now() + timedelta(hours=hours_from_now)).strftime("%Y-%m-%dT%H:%M:%S")


# --------------------------------------------------------------------------
# 1. The parse and the predicate
# --------------------------------------------------------------------------

def test_the_parse_reads_both_shapes_and_nothing_else():
    p = HG.parse_rne_dt
    assert p("2026-07-20T09:30:00") == datetime(2026, 7, 20, 9, 30)
    assert p("2026-07-20") == datetime(2026, 7, 20, 0, 0)
    for bad in (None, "", "not-a-date", "2026-13-01"):
        assert p(bad) is None


def test_only_a_future_value_gates_and_the_gate_returns_its_time():
    f = HG.hypothesis_gate_until
    assert f({}) is None
    assert f({"resolves_no_earlier_than": None}) is None
    assert f({"resolves_no_earlier_than": ""}) is None
    assert f({"resolves_no_earlier_than": "not-a-date"}) is None
    assert f({"resolves_no_earlier_than": _iso(-1)}) is None
    future = _iso(1)
    assert f({"resolves_no_earlier_than": future}) == datetime.fromisoformat(future)


def test_a_date_only_value_gates_until_its_midnight():
    f = HG.hypothesis_gate_until
    goal = {"resolves_no_earlier_than": "2030-01-01"}
    assert f(goal, now=datetime(2029, 12, 31, 23, 59, 59)) == datetime(2030, 1, 1)
    assert f(goal, now=datetime(2030, 1, 1, 0, 0)) is None


def test_now_is_injectable_and_the_boundary_is_not_gated():
    f = HG.hypothesis_gate_until
    goal = {"resolves_no_earlier_than": "2030-01-01T12:00:00"}
    assert f(goal, now=datetime(2030, 1, 1, 11, 59, 59)) == datetime(2030, 1, 1, 12)
    assert f(goal, now=datetime(2030, 1, 1, 12, 0, 0)) is None
    assert f(goal, now=datetime(2030, 1, 1, 12, 0, 1)) is None


@pytest.mark.parametrize("value", ["2030-01-01T12:00:00Z", "2030-01-01T12:00:00+00:00",
                                   "2030-01-01T07:00:00-05:00"])
def test_a_value_with_a_zone_is_read_on_the_naive_clock(value):
    """Live values are naive UTC, but no writer refuses a zone, and comparing one with the
    naive now raised TypeError, which ended the selection of every agent."""
    f = HG.hypothesis_gate_until
    goal = {"resolves_no_earlier_than": value}
    due = datetime(2030, 1, 1, 12, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    assert f(goal, now=due - timedelta(seconds=1)) == due
    assert f(goal, now=due) is None
    assert f({"resolves_no_earlier_than": "9999-12-31T23:59:59-14:00"}) is not None


def test_a_now_with_a_zone_still_raises():
    """The caller's clock is the naive one; a zone on it is a fault in the caller."""
    with pytest.raises(TypeError):
        HG.hypothesis_gate_until({"resolves_no_earlier_than": "2000-01-01T00:00:00"},
                                 now=datetime(2026, 1, 1, tzinfo=timezone.utc))


# --------------------------------------------------------------------------
# 2. Identity: the selector uses the shared functions, not copies of them
# --------------------------------------------------------------------------

def test_the_selector_uses_the_shared_parse():
    assert GS._parse_rne_dt is HG.parse_rne_dt


def test_the_selector_uses_the_shared_predicate():
    assert GS._hypothesis_gate_until is HG.hypothesis_gate_until


# --------------------------------------------------------------------------
# 3. Structure: no inline parse or comparison is back in the selector
# --------------------------------------------------------------------------

# Code lines only (guard-1099): a bare substring also matches a comment.
_LOCAL_DEF = re.compile(r"^\s*def\s+_parse_rne_dt\s*\(", re.M)
_INLINE_CMP = re.compile(r"^\s*if\s+rne_dt\s+is\s+not\s+None\s+and\s+datetime\.now\(\)\s*<\s*rne_dt", re.M)
_SHARED_GATE = re.compile(r"^\s*if\s+_hypothesis_gate_until\(goal\)\s+is\s+not\s+None\s*:", re.M)


def test_the_selector_carries_no_inline_copy():
    src = (SCRIPT_DIR / "goal-selector.py").read_text(encoding="utf-8")
    assert not _LOCAL_DEF.search(src), (
        "goal-selector.py defines _parse_rne_dt again; the parse lives in _hypothesis_gate.py")
    assert not _INLINE_CMP.search(src), (
        "goal-selector.py compares resolves_no_earlier_than inline again; use "
        "_hypothesis_gate_until(goal) so the two sites stay complements")
    assert len(_SHARED_GATE.findall(src)) == 2, (
        "collect_candidates and collect_blocked must both gate through _hypothesis_gate_until")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
