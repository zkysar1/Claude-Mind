"""A `human_blocked:` or `member_paused:` defer is never cleared by the dependency sweep.

gates/defer_classifier.py declares both prefixes never auto-clearing, and goal-selector.py exempts both from its
120 h fall-through. `defer-recheck.sh --apply` runs in every pre-check, and it cleared them all the same once each
goal the text names was completed: "the owner switches it on once g-9-1 lands" was over when g-9-1 landed. The goal
was then offered to agents that can't do it, and the digest that asks the person no longer found it by its prefix.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_defer_recheck_person_gated.py -q
"""
import importlib.util
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

from test_defer_recheck_archive_dependency import M, OLD, _detail, _goal, run_main  # noqa: E402  (the harness is shared)

DONE = _goal("g-9-1", status="completed", completed_at=OLD)
TEXTS = [
    "human_blocked: the owner switches it on in the console once g-9-1 lands",
    "human_blocked: legal sign-off [owner-decided: rec-7]; gated on g-9-1 results",
    "Human_Blocked: approval pending, blocked on g-9-1",
    "member_paused: not before we have talked, until g-9-1 is done",
    "human_blocked: approval; precondition_unmet: 24h_elapsed_since_g-9-1_deploy",
]


def _sweep(text):
    goal = _goal("g-1-1", defer_reason=text, defer_reason_set_at=OLD)
    res, _ = run_main(live={"world": [{"id": "asp-1", "status": "active", "goals": [goal, DONE]}], "agent": []},
                      archive={"world": [], "agent": []})
    return res


@pytest.mark.parametrize("text", TEXTS)
def test_a_defer_a_person_lifts_stays_when_the_goal_it_names_is_done(text):
    res = _sweep(text)
    detail = _detail(res, "g-1-1")
    assert res["would_clear"] == [] and res["eligible"] == 1, res
    assert (detail["action"], detail["pattern"]) == ("skipped", "person_gated"), detail


@pytest.mark.parametrize("text", TEXTS)
def test_the_same_text_without_the_prefix_still_clears(text):
    """The control: each text above does name a completed goal in a form that the sweep reads."""
    assert _sweep(text.split(":", 1)[1].strip())["would_clear"] == ["g-1-1"]


def test_the_prefixes_are_the_ones_the_selector_never_expires():
    spec = importlib.util.spec_from_file_location("goal_selector_prefixes", TESTS.parent / "goal-selector.py")
    selector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selector)
    assert set(M.PERSON_GATED_PREFIXES) == set(selector._NEVER_EXPIRING_DEFER_PREFIXES)
