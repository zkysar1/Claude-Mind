"""A claim is stamped when it is persisted, not when it was decided ().

The merge layer arbitrates two live claims on one goal by first-claim-wins on claimed_at
(coordination_merge._merge_goal: "older claim stands"). claim() decided and stamped under the
goal-store lock, then took a history snapshot, then wrote. A shared-disk stall held one claim
request inside that snapshot for 1104 s (2026-11-22): a peer's claim landed during the stall, and
when the stalled write finally reached the store its stamp, taken 18 minutes earlier, outranked the
peer's claim at the merge. Both bodies had been told they held the goal.

claim() now re-reads the clock after the snapshot, so the stamp ranks the claim by when it landed.

WHAT IS PINNED
  * the claimed_at that is written is taken after the history snapshot returns, and last_modified
    carries the same reading
  * the seam, with the real merge handler: a claim that stalled in the snapshot LOSES the merge to
    a claim that landed during the stall; the control shows an uncontested claim still wins it
  * an unstalled claim is stamped inside the call window

The stall is the real snapshot wrapped with a sleep, so what is under test is where the stamp sits
relative to the slow step. Hermetic: a tmp world served by the in-process daemon thread,
STORAGE_BACKEND=local (mind_api/tests/conftest.py pins it).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

SID = "11111111-aaaa-bbbb-cccc-111111111111"
PEER_SID = "33333333-aaaa-bbbb-cccc-333333333333"
GID, ASP = "g-001-01", "asp-001"
STAMP = "%Y-%m-%dT%H:%M:%S"
# Long enough that the stamp taken after the snapshot is at least two whole seconds later than the
# one taken at the decision, whatever fraction of a second the claim started on.
STALL_S = 2.2


def _asp_blob(**goal_fields) -> bytes:
    goal = {"id": GID, "title": "Goal", "status": "pending", "recurring": False,
            "priority": "MEDIUM", "last_modified": "2026-01-01T00:00:00"}
    goal.update(goal_fields)
    asp = {"id": ASP, "title": "Aspiration", "status": "active", "priority": "LOW",
           "archived": False, "goals": [goal]}
    return (json.dumps(asp) + "\n").encode("utf-8")


def _seed(world: Path) -> None:
    world.mkdir(parents=True, exist_ok=True)
    (world / "aspirations.jsonl").write_bytes(_asp_blob())


def _peer_claim(stamp: str) -> dict:
    """Goal fields for a claim another agent persisted at `stamp`."""
    return dict(status="in-progress", claimed_by="bravo", claimed_by_sid=PEER_SID,
                claimed_at=stamp, last_modified=stamp, started=stamp)


def _claim(port):
    query = {"id": GID, "agent": "alpha", "sid": SID}
    url = f"http://127.0.0.1:{port}/v1/aspirations/claim?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, data=b"", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _goal(world: Path) -> dict:
    asp = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0])
    return asp["goals"][0]


def _stall_in_snapshot(monkeypatch, seen: dict) -> None:
    """Wrap the real history snapshot so it takes STALL_S, and note when it returned."""
    from mind_api.src.endpoints import aspirations_write as aw
    real = aw.history.snapshot

    def slow(*args, **kwargs):
        out = real(*args, **kwargs)
        time.sleep(STALL_S)
        seen["returned"] = datetime.now()
        return out

    monkeypatch.setattr(aw.history, "snapshot", slow)


def _merged_goal(local: bytes, remote: bytes) -> dict:
    from coordination_merge import merge_handler_for
    handler = merge_handler_for("world/aspirations.jsonl")
    assert handler is not None, "the goal store must stay merge-registered"
    merged = handler(local, remote)
    return json.loads(merged.decode("utf-8").splitlines()[0])["goals"][0]


# ---------------------------------------------------------------------------
# The stamp is taken after the slow step
# ---------------------------------------------------------------------------

def test_the_stamp_is_taken_after_the_history_snapshot_returns(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    seen: dict = {}
    _stall_in_snapshot(monkeypatch, seen)

    status, body = _claim(port)

    assert status == 200, (status, body)
    goal = _goal(world)
    stamped = datetime.strptime(goal["claimed_at"], STAMP)
    assert stamped >= seen["returned"].replace(microsecond=0), (goal["claimed_at"], seen["returned"])
    assert goal["last_modified"] == goal["claimed_at"], "last_modified rides the same clock reading"


def test_an_unstalled_claim_is_stamped_inside_the_call(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    before = datetime.now().replace(microsecond=0)

    status, body = _claim(port)
    after = datetime.now()

    assert status == 200, (status, body)
    goal = _goal(world)
    assert before <= datetime.strptime(goal["claimed_at"], STAMP) <= after, goal["claimed_at"]
    assert goal["last_modified"] == goal["claimed_at"]


# ---------------------------------------------------------------------------
# The seam: the real claim stamp meets the real merge handler
# ---------------------------------------------------------------------------

def test_a_claim_that_stalled_loses_the_merge_to_a_claim_that_landed_meanwhile(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    base = datetime.now().replace(microsecond=0)
    landed_during_the_stall = (base + timedelta(seconds=1)).strftime(STAMP)
    remote = _asp_blob(**_peer_claim(landed_during_the_stall))
    _stall_in_snapshot(monkeypatch, {})

    status, body = _claim(port)
    assert status == 200, (status, body)
    merged = _merged_goal((world / "aspirations.jsonl").read_bytes(), remote)

    assert (merged["claimed_by"], merged["claimed_by_sid"]) == ("bravo", PEER_SID), merged
    assert merged["claimed_at"] == landed_during_the_stall, merged


def test_an_uncontested_claim_still_wins_the_merge(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    remote = _asp_blob()
    _stall_in_snapshot(monkeypatch, {})

    status, body = _claim(port)
    assert status == 200, (status, body)
    merged = _merged_goal((world / "aspirations.jsonl").read_bytes(), remote)

    assert (merged["claimed_by"], merged["claimed_by_sid"]) == ("alpha", SID), merged
