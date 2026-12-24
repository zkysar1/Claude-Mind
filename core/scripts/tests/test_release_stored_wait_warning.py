"""test_release_stored_wait_warning.py -- a not-due release warns when a stored wait already passes ().

THE DEFECT. release() typed a not-due verdict but never evaluated the goal's OWN
verification.preconditions. When one of the goal's stored waits already passed at
release time, the release text was stale, the goal was re-offered at once, the
next Body re-derived the same verdict, and the not-due kind stopped being
honoured. MEASURED on g-370-09 pass 12: released not-due at
2026-12-11T21:34:13 while pc-370-09-r27-seat-start-or-vwa-verdict returned rc 0;
claimed again at 21:35:23.

THE FIX. The not-due branch of release() evaluates the goal's stored waits with
predicate.evaluate(..., command_cache=False) and appends a STORED-WAIT WARNING
naming each wait that PASSES at this moment. The warning is advisory: the
release still happens, and the warning reaches the caller through the response
`warnings` list, which aspirations-release.sh forwards to stderr.

What is pinned here:
  * a not-due release of a goal whose stored wait PASSES carries a warning
    naming the wait id, and the release itself still succeeds;
  * a not-due release of a goal whose stored wait FAILS carries NO warning;
  * a not-due release of a goal with NO stored waits carries no warning;
  * a release of ANOTHER kind on a goal with a passing wait carries no warning
    (the check is the not-due verdict's, not the release's).

after_time waits are used so the tests measure pure clock predicates and need
no allowlisted command subprocess.

HOW THESE RUN: a real in-process daemon over a tmp world (DaemonFixture), the
harness test_release_renews_defer.py uses, with the release posted the way a
worker Body's aspirations-release.sh posts it.

Run: STORAGE_BACKEND=local python -m pytest \
     core/scripts/tests/test_release_stored_wait_warning.py -q
"""

from __future__ import annotations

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

GOAL_ID = "g-300-01"
SID = "33333333-dddd-eeee-ffff-333333333333"
CLAIMED_AT = "2026-12-11T21:00:00"
GATE_HOLDS = "gate still holds per the last probe"


def _iso(delta: timedelta) -> str:
    return (datetime.now() + delta).strftime("%Y-%m-%dT%H:%M:%S")


def _make_world(tmp: Path, *, preconditions: list) -> Path:
    """One in-progress world goal held by a worker session, with the waits given."""
    world = tmp / "world"
    world.mkdir()
    goal = {
        "id": GOAL_ID, "title": "Goal with stored waits a not-due release probes",
        "description": "Exercises the stored-wait warning on a not-due release",
        "status": "in-progress", "priority": "MEDIUM", "blocked_by": [],
        "category": "framework-architecture", "recurring": False,
        "verification": {"outcomes": ["x"], "checks": [],
                         "preconditions": preconditions},
        "origin_signal": "user_directive", "participants": ["agent"],
        "claimed_by": "alpha", "claimed_at": CLAIMED_AT, "claimed_by_sid": SID,
        "last_modified": CLAIMED_AT,
    }
    asp = {
        "id": "asp-300", "title": "stored-wait warning regression",
        "motivation": "Test release() warning on passing stored waits",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-07-01T00:00:00", "goals": [goal],
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _release(port: int, *, kind: str, reason: str | None = GATE_HOLDS) -> tuple[int, dict]:
    """POST a release the way a worker Body's aspirations-release.sh does."""
    params = {"id": GOAL_ID, "source": "world", "sid": SID, "reason_kind": kind}
    if reason is not None:
        params["reason"] = reason
    if kind == "role":
        params["role_act"] = "store-write"  # without an act the entry would read other ()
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


def _released(preconditions: list, kind: str,
              reason: str | None = GATE_HOLDS,
              recorded_kind: str | None = None) -> dict:
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), preconditions=preconditions)
        with DaemonFixture(world, agent="alpha") as df:
            code, resp = _release(df.port, kind=kind, reason=reason)
        assert code == 200, resp
        assert resp.get("ok") is True, resp
        goal = resp.get("goal") or {}
        assert goal.get("status") == "pending", (
            "the release itself must still happen — the warning is advisory")
        assert goal.get("release_negatives", [{}])[-1].get("kind") == (recorded_kind or kind)
        return resp


PASSING_WAIT = {
    "id": "pc-wait-passed", "type": "after_time",
    "anchor": _iso(timedelta(hours=-24)), "delay_seconds": 0,
}
FAILING_WAIT = {
    "id": "pc-wait-held", "type": "after_time",
    "anchor": _iso(timedelta(hours=24)), "delay_seconds": 0,
}


def _wait_warning(resp: dict) -> str | None:
    for w in resp.get("warnings") or []:
        if "STORED-WAIT WARNING" in w:
            return w
    return None


def test_a_not_due_release_warns_when_a_stored_wait_already_passes():
    resp = _released([PASSING_WAIT, FAILING_WAIT], "not-due")
    warn = _wait_warning(resp)
    assert warn is not None, (
        "a stored wait that passes at release time must be named: "
        f"{resp.get('warnings')}")
    assert "pc-wait-passed" in warn, warn
    # only the PASSING wait is named among the passes at this moment
    head = warn.split("already PASS at this moment:")[1].split(".")[0]
    assert "pc-wait-passed" in head, head
    assert "pc-wait-held" not in head, head


