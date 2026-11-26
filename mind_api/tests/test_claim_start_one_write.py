"""POST /v1/aspirations/claim?start=true -- a unit START in ONE rewrite ().

A unit start used to be a claim followed by a separate `update-goal status
in-progress`. On a whole-object-PUT store each call is a full rewrite of
aspirations.jsonl, and the PUT count, not the byte count, is the lever the
goal-store cost work is short of. `&start=true` lands the pending -> in-progress
flip, and the aspiration-level cascade that flip fires, in the SAME locked write
as the claim triple, after every claim gate has passed.

THE BASELINE IS TWO, NOT THREE. The goal was filed on 2026-10-02 with a start of
three writes (claim, status, `started`). `started` has been claim-owned since
g-115-2175 and the loop stopped writing it on 2026-10-09 (g-115-10090), so the
two-call path below reads 2 at HEAD. test_the_two_call_start_is_two_rewrites pins
that number, so the next reader cannot re-derive 3 from the goal text.

WHAT IS PINNED
  * ONE write -- a single store rewrite, history snapshot and changelog row for
    claim + start (the two-call path reads 2/2/2).
  * The SAME END STATE as the two-call path: status, selection_count, and the
    recomputed aspiration progress, compared field by field against a goal that
    took the old path in the same store. Only the clock-stamped fields differ.
  * The cascade fires ONCE: an old-protocol Body that still writes the separate
    status after a start-claim does not double-count (update_goal's own
    old_status != "in-progress" guard).
  * OPT-IN: a claim that does not ask for `start` answers byte-identically and
    touches nothing it never touched (no status, no cascade, no `start` key).
  * ONLY `pending` starts. `in-progress` is already started (no second bump); any
    other non-terminal status keeps its status and the reason comes back -- a start
    that cannot apply never refuses a claim that is valid today.
  * A REFUSED claim writes nothing and starts nothing (guard-2793/923/5550: the
    stray in-progress write that used to follow a refused claim).
  * A field the authoritative store does not carry fails the call and is NAMED:
    exactly the unconfirmed field, never both, never none. A plain claim keeps
    its claimed_by-only check.

Hermetic: a tmp world served by the in-process daemon thread, STORAGE_BACKEND=local
(mind_api/tests/conftest.py pins it). The counters wrap the module's own writer, so
they see exactly the rewrites the route makes.
"""
from __future__ import annotations

import copy
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

# Claim POSTs MUST carry a sid: the endpoint refuses sid-less world-goal claims
# (-b) and production always sends one. Omitting it would exercise a
# branch production never takes (guard-920).
SID = "77777777-bbbb-cccc-dddd-777777777777"
OTHER_SID = "88888888-bbbb-cccc-dddd-888888888888"

GID_A = "g-001-01"   # takes the two-call path
GID_B = "g-002-01"   # takes the start-claim path
ASP_A, ASP_B = "asp-001", "asp-002"

SEEDED_SELECTION = 2
SEEDED_LAST_SELECTED = "2026-01-01T00:00:00"
SEEDED_LAST_MODIFIED = "2026-01-01T00:00:00"
# Deliberately WRONG: the aspiration holds one goal. update_goal recomputes
# progress on every write, so the two-call path corrects this and a start that
# skipped the recompute would leave it -- which is what makes the recompute
# observable in the end-state comparison.
STALE_PROGRESS = {"completed_goals": 0, "total_goals": 99, "recurring_goals": 0}


def _post(port, path, query, *, agent="alpha", body=None):
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    data = None if body is None else body.encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _claim(port, gid, *, start=None, sid=SID):
    query = {"id": gid, "agent": "alpha", "sid": sid}
    if start is not None:
        query["start"] = start
    return _post(port, "/v1/aspirations/claim", query)


def _set_status(port, gid, value="in-progress"):
    return _post(port, "/v1/aspirations/update-goal",
                 {"id": gid, "field": "status", "source": "world", "sid": SID},
                 body=json.dumps(value))


def _goal(gid, **extra):
    goal = {"id": gid, "title": f"Goal {gid}", "status": "pending",
            "recurring": False, "priority": "MEDIUM",
            "last_modified": SEEDED_LAST_MODIFIED}
    goal.update(extra)
    return goal


def _asp(aid, goal):
    return {"id": aid, "title": f"Aspiration {aid}", "status": "active",
            "priority": "LOW", "archived": False,
            "selection_count": SEEDED_SELECTION,
            "last_selected": SEEDED_LAST_SELECTED,
            "goals": [goal], "progress": dict(STALE_PROGRESS)}


