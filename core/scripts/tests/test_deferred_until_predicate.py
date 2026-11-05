""": ONE "is deferred_until still in the future?" predicate, and its three readers import it.

core/scripts/_deferred_until.py holds the predicate. goal-selector.py (as
`_has_future_deferred_until`), precondition-defer-recheck.py and defer-recheck.py all
use it, so a goal's date cannot mean one thing to the selector and another to the
sweeps. That divergence is the defect: the sweeps skipped a goal whose date had
passed while the selector treated the same date as no gate at all.

Three groups:

  1. The predicate's own semantics (moved verbatim from the selector, where
     test_goal_selector_past_deferred_until.py keeps its behavioural pins).
  2. IDENTITY: each reader's name is the shared function object. A reader that kept
     a private copy fails here, whatever the copy returns.
  3. STRUCTURE: neither sweep carries the bare presence skip again.

The behavioural proof that each reader USES the predicate is the cross-suite
mutation run recorded with g-115-14202: break the predicate and the selector's, the
sweeps' and this file's tests all go red (rb-11025).

Run: STORAGE_BACKEND=local py -3 -m pytest \
    core/scripts/tests/test_deferred_until_predicate.py -v
"""
import datetime as dt
import importlib
import importlib.util
import os
import re
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _deferred_until as DU  # noqa: E402


def _load(filename, module_name):
    spec = importlib.util.spec_from_file_location(module_name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PRE = _load("precondition-defer-recheck.py", "deferred_until_predicate_precondition")
DEF = _load("defer-recheck.py", "deferred_until_predicate_defer")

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
    return (dt.datetime.now() + dt.timedelta(hours=hours_from_now)).strftime(
        "%Y-%m-%dT%H:%M:%S")


# --------------------------------------------------------------------------
# 1. The predicate
# --------------------------------------------------------------------------

def test_only_a_future_date_is_a_structural_gate():
    f = DU.has_future_deferred_until
    assert f({}) is False
    assert f({"deferred_until": None}) is False
    assert f({"deferred_until": ""}) is False
    assert f({"deferred_until": _iso(-1)}) is False
    assert f({"deferred_until": "not-a-date"}) is False
    assert f({"deferred_until": _iso(1)}) is True


def test_a_date_only_value_counts_from_midnight():
    f = DU.has_future_deferred_until
    assert f({"deferred_until": "2030-01-01"}, now=datetime(2029, 12, 31, 23, 0)) is True
    assert f({"deferred_until": "2030-01-01"}, now=datetime(2030, 1, 1, 0, 0)) is False


def test_now_is_injectable_and_the_boundary_is_not_future():
    f = DU.has_future_deferred_until
    goal = {"deferred_until": "2030-01-01T12:00:00"}
    assert f(goal, now=datetime(2030, 1, 1, 11, 59, 59)) is True
    assert f(goal, now=datetime(2030, 1, 1, 12, 0, 0)) is False
    assert f(goal, now=datetime(2030, 1, 1, 12, 0, 1)) is False


def test_a_tz_aware_value_is_not_a_gate_today():
    """Moved verbatim from the selector, where a tz-aware value raises TypeError
    against the naive now and so reads as no gate. Live values are naive UTC
    (g-115-2546). Pinned so that making the readers tz-tolerant is a deliberate edit
    of ONE function and this test, not an accident in one reader."""
    f = DU.has_future_deferred_until
    assert f({"deferred_until": "2999-01-01T00:00:00+00:00"}) is False
    assert f({"deferred_until": "2999-01-01T00:00:00Z"}) is False


# --------------------------------------------------------------------------
# 2. Identity: every reader uses the shared function, not a copy of it
# --------------------------------------------------------------------------

def test_the_selector_uses_the_shared_function():
    assert GS._has_future_deferred_until is DU.has_future_deferred_until


def test_precondition_defer_recheck_uses_the_shared_function():
    assert PRE.has_future_deferred_until is DU.has_future_deferred_until


def test_defer_recheck_uses_the_shared_function():
    assert DEF.has_future_deferred_until is DU.has_future_deferred_until


# --------------------------------------------------------------------------
# 3. Structure: the bare presence skip is not back in either sweep
# --------------------------------------------------------------------------

# Both patterns match a CODE line (guard-1099): a bare substring also matches the
# comment or docstring written above the guard, and a comment cannot skip anything.
_SKIP_VIA_SHARED = re.compile(r"^\s*if\s+has_future_deferred_until\(g\)\s*:", re.M)
_SKIP_BARE = re.compile(r"^\s*(?:el)?if\s+g\.get\(\s*[\"']deferred_until[\"']\s*\)\s*:", re.M)


def test_neither_sweep_reintroduces_the_bare_presence_skip():
    """`if g.get("deferred_until"): continue` treats a PAST date as a structural
    gate, which is the defect. The selector's twin pin lives in
    test_goal_selector_past_deferred_until.py."""
    for name in ("precondition-defer-recheck.py", "defer-recheck.py"):
        src = (SCRIPT_DIR / name).read_text(encoding="utf-8")
        assert not _SKIP_BARE.search(src), (
            f"REGRESSION in {name}: the bare presence skip is back. A goal whose "
            "deferred_until has PASSED is then held by its defer text until the "
            "120 h fail-open while the sweep that would clear it never looks "
            "(g-115-14202). Use has_future_deferred_until(g).")
        assert _SKIP_VIA_SHARED.search(src), (
            f"{name} must route its deferred_until skip through the shared predicate")


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
