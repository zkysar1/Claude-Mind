"""test_release_renews_defer.py -- a not-due release renews a structured defer's clock ().

The defect. A goal deferred with a structured prefix (precondition_unmet: ...)
stays out of the selector for 120 h from defer_reason_set_at, then is offered
again so that somebody re-probes it (the fail-open). A worker Body that took it,
found the gate still closed and released it as not-due left defer_reason_set_at
where it was, so the goal was offered again at once and the next Body paid for
the same re-probe. Measured: g-335-1627 drew 7 not-due worker releases and an
8th claim in 13 h (2026-10-16/17); g-374-1215 drew 3 claims in under 90 min
(2026-11-19: zc-01 twice, then zc-02), each ending in the same verdict.

The fix: release() stamps defer_reason_set_at with the release time when the
release is typed not-due and the goal carries a structured defer (the predicate
the defer-write gates use, gates.defer_classifier.is_narrative_defer). Pinned:

  * the store write: set_at equals the new release row's `at`, the defer text is
    unchanged, and the claim is released as before;
  * the effect: the released goal is out of the selector's candidate pool, while
    the same record with the old clock is in it (the pre-fix behaviour, kept as
    the positive control);
  * what must not change: the other release kinds, a narrative defer, a goal
    with no defer, and a release that records no verdict (no --reason) leave the
    clock alone.

The endpoint tests run against a real in-process daemon over a tmp world
(DaemonFixture), the harness test_worker_release_keeps_claim.py uses, with the
release posted the way a worker Body's aspirations-release.sh posts it.

guard-1165: no module-level os.environ mutation is left behind (the selector
import's MIND_AGENT default is restored at once, as in
test_goal_selector_past_deferred_until.py).
Run: STORAGE_BACKEND=local python -m pytest \
     core/scripts/tests/test_release_renews_defer.py -q
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

from _daemon_fixture import DaemonFixture  # noqa: E402

# goal-selector.py needs MIND_AGENT to load; restore it right after (rb-1096).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

GOAL_ID = "g-300-01"
SID = "22222222-dddd-eeee-ffff-222222222222"
CLAIMED_AT = "2026-11-19T13:52:00"
TTL = 120.0  # defer_reason_timeout_hours, the live default
STRUCTURED = ("precondition_unmet: depends on: g-300-02 (still pending), "
              "then the owner's second word on the thread")
NARRATIVE = "waiting for the owner to answer on the thread"
GATE_HOLDS = "gate still holds: g-300-02 is pending and the owner has not answered"


def _hours_ago(h: float) -> str:
    return (datetime.now() - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S")


def _make_world(tmp: Path, *, defer_reason: str | None, set_at: str | None) -> Path:
    """One in-progress world goal held by a worker session, with the defer given."""
    world = tmp / "world"
    world.mkdir()
    goal = {
        "id": GOAL_ID, "title": "Deferred goal a worker re-probes",
        "description": "Exercises a not-due release of a deferred goal",
        "status": "in-progress", "priority": "MEDIUM", "blocked_by": [],
        "category": "framework-architecture", "recurring": False,
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
        "claimed_by": "alpha", "claimed_at": CLAIMED_AT, "claimed_by_sid": SID,
        "last_modified": CLAIMED_AT,
    }
    if defer_reason is not None:
        goal["defer_reason"] = defer_reason
    if set_at is not None:
        goal["defer_reason_set_at"] = set_at
    asp = {
        "id": "asp-300", "title": "defer renewal regression",
        "motivation": "Test release() renewing a structured defer",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-07-01T00:00:00", "goals": [goal],
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _goal(world: Path) -> dict:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == GOAL_ID:
                    return g
    raise AssertionError(f"{GOAL_ID} is missing from the store")


def _release(port: int, *, kind: str, reason: str | None = GATE_HOLDS) -> tuple[int, dict]:
    """POST a release the way a worker Body's aspirations-release.sh does."""
    params = {"id": GOAL_ID, "source": "world", "sid": SID, "reason_kind": kind}
    if kind == "role":
        params["role_act"] = "store-write"  # without an act it is kind other ()
    if reason is not None:
        params["reason"] = reason
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/release?{urllib.parse.urlencode(params)}",
        data=b"", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    req.add_header("X-Mind-Body-Role", "worker")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, {"http_error": e.read().decode("utf-8")}


