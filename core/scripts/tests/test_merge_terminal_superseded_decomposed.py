#!/usr/bin/env python3
"""coordination_merge._TERMINAL_STATUSES must hold superseded and decomposed
(g-353-13731).

THE GAP: before this fix, _TERMINAL_STATUSES was ("completed", "skipped",
"expired") while the SSOT (aspirations.TERMINAL_GOAL_STATUSES) also holds
"decomposed" and "superseded". A stale peer copy of a stub (same alloc_nonce,
open status) with a LATER last_modified reverted the stub to candidate in
merge_aspirations; with an EARLIER stamp the stub held (last write wins).
The same scenario with the live status completed or skipped held at any stamp.
With decomposed it reverted like superseded.

MEASURED (2026-12-13, g-353-13722 review note 8; re-measured at HEAD 8c2c34e8a5):
the four REHOMED pairs g-115-16832, g-115-16857, g-115-17019, g-115-16914
(asp-115 stub + asp-378 copy, same nonce, all superseded). Row S1b of the
reproduction script is the gap: a stale open copy with a LATER stamp reverts
the superseded stub to candidate.

THE FIX: add "decomposed" and "superseded" to _TERMINAL_STATUSES. This test
pins the behavior the fix produces: a stale later-stamped open copy LOSES to
superseded and decomposed; a reopen stamp newer than the terminal stamp still
WINS (a real reopen must not be blocked); merge stays commutative and
replay-stable.
"""

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from coordination_merge import merge_aspirations  # noqa: E402


def blob(*recs):
    return ("".join(json.dumps(r, ensure_ascii=True) + "\n" for r in recs)).encode()


def parse(raw):
    return [json.loads(line) for line in raw.decode().splitlines() if line.strip()]


def _stub(status, nonce="nonce-1", created="2026-12-13T10:00:00", title="g", lm=None):
    """A stub goal record with the given status."""
    g = {
        "id": "g-stub",
        "title": title,
        "status": status,
        "alloc_nonce": nonce,
        "created_at": created,
        "last_modified": lm or "2026-12-13T10:00:00",
    }
    return {"id": "asp-115", "title": "t", "status": "active", "goals": [g]}


def _peer_open(nonce="nonce-1", created="2026-12-13T10:00:00", title="g", lm=None):
    """A peer copy with open status and possibly a different stamp."""
    g = {
        "id": "g-stub",
        "title": title,
        "status": "pending",
        "alloc_nonce": nonce,
        "created_at": created,
        "last_modified": lm or "2026-12-13T10:00:00",
    }
    return {"id": "asp-378", "title": "t", "status": "active", "goals": [g]}


# --- axis 1: the gap — stale later-stamped open copy must NOT revert ---------

@pytest.mark.parametrize("terminal_status", ["superseded", "decomposed"])
def test_stale_later_stamped_open_copy_loses_to_terminal(terminal_status):
    """The reproduction row S1b: a stale open copy with a LATER last_modified
    must NOT revert the stub. Before the fix, superseded and decomposed were
    not in _TERMINAL_STATUSES, so the open copy's status won.

    The scenario: A holds the live stub (asp-115, terminal status) AND the
    rehome copies (asp-378). B is a partner that has NOT synced the rehome —
    it holds only the ORIGINAL stub in asp-115, still open, with a LATER
    last_modified (it touched the goal after the rehome). The merge must keep
    the stub terminal."""
    stub_goal = {
        "id": "g-stub",
        "title": "g",
        "status": terminal_status,
        "alloc_nonce": "nonce-1",
        "created_at": "2026-12-13T10:00:00",
        "last_modified": "2026-12-13T10:00:00",
    }
    copy_goal = {
        "id": "g-stub",
        "title": "g",
        "status": "pending",
        "alloc_nonce": "nonce-1",
        "created_at": "2026-12-13T10:00:00",
        "last_modified": "2026-12-13T10:00:00",
    }
    stale_goal = {
        "id": "g-stub",
        "title": "g",
        "status": "pending",
        "alloc_nonce": "nonce-1",
        "created_at": "2026-12-13T10:00:00",
        "last_modified": "2026-12-13T11:00:00",  # LATER than the stub
    }

    A = blob(
        {"id": "asp-115", "title": "t", "status": "active", "goals": [stub_goal]},
        {"id": "asp-378", "title": "t", "status": "active", "goals": [copy_goal]},
    )
    B = blob(
        {"id": "asp-115", "title": "t", "status": "active", "goals": [stale_goal]},
    )

    out = parse(merge_aspirations(A, B))
    # The stub in asp-115 must stay terminal, not revert to pending
    asp115 = [r for r in out if r["id"] == "asp-115"][0]
    goal = asp115["goals"][0]
    assert goal["status"] == terminal_status, (
        f"stale later-stamped open copy reverted {terminal_status} to "
        f"{goal['status']}; the fix must keep terminal statuses dominant"
    )


