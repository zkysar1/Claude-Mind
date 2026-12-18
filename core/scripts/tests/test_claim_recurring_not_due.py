"""A claim on a recurring goal whose interval has not elapsed is refused ().

Closing a recurring goal resets it to pending, so claim()'s goal_terminal refusal
cannot see a close that landed seconds earlier, and the same unit ran twice. The
due rule is _recurring_due.not_due_yet, shared with goal-selector.

Run: py -3 -m pytest core/scripts/tests/test_claim_recurring_not_due.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

from _daemon_fixture import DaemonFixture  # noqa: E402
from _recurring_due import get_interval_hours, not_due_yet  # noqa: E402

SID = "44444444-aaaa-bbbb-cccc-444444444444"
GOAL_ID = "g-301-01"


def _ts(hours_ago: float) -> str:
    return (datetime.now() - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _recurring(**extra) -> dict:
    goal = {"recurring": True, "interval_hours": 4, "lastAchievedAt": _ts(0.01)}
    goal.update(extra)
    return goal


def test_rule_refuses_only_an_early_clock_gated_run():
    assert not_due_yet(_recurring()) is not None
    # A close stamped a little ahead by another box is still a close that just happened.
    assert not_due_yet(_recurring(lastAchievedAt=_ts(-0.5))) is not None
    assert not_due_yet(_recurring(interval_hours=None, remind_days=1,
                                  lastAchievedAt=_ts(23))) is not None
    # Everything below must let the claim through.
    assert not_due_yet(_recurring(lastAchievedAt=_ts(4.1))) is None
    assert not_due_yet(_recurring(lastAchievedAt=None)) is None
    assert not_due_yet(_recurring(lastAchievedAt="not a time")) is None
    assert not_due_yet(_recurring(lastAchievedAt=_ts(-5))) is None
    assert not_due_yet(_recurring(recurring=False)) is None
    assert not_due_yet(_recurring(cadence_signal="some-signal")) is None
    pulled = _recurring(pull_signal={"set_at": _ts(0.1)})
    assert not_due_yet(pulled) is None
    assert not_due_yet(pulled, pull_enabled=False) is not None
    assert not_due_yet(_recurring(pull_signal={"set_at": _ts(30)})) is not None
    assert get_interval_hours({}) == 24


def _make_world(tmp: Path, **fields) -> Path:
    world = tmp / "world"
    world.mkdir()
    goal = {
        "id": GOAL_ID, "title": "recurring not-due claim goal",
        "description": "Exercises the recurring not-due claim refusal",
        "status": "pending", "priority": "MEDIUM", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
    }
    goal.update(fields)
    asp = {
        "id": "asp-301", "title": "recurring not-due claim regression",
        "motivation": "Test claim() refusal on a not-due recurring goal",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-08-01T00:00:00", "goals": [goal],
    }
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    agent_dir = tmp / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _claim(port: int, extra: str = "") -> tuple[int, str]:
    url = (f"http://127.0.0.1:{port}/v1/aspirations/claim"
           f"?id={GOAL_ID}&agent=alpha&sid={SID}{extra}")
    req = urllib.request.Request(url, data=b"", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _goal(world: Path) -> dict:
    line = (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return json.loads(line)["goals"][0]


def test_not_due_claim_is_refused_and_writes_nothing():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **_recurring())
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port, "&start=true")
            assert code == 409 and "recurring_not_due" in body, f"{code}: {body}"
            goal = _goal(world)
            assert goal.get("claimed_by") is None, goal
            assert goal.get("claimed_by_sid") is None, goal
            assert goal["status"] == "pending", goal


def test_allow_early_claims_and_the_holder_may_reclaim():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **_recurring())
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port, "&allow_early=owner%20asked")
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by_sid") == SID
            # The session that holds it is not claiming it again.
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"


def test_due_recurring_goal_claims():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **_recurring(lastAchievedAt=_ts(5)))
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by") == "alpha"


def test_a_due_check_that_raises_lets_the_claim_through(monkeypatch, capsys):
    """A broken due check fails open: the claim goes through and a warning is printed.

    claim() once imported `sys` locally further down, which made `sys` local to the
    whole function, so this warning's `file=sys.stderr` raised UnboundLocalError and
    the claim returned 500 instead of failing open. The goal here is NOT due, so a
    200 proves the check was skipped rather than passed.
    """
    import importlib
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **_recurring())
        with DaemonFixture(world, agent="alpha") as df:
            aw = importlib.import_module("mind_api.src.endpoints.aspirations_write")

            def _broken_due_check(goal):
                raise RuntimeError("due check broke")

            monkeypatch.setattr(aw, "_recurring_not_due", _broken_due_check)
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by") == "alpha"
    assert "recurring due check failed open" in capsys.readouterr().err