def _released(defer_reason: str | None, set_at: str | None, kind: str,
              reason: str | None = GATE_HOLDS) -> dict:
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), defer_reason=defer_reason, set_at=set_at)
        with DaemonFixture(world, agent="alpha") as df:
            code, resp = _release(df.port, kind=kind, reason=reason)
        assert code == 200, resp
        assert "released" not in resp, resp  # the holder's own release ran
        return _goal(world)


def _is_candidate(goal: dict) -> bool:
    asps = [{"id": "asp-300", "status": "active", "priority": "MEDIUM", "goals": [goal]}]
    live = {goal["id"]} if goal.get("status") not in gs.TERMINAL_GOAL_STATUSES else set()
    return any(c["goal"]["id"] == goal["id"] for c in gs.collect_candidates(
        asps, source="world", global_done_ids=set(), global_live_ids=live,
        defer_reason_timeout_hours=TTL))


@pytest.mark.parametrize("defer", [
    STRUCTURED,
    "blocked_on_dependency g-300-02",
    "Precondition_Unmet: the same gate, written with capitals",
], ids=["precondition_unmet", "blocked_on_dependency", "mixed-case"])
def test_a_not_due_release_renews_a_structured_defer(defer):
    old = _hours_ago(150)
    g = _released(defer, old, "not-due")
    row = g["release_negatives"][-1]
    assert row["kind"] == "not-due", row
    assert g["defer_reason_set_at"] == row["at"], (
        "a not-due release must renew the defer's clock to the release time; "
        f"set_at {g.get('defer_reason_set_at')!r}, release at {row['at']!r}, was {old!r}")
    assert g["defer_reason"] == defer, "the defer text must not change"
    assert "claimed_by" not in g and "claimed_by_sid" not in g, g
    assert g["status"] == "pending"


def test_the_renewed_goal_leaves_the_candidate_pool():
    old = _hours_ago(150)
    g = _released(STRUCTURED, old, "not-due")
    assert not _is_candidate(g), (
        "after a not-due release the defer is fresh, so the selector must hold "
        "the goal out for another window instead of offering it at once")
    # Positive control: the same record with the old clock IS offered, which is
    # what every Body saw before the fix (and proves the pool is reachable here).
    stale = dict(g, defer_reason_set_at=old)
    assert _is_candidate(stale), "control: an expired defer must fail open into the pool"


@pytest.mark.parametrize("kind", ["progress", "role", "other", "locus", "capability"])
def test_other_release_kinds_leave_the_clock_alone(kind):
    old = _hours_ago(150)
    g = _released(STRUCTURED, old, kind)
    assert g["release_negatives"][-1]["kind"] == kind
    assert g["defer_reason_set_at"] == old, (
        f"a {kind} release says nothing about the defer's gate, so it must not "
        "renew the clock")


def test_a_not_due_release_leaves_a_narrative_defer_alone():
    old = _hours_ago(150)
    g = _released(NARRATIVE, old, "not-due")
    assert g["release_negatives"][-1]["kind"] == "not-due"
    assert g["defer_reason_set_at"] == old, (
        "a narrative defer is outside the structured gates, so a release must "
        "not extend it")


def test_a_not_due_release_of_a_goal_with_no_defer_writes_no_clock():
    g = _released(None, None, "not-due")
    # : a goal with no hold at all is recorded as other (nothing says when it is due)
    assert g["release_negatives"][-1]["kind"] == "other"
    assert not g.get("defer_reason_set_at"), g.get("defer_reason_set_at")


def test_a_release_with_no_reason_records_no_verdict_and_no_clock():
    old = _hours_ago(150)
    g = _released(STRUCTURED, old, "not-due", reason=None)
    assert not g.get("release_negatives"), "control: no --reason writes no release row"
    assert g["defer_reason_set_at"] == old, (
        "with no recorded verdict there is nothing to renew the clock on")
