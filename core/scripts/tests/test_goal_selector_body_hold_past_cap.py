"""test_goal_selector_body_hold_past_cap.py -- , the SELECTOR consumer.

`gates/body_hold.evaluate` is shared by two consumers: the claim endpoint
(test_claim_cross_box_body_holder.py) and this selector's `_sibling_body_holds`. The
claim endpoint refuses a take-over of a goal a live Body still holds; the selector must
agree and stop OFFERING it, or every pick wastes a claim attempt on a goal the endpoint
will refuse. Until g-115-12671 both released a live holder at MAX_BODY_HOLD_HOURS
(`within_hold_cap`), so a Body that worked one goal past the cap lost it to whichever
sibling's selector offered it next (g-369-369, 2026-10-16: the holder completed the goal
44 minutes after the take-over, and the taker worked the finished goal for another 4 h).

The cap is now an alert threshold: a Body whose carrier is live keeps its goal however
long it has held it. Each case drives the real `collect_candidates` with the two inputs
`_sibling_body_holds` reads (the SID-keyed `in_flight_bodies` row, the holder's carrier)
replaced at their import seams, so the production call path is the one under test.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; capture-restore so collection-time env
# pollution cannot leak to other tests (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

from gates.body_hold import CARRIER_FRESH_MINUTES, MAX_BODY_HOLD_HOURS  # noqa: E402

GOAL_ID = "g-777-01"
SIBLING_SID = "7659f585-0000-4000-8000-00000000aaaa"  # the Body holding the goal
MY_SID = "6b2e26fe-0000-4000-8000-00000000bbbb"       # the Body whose selector runs
PAST_CAP_HOURS = MAX_BODY_HOLD_HOURS + 10


def _ts(**ago) -> str:
    return (datetime.now() - timedelta(**ago)).strftime("%Y-%m-%dT%H:%M:%S")


class _Backend:
    """Stands in for the store backend: `read_authoritative_bytes` serves the carrier."""

    def __init__(self, carrier):
        self._carrier = carrier

    def read_authoritative_bytes(self, path):
        if self._carrier is None:
            raise FileNotFoundError(path)
        return json.dumps(self._carrier).encode("utf-8")


def _offered(claimed_hours: float, *, row_goal: str = GOAL_ID,
             carrier_minutes: float | None = 5, carrier_sid: str = SIBLING_SID,
             body_state: str = "active") -> set:
    """Goal ids the selector offers when a sibling Body claimed GOAL_ID `claimed_hours`
    ago. `carrier_minutes=None` means the holder wrote no carrier at all."""
    assert gs.AGENT_NAME, "the selector needs a resolvable agent for the sibling-Body branch"
    goal = {
        "id": GOAL_ID, "title": "A goal one Body has been working for a long time",
        "status": "pending", "priority": "MEDIUM", "category": "framework-architecture",
        "participants": ["agent"], "recurring": False,
        "claimed_by": gs.AGENT_NAME, "claimed_by_sid": SIBLING_SID,
        "claimed_at": _ts(hours=claimed_hours),
    }
    aspirations = [{"id": "asp-777", "status": "active", "priority": "MEDIUM",
                    "goals": [goal]}]
    row = {"goal_id": row_goal, "claimed_at": _ts(hours=claimed_hours), "phase": "4"}
    carrier = None if carrier_minutes is None else {
        "sid": carrier_sid, "agent": gs.AGENT_NAME, "host": "test-box",
        "ts": _ts(minutes=carrier_minutes), "body_state": body_state,
    }
    shard = {"in_flight_bodies": {SIBLING_SID: row}}
    with mock.patch.object(gs, "BODY_SID", MY_SID), \
            mock.patch("_team_state.read_shard_authoritative", return_value=shard), \
            mock.patch("storage_backend.get_backend", return_value=_Backend(carrier)):
        candidates = gs.collect_candidates(aspirations, source="world",
                                           claim_timeout_hours=4.0)
    return {c["goal"]["id"] for c in candidates}


def test_a_goal_held_past_the_cap_by_a_live_sibling_is_not_offered():
    """The fix: fails on the pre-fix predicate, which released the live holder at the cap
    and so offered the goal to every other Body."""
    assert GOAL_ID not in _offered(PAST_CAP_HOURS), (
        f"a goal a live sibling has held {PAST_CAP_HOURS} h (cap {MAX_BODY_HOLD_HOURS} h) "
        "must stay unoffered while its carrier is live (g-115-12671)")


def test_a_goal_held_within_the_cap_by_a_live_sibling_is_not_offered():
    # Control: unchanged behaviour inside the cap (). Holds before and after.
    assert GOAL_ID not in _offered(6)


def test_a_dead_or_foreign_holder_past_the_cap_is_offered_for_the_carrier_alone():
    # The cap is no reason to keep a hold; the carrier is the only evidence of life.
    cases = {
        "stale carrier": dict(carrier_minutes=CARRIER_FRESH_MINUTES + 1),
        "no carrier": dict(carrier_minutes=None),
        "another Body's carrier": dict(carrier_sid="99999999-aaaa-bbbb-cccc-999999999999"),
        "closed Body": dict(body_state="closed-graceful"),
        "row names another goal": dict(row_goal="g-999-99"),
    }
    for name, kwargs in cases.items():
        assert GOAL_ID in _offered(PAST_CAP_HOURS, **kwargs), name


TESTS = [
    test_a_goal_held_past_the_cap_by_a_live_sibling_is_not_offered,
    test_a_goal_held_within_the_cap_by_a_live_sibling_is_not_offered,
    test_a_dead_or_foreign_holder_past_the_cap_is_offered_for_the_carrier_alone,
]


def main() -> int:
    passed = 0
    for t in TESTS:
        try:
            t()
        except AssertionError as e:
            print(f"FAIL {t.__name__}: {e}")
            continue
        passed += 1
    print(f"{passed}/{len(TESTS)} passed")
    return 0 if passed == len(TESTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