@pytest.mark.parametrize("terminal_status", ["completed", "skipped", "expired"])
def test_stale_later_stamped_open_copy_loses_to_terminal_already_holding(terminal_status):
    """Control: the three statuses that were already in the tuple still hold."""
    stub_goal = {
        "id": "g-stub", "title": "g", "status": terminal_status,
        "alloc_nonce": "nonce-1", "created_at": "2026-12-13T10:00:00",
        "last_modified": "2026-12-13T10:00:00",
    }
    stale_goal = {
        "id": "g-stub", "title": "g", "status": "pending",
        "alloc_nonce": "nonce-1", "created_at": "2026-12-13T10:00:00",
        "last_modified": "2026-12-13T11:00:00",
    }
    A = blob({"id": "asp-115", "title": "t", "status": "active", "goals": [stub_goal]})
    B = blob({"id": "asp-115", "title": "t", "status": "active", "goals": [stale_goal]})

    out = parse(merge_aspirations(A, B))
    goal = [r for r in out if r["id"] == "asp-115"][0]["goals"][0]
    assert goal["status"] == terminal_status


# --- axis 2: the control — a real reopen with a newer stamp still wins -------

@pytest.mark.parametrize("terminal_status", ["superseded", "decomposed", "completed"])
def test_reopen_with_newer_stamp_still_wins(terminal_status):
    """A reopen stamp newer than the terminal stamp must still reopen the goal.
    The fix must not block a real reopen (g-115-15270).

    The scenario: A holds a stub that was reopened (status=pending, with a
    reopened_at stamp). B is a partner that has NOT synced the reopen — it
    still holds the stub in its terminal status (superseded/decomposed/completed),
    with an EARLIER last_modified. The merge must let the reopen win."""
    # A holds the reopened stub: pending, with a recent reopen stamp
    reopened_goal = {
        "id": "g-stub",
        "title": "g",
        "status": "pending",  # reopened
        "alloc_nonce": "nonce-1",
        "created_at": "2026-12-13T10:00:00",
        "last_modified": "2026-12-13T12:00:00",  # the reopen stamp
        "reopened_at": "2026-12-13T12:00:00",
    }
    A = blob({"id": "asp-115", "title": "t", "status": "active", "goals": [reopened_goal]})

    # B is a partner that has NOT synced the reopen — still holds the terminal
    stale_goal = {
        "id": "g-stub",
        "title": "g",
        "status": terminal_status,  # still terminal on the partner
        "alloc_nonce": "nonce-1",
        "created_at": "2026-12-13T10:00:00",
        "last_modified": "2026-12-13T10:00:00",  # earlier than the reopen
    }
    B = blob({"id": "asp-115", "title": "t", "status": "active", "goals": [stale_goal]})

    out = parse(merge_aspirations(A, B))
    goal = [r for r in out if r["id"] == "asp-115"][0]["goals"][0]
    # The reopen stamp (on A) is newer than B's terminal stamp, so A's status
    # (pending, the reopened one) should win. The merge must not revert to terminal.
    assert goal["status"] == "pending", (
        f"real reopen with newer stamp was blocked; status reverted to "
        f"{goal['status']}"
    )


# --- axis 3: commutativity and replay-stability ------------------------------

@pytest.mark.parametrize("terminal_status", ["superseded", "decomposed"])
def test_merge_is_commutative_and_replay_stable(terminal_status):
    """The merge must stay commutative (merge(a,b) == merge(b,a)) and
    replay-stable (merge(result, peer) == result)."""
    stub = _stub(terminal_status, lm="2026-12-13T10:00:00")
    peer = _peer_open(lm="2026-12-13T11:00:00")

    ab = merge_aspirations(blob(stub), blob(peer))
    ba = merge_aspirations(blob(peer), blob(stub))
    assert ab == ba, "merge is not commutative on the terminal+open pair"

    replay = merge_aspirations(ab, blob(peer))
    assert replay == ab, (
        "replay-stability broken: re-merging the peer into the converged "
        "result changed it"
    )


# --- axis 4: the parity pin (structural, not behavioral) ---------------------

def test_terminal_statuses_tuple_matches_ssot():
    """The tuple must equal the SSOT. This is the structural pin that the
    parity test (test_terminal_goal_states_parity.py) also enforces."""
    from coordination_merge import _TERMINAL_STATUSES
    from aspirations import TERMINAL_GOAL_STATUSES

    assert set(_TERMINAL_STATUSES) == TERMINAL_GOAL_STATUSES, (
        f"_TERMINAL_STATUSES {_TERMINAL_STATUSES} drifted from SSOT "
        f"{TERMINAL_GOAL_STATUSES}"
    )