def test_a_not_due_release_of_a_holding_wait_carries_no_warning():
    resp = _released([FAILING_WAIT], "not-due")
    assert _wait_warning(resp) is None, (
        "a wait that still holds is the normal not-due case: no warning "
        f"{resp.get('warnings')}")


def test_a_not_due_release_of_a_goal_with_no_stored_waits_carries_no_warning():
    # : a goal with no hold at all is recorded as other (nothing says when it is due)
    resp = _released([], "not-due", recorded_kind="other")
    assert _wait_warning(resp) is None, resp.get("warnings")


@pytest.mark.parametrize("kind", ["progress", "role", "other", "locus", "capability"])
def test_other_release_kinds_never_warn_even_on_a_passing_wait(kind):
    resp = _released([PASSING_WAIT], kind)
    assert _wait_warning(resp) is None, (
        f"a {kind} release is not the not-due verdict, so it must not "
        f"evaluate stored waits: {resp.get('warnings')}")


#  x . A release ends the claim, and the same write retires the stored waits that
# claim crossed (a stamped wait stored before the claim began: the selector withheld the goal until it
# held). A crossed wait passes by construction, so the warning must measure only the waits that stay,
# or every re-park of a parked goal would name a wait this very write has just removed.
CROSSED_WAIT = {
    "id": "pc-wait-crossed", "type": "after_time",
    "anchor": _iso(timedelta(hours=-24)), "delay_seconds": 0,
    "stored_at": "2026-12-11T20:00:00",  # before CLAIMED_AT: the claim crossed it
}
IN_CLAIM_WAIT = {
    "id": "pc-wait-in-claim", "type": "after_time",
    "anchor": _iso(timedelta(hours=-24)), "delay_seconds": 0,
    "stored_at": "2026-12-11T21:30:00",  # after CLAIMED_AT: stored during this claim
}


def _stored_ids(resp: dict) -> list:
    pcs = ((resp.get("goal") or {}).get("verification") or {}).get("preconditions") or []
    return [p.get("id") for p in pcs]


def test_a_wait_the_claim_crossed_is_retired_and_never_named_by_the_warning():
    resp = _released([CROSSED_WAIT], "not-due")
    assert _wait_warning(resp) is None, (
        "the crossed wait is retired in this write, so it is not a gate that already passes: "
        f"{resp.get('warnings')}")
    assert _stored_ids(resp) == [], _stored_ids(resp)
    assert any("retired 1 spent stored wait" in w for w in resp.get("warnings") or []), (
        resp.get("warnings"))


def test_a_crossed_box_local_wait_stays_and_is_never_named_by_the_warning():
    # : a box_local verdict is one box's, so the release keeps the wait; the claim
    # still crossed it, so it passes by construction and the warning must not name it.
    resp = _released([dict(CROSSED_WAIT, box_local=True)], "not-due")
    assert _wait_warning(resp) is None, resp.get("warnings")
    assert _stored_ids(resp) == ["pc-wait-crossed"], _stored_ids(resp)


def test_a_wait_stored_during_the_claim_still_warns_beside_a_crossed_one():
    resp = _released([CROSSED_WAIT, IN_CLAIM_WAIT], "not-due")
    warn = _wait_warning(resp)
    assert warn is not None, resp.get("warnings")
    head = warn.split("already PASS at this moment:")[1].split(".")[0]
    assert "pc-wait-in-claim" in head, head
    assert "pc-wait-crossed" not in head, head
    assert "1 of 1 stored wait(s)" in warn, warn
    assert _stored_ids(resp) == ["pc-wait-in-claim"], _stored_ids(resp)


def test_the_stored_waits_are_measured_after_the_aspirations_lock_is_released(monkeypatch):
    """Each stored wait runs live and uncached, up to 120 s for a command wait. Run inside
    `file_locks.locked(live_path)`, a not-due release with N waits held every world aspiration
    write for up to N x 120 s. The waits are measured once the write is done and the lock is
    released; the warning still reaches the caller."""
    import predicate as predicate_mod
    real_evaluate = predicate_mod.evaluate
    seen = []
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), preconditions=[PASSING_WAIT])
        lock_file = world / "aspirations.lock"

        def evaluate_and_look(p, *a, **k):
            seen.append(lock_file.exists())
            return real_evaluate(p, *a, **k)

        monkeypatch.setattr(predicate_mod, "evaluate", evaluate_and_look)
        with DaemonFixture(world, agent="alpha") as df:
            # control: the lock file is the one the write path holds
            code, resp = _release(df.port, kind="not-due")
    assert code == 200, resp
    assert seen, "the stored wait was not measured"
    assert seen == [False] * len(seen), "a stored wait ran while the aspirations lock was held"
    assert _wait_warning(resp) is not None and "pc-wait-passed" in _wait_warning(resp)
