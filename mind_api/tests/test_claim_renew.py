"""POST /v1/aspirations/claim?renew=1 -- the holder moves its own claim forward, nobody else.

seat-claim-renew.py sends it for an assistant session at work, whose claims no carrier keeps.
Assertions read the PERSISTED store, not the response body.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from .test_claim_stamps_last_modified import CLAIMER_SID, SEEDED_LAST_MODIFIED, _post, _read_goal, _seed

OTHER_SID = "88888888-bbbb-cccc-dddd-888888888888"
OLD_CLAIM = "2026-09-01T12:00:00"


def _renew(port, sid, **extra):
    return _post(port, "/v1/aspirations/claim",
                 {"id": "g-001-01", "agent": "alpha", "sid": sid, "renew": "1", **extra})


def _patch_goal(world: Path, **fields):
    path = world / "aspirations.jsonl"
    asp = json.loads(path.read_text(encoding="utf-8"))
    asp["goals"][0].update(fields)
    path.write_text(json.dumps(asp) + "\n", encoding="utf-8")


def test_the_holder_moves_its_claim_forward_and_nothing_else(running_daemon):
    root, port = running_daemon
    world = root / "world"
    _seed(world, claimed=True)
    _patch_goal(world, started=OLD_CLAIM)
    status, body = _renew(port, CLAIMER_SID)
    assert status == 200, body
    goal = _read_goal(world, "g-001-01")
    assert goal["claimed_at"] > OLD_CLAIM and goal["last_modified"] >= goal["claimed_at"]
    assert (goal["claimed_by"], goal["claimed_by_sid"], goal["status"], goal["started"]) == (
        "alpha", CLAIMER_SID, "pending", OLD_CLAIM)


@pytest.mark.parametrize("sid, carried", [(CLAIMER_SID, True), (OTHER_SID, False)], ids=["holder", "take-over"])
def test_only_the_holder_carries_the_waits_of_its_claim_along(running_daemon, monkeypatch, sid, carried):
    """: a wait the holder stored during its claim stays one stored during it, or the release would
    retire it as crossed. Whoever takes the goal over later finds that wait there. The claim is stamped a second
    time after the history snapshot, so the mark has to follow that stamp: the snapshot is slow here."""
    from mind_api.src.endpoints import aspirations_write
    snapshot = aspirations_write.history.snapshot
    monkeypatch.setattr(aspirations_write.history, "snapshot",
                        lambda *a, **k: (time.sleep(1.1), snapshot(*a, **k))[1])
    root, port = running_daemon
    world = root / "world"
    _seed(world, claimed=True)
    wait = {"id": "pc-reply", "type": "file_check", "path": "reply.json", "stored_at": "2026-09-01T13:00:00"}
    _patch_goal(world, verification={"outcomes": ["o1"], "checks": [], "preconditions": [wait]})
    status, body = _post(port, "/v1/aspirations/claim", {"id": "g-001-01", "agent": "alpha", "sid": sid})
    assert status == 200, body
    goal = _read_goal(world, "g-001-01")
    assert goal["claimed_by_sid"] == sid and goal["claimed_at"] > OLD_CLAIM
    want = dict(wait, carried_at=goal["claimed_at"]) if carried else wait
    assert goal["verification"]["preconditions"] == [want]


def test_a_session_that_is_not_the_holder_takes_nothing(running_daemon):
    """The claim is long expired, so a plain claim by this caller would take the goal over."""
    root, port = running_daemon
    world = root / "world"
    _seed(world, claimed=True)
    status, body = _renew(port, OTHER_SID)
    assert status == 409 and "not_holder" in body
    goal = _read_goal(world, "g-001-01")
    assert (goal["claimed_by_sid"], goal["claimed_at"], goal["last_modified"]) == (
        CLAIMER_SID, OLD_CLAIM, SEEDED_LAST_MODIFIED)


def test_an_unclaimed_goal_is_not_claimed_by_a_renewal(running_daemon):
    root, port = running_daemon
    world = root / "world"
    _seed(world)
    status, body = _renew(port, CLAIMER_SID)
    assert status == 409 and "not_holder" in body
    assert _read_goal(world, "g-001-01").get("claimed_by") is None


def test_a_claim_made_across_lanes_renews_without_a_second_justification(running_daemon):
    root, port = running_daemon
    world = root / "world"
    _seed(world, claimed=True)
    _patch_goal(world, intended_agent="bravo")
    plain, body = _post(port, "/v1/aspirations/claim",
                        {"id": "g-001-01", "agent": "alpha", "sid": CLAIMER_SID})
    assert plain == 400 and "cross_lane_refused" in body      # the control: the lane check is live
    status, body = _renew(port, CLAIMER_SID)
    assert status == 200, body
    assert _read_goal(world, "g-001-01")["claimed_at"] > OLD_CLAIM
    ledger = world / "override-bypass-ledger.jsonl"
    assert not ledger.exists() or "g-001-01" not in ledger.read_text(encoding="utf-8")
