"""A same-agent claim made seconds ago is refused, not taken over as dormant ().

Two Bodies of one agent claimed one goal 3 to 32 s apart five times. Each time the
second claim was accepted as a take-over of a "dormant" holder that was working, the
first Body was told its claim had succeeded, and neither learned of the other until a
commit, a unit later. The liveness probes read a Body as dormant exactly when it has
just claimed: its heartbeat and in-flight row reach another box more slowly than the
claim record does. claim() now treats a claim younger than _FRESH_CLAIM_GRACE_S as
live (first writer wins), so the second claimant is told in one call.

The endpoint's own liveness predicate answers "not live" in this tmp project (it has
no runner-heartbeat config, so the predicate fails open to False). That is the
situation the grace exists for, so these tests need no probe stub.

WHAT IS PINNED
  * a claim 0 to 240 s old, held by another session of the same agent, is refused
    409 same_agent_other_session; the store is untouched and no take-over row is written
  * a claim older than the window is still taken over, and the take-over row carries
    the displaced claim's age (after a daemon restart a row below the window age is the
    grace failing)
  * the same session re-claiming inside the window stays an idempotent no-op
  * an unparseable or offset-aware stamp is not young: take-over as before, never a 500
  * a lock timeout names who holds the goal; a different OSError, an unreadable store
    or an absent goal leaves the error exactly as it was

The ages are literals, not derived from the constant, so a change to the window moves
a case across the line instead of moving the line with it.

Hermetic: a tmp world served by the in-process daemon thread, STORAGE_BACKEND=local
(mind_api/tests/conftest.py pins it).
"""
from __future__ import annotations

import contextlib
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest

# Claim POSTs MUST carry a sid: the endpoint refuses sid-less world-goal claims
# (-b) and production always sends one (guard-920).
SID = "11111111-aaaa-bbbb-cccc-111111111111"          # the second claimant
HOLDER_SID = "22222222-dddd-eeee-ffff-222222222222"   # the first claimant, same agent
GID, ASP = "g-001-01", "asp-001"
LEDGER_GATE = "claim-cross-session-takeover"


def _stamp(age_s: float) -> str:
    return (datetime.now() - timedelta(seconds=age_s)).strftime("%Y-%m-%dT%H:%M:%S")


def _seed(world: Path, **goal_fields):
    world.mkdir(parents=True, exist_ok=True)
    goal = {"id": GID, "title": "Goal", "status": "pending", "recurring": False,
            "priority": "MEDIUM", "last_modified": "2026-01-01T00:00:00"}
    goal.update(goal_fields)
    asp = {"id": ASP, "title": "Aspiration", "status": "active", "priority": "LOW",
           "archived": False, "goals": [goal]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")


def _held(age_s, sid=HOLDER_SID, **extra):
    """Goal fields for a goal another session of alpha claimed age_s seconds ago."""
    return dict(status="in-progress", claimed_by="alpha", claimed_by_sid=sid,
                claimed_at=_stamp(age_s), **extra)


def _claim(port, sid=SID):
    query = {"id": GID, "agent": "alpha", "sid": sid}
    url = f"http://127.0.0.1:{port}/v1/aspirations/claim?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, data=b"", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _goal(world: Path) -> dict:
    asp = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0])
    return asp["goals"][0]


def _takeover_rows(world: Path) -> list:
    path = world / "override-bypass-ledger.jsonl"
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r.get("gate") == LEDGER_GATE]


# ---------------------------------------------------------------------------
# A young claim by another session of the same agent is refused
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("age_s", [0, 3, 32, 120, 240])
def test_a_young_claim_by_another_session_is_refused_and_untouched(running_daemon, age_s):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, **_held(age_s))
    before = (world / "aspirations.jsonl").read_bytes()

    status, body = _claim(port)

    assert status == 409 and body["error"] == "same_agent_other_session", (status, body)
    assert HOLDER_SID in body["detail"] and "treated as live" in body["detail"], body["detail"]
    assert (world / "aspirations.jsonl").read_bytes() == before, "a refused claim writes nothing"
    assert _takeover_rows(world) == [], "a refusal is not a take-over"


def test_a_claim_dated_a_moment_ahead_by_clock_skew_is_still_young(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, **_held(-2))

    status, body = _claim(port)

    assert status == 409 and body["error"] == "same_agent_other_session", (status, body)
    assert _goal(world)["claimed_by_sid"] == HOLDER_SID


