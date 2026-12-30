"""A box without gh: a defer that waits for a pull request ends as "not read" for that one goal ().

The sweep asks gh about "A-B PR 5". Where gh is not installed, subprocess.run raises FileNotFoundError, and before the
repair that ended the whole sweep, so no other goal was looked at while the text stood.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_defer_recheck_missing_program.py -q
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_defer_recheck_archive_dependency import M, OLD, _detail, _goal, run_main  # noqa: E402  (the harness is shared)

WAITS_FOR_PR = _goal("g-1-1", defer_reason="waits for A-B PR 5 to merge", defer_reason_set_at=OLD)
WAITS_FOR_GOAL = _goal("g-1-2", defer_reason="blocked on g-9-1", defer_reason_set_at=OLD)
DONE = _goal("g-9-1", status="completed", completed_at=OLD)


@pytest.fixture(params=["", "acme"], ids=["owner-asked", "owner-given"])
def no_programs(request, monkeypatch, tmp_path):
    """No program is on the PATH. Both calls of gh are covered: the one for the owner and the one for the pull request."""
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("DEFER_RECHECK_PR_OWNER", request.param)
    monkeypatch.setattr(M, "_PR_OWNER_CACHE", {})


def _sweep(*goals):
    res, _ = run_main(live={"world": [{"id": "asp-1", "status": "active", "goals": list(goals)}], "agent": []},
                      archive={"world": [], "agent": []})
    return res


def test_the_other_goals_are_read_as_without_that_goal(no_programs):
    res = _sweep(WAITS_FOR_PR, WAITS_FOR_GOAL, DONE)
    alone = _sweep(WAITS_FOR_GOAL, DONE)
    assert res["would_clear"] == alone["would_clear"] == ["g-1-2"], res
    assert _detail(res, "g-1-2") == _detail(alone, "g-1-2")


def test_the_goal_itself_stays_and_nothing_is_claimed_about_the_pull_request(no_programs):
    res = _sweep(WAITS_FOR_PR)
    assert _detail(res, "g-1-1")["action"] == "skipped"
    assert res["would_clear"] == [] and res["landed_claim_mismatches"] == []


def test_a_program_that_is_there_still_answers():
    rc, out, _err = M._run([sys.executable, "-c", "print('here')"])
    assert (rc, out.strip()) == (0, "here")