def _seed(world: Path, goal_a=None, goal_b=None):
    world.mkdir(parents=True, exist_ok=True)
    rows = [_asp(ASP_A, goal_a or _goal(GID_A)), _asp(ASP_B, goal_b or _goal(GID_B))]
    (world / "aspirations.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in rows), encoding="utf-8")


def _store(world: Path) -> list:
    return [json.loads(l) for l in
            (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def _read(world: Path, gid: str):
    """-> (goal, aspiration) read back out of the PERSISTED store."""
    for asp in _store(world):
        for goal in asp.get("goals", []):
            if goal.get("id") == gid:
                return goal, asp
    raise AssertionError(f"goal {gid} not found in {world}")


def _count_rewrites(monkeypatch):
    """-> (store writes, history snapshots, changelog summaries) the calls that follow make."""
    from mind_api.src.endpoints import aspirations_write as aw
    writes, snapshots, rows = [], [], []
    real_write = aw._atomic_write_jsonl
    monkeypatch.setattr(aw, "_atomic_write_jsonl",
                        lambda p, items: (writes.append(p), real_write(p, items))[1])
    real_snap, real_append = aw.history.snapshot, aw.changelog.append
    monkeypatch.setattr(aw.history, "snapshot",
                        lambda *a, **k: (snapshots.append(k.get("summary")), real_snap(*a, **k))[1])
    monkeypatch.setattr(aw.changelog, "append",
                        lambda *a, **k: (rows.append(k.get("summary")), real_append(*a, **k))[1])
    return writes, snapshots, rows


# ---------------------------------------------------------------------------
# The count: two rewrites before, one now
# ---------------------------------------------------------------------------

def test_the_two_call_start_is_two_rewrites(running_daemon, monkeypatch):
    """The baseline at HEAD. `started` is claim-owned, so the old start is a claim
    and a status write: 2, where the goal text (2026-10-02) says 3."""
    project_root, port = running_daemon
    _seed(project_root / "world")
    writes, snapshots, rows = _count_rewrites(monkeypatch)

    assert _claim(port, GID_A)[0] == 200
    assert _set_status(port, GID_A)[0] == 200

    assert (len(writes), len(snapshots)) == (2, 2), (
        f"the two-call start must read 2 store writes and 2 snapshots, got "
        f"{len(writes)}/{len(snapshots)}: the comparison below is against this number")
    assert rows == [f"claim {GID_A}", f"update-goal {GID_A} status"]


def test_a_start_claim_is_one_rewrite(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    writes, snapshots, rows = _count_rewrites(monkeypatch)

    status, body = _claim(port, GID_B, start="true")

    assert status == 200, body
    assert body["start"] == "applied"
    assert (len(writes), len(snapshots)) == (1, 1), (
        f"claim + start must be ONE store rewrite and ONE snapshot, got "
        f"{len(writes)}/{len(snapshots)}")
    assert rows == [f"claim {GID_B} +start"], "the changelog names the consolidated shape"

    goal, asp = _read(world, GID_B)
    assert (goal["status"], goal["claimed_by"], goal["claimed_by_sid"]) == ("in-progress", "alpha", SID)
    assert goal["started"], "the claim still owns `started`"
    assert asp["selection_count"] == SEEDED_SELECTION + 1
    assert asp["last_selected"] > SEEDED_LAST_SELECTED


# ---------------------------------------------------------------------------
# The end state: identical to the two-call path
# ---------------------------------------------------------------------------

CLOCK_STAMPED_GOAL_FIELDS = ("claimed_at", "last_modified", "started")


def _normalised(world: Path, gid: str):
    goal, asp = _read(world, gid)
    goal, asp = copy.deepcopy(goal), copy.deepcopy(asp)
    clock = {k: goal.pop(k, None) for k in CLOCK_STAMPED_GOAL_FIELDS}
    clock["last_selected"] = asp.pop("last_selected", None)
    goal["id"], goal["title"] = "<id>", "<title>"
    asp["id"], asp["title"], asp["goals"] = "<id>", "<title>", []
    return goal, asp, clock


def test_the_end_state_is_the_two_call_end_state(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)

    assert _claim(port, GID_A)[0] == 200
    assert _set_status(port, GID_A)[0] == 200
    assert _claim(port, GID_B, start="true")[0] == 200

    goal_a, asp_a, clock_a = _normalised(world, GID_A)
    goal_b, asp_b, clock_b = _normalised(world, GID_B)
    assert goal_b == goal_a, "the goal record must be the two-call record, field for field"
    assert asp_b == asp_a, "the aspiration (selection_count, progress) must match too"
    # The mask above must not be hiding a field one path forgot to stamp.
    assert all(clock_a.values()) and all(clock_b.values()), (clock_a, clock_b)
    for clock in (clock_a, clock_b):
        assert clock["last_selected"] > SEEDED_LAST_SELECTED, "both paths advance last_selected"
    assert asp_b["progress"] != STALE_PROGRESS, "update_goal recomputes progress; so must a start"


def test_the_cascade_fires_once(running_daemon):
    """A Body still on the old protocol writes the separate status after its
    start-claim. That must not count the selection twice."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)

    assert _claim(port, GID_B, start="true")[0] == 200
    assert _read(world, GID_B)[1]["selection_count"] == SEEDED_SELECTION + 1
    assert _set_status(port, GID_B)[0] == 200
    assert _read(world, GID_B)[1]["selection_count"] == SEEDED_SELECTION + 1


# ---------------------------------------------------------------------------
# The contract: opt-in, and only pending starts
# ---------------------------------------------------------------------------

def test_a_plain_claim_is_unchanged(running_daemon):
    """No `start`: no status flip, no cascade, no recompute, no `start` key."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)

    status, body = _claim(port, GID_B)

    assert status == 200, body
    assert "start" not in body, "a plain claim answers as it always did"
    goal, asp = _read(world, GID_B)
    assert goal["status"] == "pending" and goal["claimed_by"] == "alpha"
    assert asp["selection_count"] == SEEDED_SELECTION
    assert asp["last_selected"] == SEEDED_LAST_SELECTED
    assert asp["progress"] == STALE_PROGRESS, "a plain claim never recomputed progress"


@pytest.mark.parametrize("spelling,applies", [
    ("true", True), ("1", True), ("yes", True), ("TRUE", True),
    ("false", False), ("0", False), ("no", False), ("", False),
])
def test_only_a_truthy_start_applies(running_daemon, spelling, applies):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)

    status, body = _claim(port, GID_B, start=spelling)

    assert status == 200, body
    assert ("start" in body) is applies
    assert (_read(world, GID_B)[0]["status"] == "in-progress") is applies


def test_an_in_progress_goal_is_already_started(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, goal_b=_goal(GID_B, status="in-progress"))
    writes, _snaps, _rows = _count_rewrites(monkeypatch)

    status, body = _claim(port, GID_B, start="true")

    assert status == 200, body
    assert body["start"] == "already-in-progress"
    assert len(writes) == 1, "the claim itself is the one write"
    goal, asp = _read(world, GID_B)
    assert goal["status"] == "in-progress" and goal["claimed_by"] == "alpha"
    assert asp["selection_count"] == SEEDED_SELECTION, "no second bump on a resume"


def test_a_blocked_goal_keeps_its_status_and_the_reason_comes_back(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, goal_b=_goal(GID_B, status="blocked"))

    status, body = _claim(port, GID_B, start="true")

    assert status == 200, "a start that cannot apply must not refuse a claim valid today"
    assert body["start"].startswith("not-applied") and "'blocked'" in body["start"], body["start"]
    goal, asp = _read(world, GID_B)
    assert (goal["status"], goal["claimed_by"]) == ("blocked", "alpha")
    assert asp["selection_count"] == SEEDED_SELECTION


def test_a_cross_agent_claim_never_starts_the_goal(running_daemon, monkeypatch):
    """rb-3673: the claimer is `alpha` but the queue header names `bravo`, so this is
    a partner's goal. The claim stands; the goal is not started, because a claimless
    in-progress on a partner's goal is flipped back by the partner's own sweep."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    writes, _snaps, _rows = _count_rewrites(monkeypatch)

    status, body = _post(port, "/v1/aspirations/claim",
                         {"id": GID_B, "agent": "alpha", "sid": SID, "start": "true"},
                         agent="bravo")

    assert status == 200, body
    assert body["start"].startswith("not-applied: cross-agent claim"), body["start"]
    assert len(writes) == 1, "the claim itself is the one write"
    goal, asp = _read(world, GID_B)
    assert (goal["status"], goal["claimed_by"]) == ("pending", "alpha")
    assert asp["selection_count"] == SEEDED_SELECTION


def test_a_goal_that_would_fail_validation_keeps_its_status(running_daemon, monkeypatch):
    """The status write this replaces was validated (a 400 on a goal update_goal would
    refuse). A start that cannot validate must not refuse the claim, and must not
    flip the status: the claim stands, the reason comes back."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, goal_b=_goal(GID_B, interval_hours=-5))
    writes, _snaps, _rows = _count_rewrites(monkeypatch)

    status, body = _claim(port, GID_B, start="true")

    assert status == 200, body
    assert body["start"].startswith("not-applied") and "interval_hours" in body["start"], body["start"]
    assert len(writes) == 1, "the claim itself is the one write"
    goal, asp = _read(world, GID_B)
    assert (goal["status"], goal["claimed_by"]) == ("pending", "alpha")
    assert asp["selection_count"] == SEEDED_SELECTION


# ---------------------------------------------------------------------------
# Refusals write nothing and start nothing
# ---------------------------------------------------------------------------

def test_a_goal_held_by_another_agent_is_refused_and_untouched(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    held = _goal(GID_B, claimed_by="bravo", claimed_by_sid=OTHER_SID,
                 claimed_at=datetime.now().isoformat(timespec="seconds"))
    _seed(world, goal_b=held)
    before = (world / "aspirations.jsonl").read_bytes()
    writes, _snaps, _rows = _count_rewrites(monkeypatch)

    status, body = _claim(port, GID_B, start="true")

    assert status == 409 and body["error"] == "already_claimed", body
    assert not writes, "a refused claim must not rewrite the store"
    assert (world / "aspirations.jsonl").read_bytes() == before


def test_a_terminal_goal_is_refused_and_untouched(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, goal_b=_goal(GID_B, status="completed"))
    before = (world / "aspirations.jsonl").read_bytes()
    writes, _snaps, _rows = _count_rewrites(monkeypatch)

    status, body = _claim(port, GID_B, start="true")

    assert status == 409 and body["error"] == "goal_terminal", body
    assert not writes
    assert (world / "aspirations.jsonl").read_bytes() == before


# ---------------------------------------------------------------------------
# Read every field back: a field the store lacks fails the call and is named
# ---------------------------------------------------------------------------

def _lookup_returning(world: Path, **overrides):
    """An _authoritative_goal_lookup stand-in: the persisted goal, with `overrides`
    standing for fields the authoritative store did NOT take."""
    def lookup(live_path, asp_id, goal_id):
        goal = copy.deepcopy(_read(world, goal_id)[0])
        goal.update(overrides)
        return "found", goal
    return lookup


def test_a_status_the_store_lacks_is_named_and_only_it(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    monkeypatch.setattr(aw, "_authoritative_goal_lookup",
                        _lookup_returning(world, status="pending"))

    status, body = _claim(port, GID_B, start="true")

    assert (status, body["error"]) == (500, "claim_not_persisted"), body
    assert "status" in body["detail"], body
    assert "claimed_by" not in body["detail"], "the claim landed; naming it would mislead"


def test_a_claim_the_store_lacks_is_named_and_only_it(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    monkeypatch.setattr(aw, "_authoritative_goal_lookup",
                        _lookup_returning(world, claimed_by=None))

    status, body = _claim(port, GID_B, start="true")

    assert (status, body["error"]) == (500, "claim_not_persisted"), body
    assert "claimed_by" in body["detail"], body
    assert "status:" not in body["detail"], "the status landed; naming it would mislead"


def test_a_confirming_read_back_is_a_200(running_daemon, monkeypatch):
    """Positive control for the two failures above: the SAME hook, returning the
    written goal, succeeds -- so those failures come from the missing field, not
    from the hook being unusable."""
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    monkeypatch.setattr(aw, "_authoritative_goal_lookup", _lookup_returning(world))

    status, body = _claim(port, GID_B, start="true")

    assert status == 200, body
    assert body["start"] == "applied"


def test_a_peer_sid_over_my_claim_fails_a_start_claim_and_names_it(running_daemon, monkeypatch):
    """: claimed_by is the agent name every Body of one agent shares, so a
    peer Body's claim landing over mine read back as persisted. The read-back now
    also carries MY sid; another sid there fails the call and is named."""
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    monkeypatch.setattr(aw, "_authoritative_goal_lookup",
                        _lookup_returning(world, claimed_by_sid=OTHER_SID))

    status, body = _claim(port, GID_B, start="true")

    assert (status, body["error"]) == (500, "claim_not_persisted"), body
    assert "claimed_by_sid" in body["detail"] and OTHER_SID in body["detail"], body
    assert "status:" not in body["detail"], "the status landed; naming it would mislead"


def test_a_peer_sid_over_my_claim_fails_a_plain_claim(running_daemon, monkeypatch):
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    monkeypatch.setattr(aw, "_authoritative_goal_lookup",
                        _lookup_returning(world, claimed_by_sid=OTHER_SID))

    status, body = _claim(port, GID_B)

    assert (status, body["error"]) == (500, "claim_not_persisted"), body


def test_a_plain_claim_keeps_its_claimed_by_check(running_daemon, monkeypatch):
    """The elif restructure must leave the plain claim's loss detection as it was."""
    from mind_api.src.endpoints import aspirations_write as aw
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    monkeypatch.setattr(aw, "_authoritative_goal_lookup",
                        _lookup_returning(world, claimed_by=None))

    status, body = _claim(port, GID_B)

    assert (status, body["error"]) == (500, "claim_not_persisted"), body
    assert "retry the claim" in body["detail"]
    assert "with start" not in body["detail"], "a plain claim must not report the start-claim message"
