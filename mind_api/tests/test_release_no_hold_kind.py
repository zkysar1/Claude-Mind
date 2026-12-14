""": a not-due release of a goal with NO hold is recorded as kind other.

A not-due release hides the goal from every box for 12 h, but when the goal carries no
stored wait, blocked_by, defer, deferred_until or fire_when, nothing says when it is due:
the next Body finds it again and releases it again (one goal was put back 5 times in 8 days
by 5 Bodies). The helper retypes it to other (the releasing box skips it for 1 h) and the
caller sees a warning naming what to store first. A goal with any hold keeps not-due.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402

BUDGET = ("Released unstarted by choice, not incapacity: zone tight, 30,000 tokens to "
          "compaction, so a Body with a fresh window takes it.")
REAL_GATE = "Not due: the deploy this goal reads has not landed yet; gated to 23:00Z."
WORKER_SID = "77777777-aaaa-bbbb-cccc-777777777777"
OLD_SET_AT = "2026-11-20T10:00:00"


REAL_GATE = "Not due: the deploy this goal reads has not landed yet; gated to 23:00Z."
WORKER_SID = "77777777-aaaa-bbbb-cccc-777777777777"


# --- the helper --------------------------------------------------------------------

def test_a_not_due_release_of_a_bare_goal_becomes_other_with_a_note():
    kind, note = aw._no_hold_release_kind("not-due", {"id": "g-1", "status": "in-progress"})
    assert kind == "other"
    assert "recorded as other" in note and "goal-precondition-set.sh" in note


def test_each_kind_of_hold_keeps_not_due():
    holds = [{"recurring": True}, {"blocked_by": ["g-2"]}, {"defer_reason": "precondition_unmet: x"},
             {"deferred_until": "2026-12-20T00:00:00"}, {"fire_when": {"x": 1}},
             {"verification": {"preconditions": [{"id": "pc-1"}]}}]
    for h in holds:
        assert aw._no_hold_release_kind("not-due", dict(h)) == ("not-due", None), h


def test_empty_holds_are_no_hold():
    g = {"blocked_by": [], "defer_reason": None, "verification": {"preconditions": []}}
    assert aw._no_hold_release_kind("not-due", g)[0] == "other"


def test_every_other_kind_is_left_alone():
    for k in ("locus", "role", "progress", "other", None):
        assert aw._no_hold_release_kind(k, {}) == (k, None)


def test_an_unreadable_goal_keeps_the_kind():
    assert aw._no_hold_release_kind("not-due", None) == ("not-due", None)


# --- the live endpoint ---------------------------------------------------------------

def _post(port, query):
    qs = urllib.parse.urlencode(query)
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/aspirations/release?{qs}",
                                 data=None, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Body-Role", "worker")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _seed(world: Path, **extra):
    goal = {"id": "g-001-01", "title": "Claimed", "status": "in-progress",
            "recurring": False, "claimed_by": "alpha",
            "claimed_at": "2026-11-24T20:00:00", "claimed_by_sid": WORKER_SID}
    goal.update(extra)
    asp = {"id": "asp-001", "title": "Test release", "status": "active", "priority": "LOW",
           "archived": False, "goals": [goal],
           "progress": {"completed_goals": 0, "total_goals": 1, "recurring_goals": 0}}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")


def _goal(world: Path) -> dict:
    line = (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return json.loads(line)["goals"][0]


def _release(port, reason, kind="not-due"):
    code, body = _post(port, {"id": "g-001-01", "sid": WORKER_SID, "source": "world",
                              "reason": reason, "reason_kind": kind})
    assert code == 200, body
    return json.loads(body)


def test_the_endpoint_stores_a_bare_not_due_release_as_other(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    resp = _release(port, REAL_GATE)
    entry = _goal(world)["release_negatives"][-1]
    assert entry["kind"] == "other" and entry["kind_requested"] == "not-due"
    assert any("carries no hold" in w for w in resp["warnings"]), resp["warnings"]
    assert "claimed_by" not in _goal(world), "the release itself still lands"


def test_the_endpoint_keeps_not_due_when_the_goal_has_a_hold(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, blocked_by=["g-009-01"])
    resp = _release(port, REAL_GATE)
    entry = _goal(world)["release_negatives"][-1]
    assert entry["kind"] == "not-due" and "kind_requested" not in entry
    assert not resp.get("warnings")