def test_a_claim_dated_far_ahead_is_not_young(running_daemon):
    """A stamp an hour in the future was not made by a live claimer. A garbage stamp
    must not wedge the goal, so it is taken over as an unreadable one is."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, **_held(-3600))

    status, body = _claim(port)

    assert status == 200, body
    assert _goal(world)["claimed_by_sid"] == SID


# ---------------------------------------------------------------------------
# What the grace leaves alone
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("age_s", [900, 7200])
def test_an_older_claim_is_still_taken_over_and_the_row_carries_its_age(running_daemon, age_s):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, **_held(age_s))

    status, body = _claim(port)

    assert status == 200, body
    assert _goal(world)["claimed_by_sid"] == SID
    rows = _takeover_rows(world)
    assert len(rows) == 1, rows
    assert abs(rows[0]["context"]["displaced_claim_age_s"] - age_s) < 10, rows[0]


def test_the_same_session_reclaiming_inside_the_window_is_a_no_op(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, **_held(5, sid=SID))

    status, body = _claim(port)

    assert status == 200, body
    assert _goal(world)["claimed_by_sid"] == SID
    assert _takeover_rows(world) == []


def test_a_claim_with_no_session_on_the_record_is_unchanged(running_daemon):
    """A legacy claim stores no sid, so there is no other session to refuse."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, status="in-progress", claimed_by="alpha", claimed_at=_stamp(5))

    status, body = _claim(port)

    assert status == 200, body
    assert _goal(world)["claimed_by_sid"] == SID
    assert _takeover_rows(world) == []


@pytest.mark.parametrize("stamp", ["not-a-time", "2026-11-24T17:07:02+00:00"])
def test_an_unreadable_stamp_is_not_young(running_daemon, stamp):
    """Missing, unparseable or offset-aware (it cannot be subtracted from a naive
    now): legacy residue. The take-over rules treat that as stale, so it is taken over
    as before, with no age on the row, and never as a 500."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, status="in-progress", claimed_by="alpha", claimed_by_sid=HOLDER_SID,
          claimed_at=stamp)

    status, body = _claim(port)

    assert status == 200, body
    assert _goal(world)["claimed_by_sid"] == SID
    rows = _takeover_rows(world)
    assert len(rows) == 1 and "displaced_claim_age_s" not in rows[0]["context"], rows


# ---------------------------------------------------------------------------
# A lock timeout names who holds the goal
# ---------------------------------------------------------------------------

def _lock_raising(exc):
    @contextlib.contextmanager
    def locked(path, **kwargs):
        raise exc
        yield  # pragma: no cover
    return locked


LOCK_TEXT = "Could not acquire lock: world/aspirations.lock"


def test_a_lock_timeout_names_the_holder(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, **_held(40))
    monkeypatch.setattr(aw.file_locks, "locked", _lock_raising(TimeoutError(LOCK_TEXT)))

    status, body = _claim(port)

    assert status == 500 and body["error"] == "write_failed", (status, body)
    detail = body["detail"]
    assert detail.startswith(LOCK_TEXT), "the lock text stays first: callers match on it"
    assert "claimed_by=alpha" in detail and f"claimed_by_sid={HOLDER_SID}" in detail, detail
    assert "status=in-progress" in detail and "claimed_at=" in detail, detail


def test_a_lock_timeout_on_an_unclaimed_goal_says_so(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    _seed(project_root / "world")
    monkeypatch.setattr(aw.file_locks, "locked", _lock_raising(TimeoutError(LOCK_TEXT)))

    status, body = _claim(port)

    assert status == 500 and body["detail"].startswith(LOCK_TEXT), (status, body)
    assert "claimed_by=None" in body["detail"] and "claimed_by_sid=None" in body["detail"], body["detail"]


def test_an_error_that_is_not_a_lock_timeout_gets_no_note(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    _seed(project_root / "world", **_held(40))
    monkeypatch.setattr(aw.file_locks, "locked", _lock_raising(OSError("disk full")))

    status, body = _claim(port)

    assert (status, body["error"], body["detail"]) == (500, "write_failed", "disk full"), body


def test_a_store_that_cannot_be_read_leaves_the_lock_error_as_it_was(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    _seed(project_root / "world", **_held(40))
    monkeypatch.setattr(aw.file_locks, "locked", _lock_raising(TimeoutError(LOCK_TEXT)))

    def unreadable(path):
        raise ValueError("store unreadable")
    monkeypatch.setattr(aw, "_read_jsonl", unreadable)

    status, body = _claim(port)

    assert (status, body["error"], body["detail"]) == (500, "write_failed", LOCK_TEXT), body


def test_a_lock_timeout_on_an_absent_goal_leaves_the_lock_error_as_it_was(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    monkeypatch.setattr(aw.file_locks, "locked", _lock_raising(TimeoutError(LOCK_TEXT)))

    query = {"id": "g-999-99", "agent": "alpha", "sid": SID}
    url = f"http://127.0.0.1:{port}/v1/aspirations/claim?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, data=b"", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(req, timeout=10)
    body = json.loads(info.value.read().decode("utf-8"))

    assert (info.value.code, body["detail"]) == (500, LOCK_TEXT), body
