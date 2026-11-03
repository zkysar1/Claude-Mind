""" — an id lookup lists a live copy before a superseded one.

THE DEFECT. A goal re-homed under its SAME id (the rehome-goal write, groom
move-on-touch) is in the store twice: the live copy in its new aspiration and a
`superseded` stub (outcome_note "REHOMED ...") in the old one. The old aspiration
comes first in file order, so `aspirations-query.sh --goal-field id <id>` listed
the stub first and every reader that took rows[0] read a dead record. Seven
readers did; 32 of 32 re-homed goals sorted the stub ahead of the live copy.

MUTATION CONTRACT. The fixture puts the stub's aspiration BEFORE the live
copy's, exactly as production does. Were it the other way round, the lookup
would return the live copy first with no change at all and the three
`*_live_copy_first` tests would pass vacuously;
`test_fixture_reproduces_the_production_order` pins that precondition. Against
the endpoint WITHOUT the sort the three `*_live_copy_first` tests fail and every
control below still passes — that split is what shows the sort is what the
tests measure.

The controls matter as much as the positives:

  * both copies are still returned, the stub unchanged and unmarked — a counting
    or enumerating reader sees what it saw before;
  * rows that tie on "superseded or not" keep file order (a stable partition);
  * a lone row, and every sweep (status/title), is untouched — guard-1562: only
    a multi-row identity lookup can change.

Run: STORAGE_BACKEND=local python -m pytest \
    mind_api/tests/test_aspirations_query_live_first.py -q
"""
from __future__ import annotations

import json

import pytest

from mind_api.src.endpoints import aspirations_query as query_ep

ASP_OLD = "asp-lf-old"
ASP_NEW = "asp-lf-new"

REHOMED = "g-lf-001"            # stub in ASP_OLD, live copy in ASP_NEW
SINGLE = "g-lf-002"             # one row, nothing to reorder
TWO_LIVE = "g-lf-003"           # a live copy in each aspiration
TWO_DEAD = "g-lf-005"           # a superseded copy in each aspiration
LIVE_ALREADY_FIRST = "g-lf-006"  # live in ASP_OLD, stub in ASP_NEW

STUB_NOTE = ("REHOMED 2026-10-25T00:00:00: the live copy is g-lf-001 in "
             "asp-lf-new (move-on-touch).")

OLD_ASP = {
    "id": ASP_OLD, "title": "old home", "status": "active",
    "goals": [
        {"id": REHOMED, "title": "moved goal", "status": "superseded",
         "category": "framework", "rehomed_to": ASP_NEW,
         "superseded_by_goal": REHOMED, "outcome_note": STUB_NOTE},
        {"id": SINGLE, "title": "lone goal", "status": "pending",
         "category": "framework"},
        {"id": TWO_LIVE, "title": "twin live goal", "status": "pending",
         "category": "framework"},
        {"id": TWO_DEAD, "title": "twin dead goal", "status": "superseded",
         "category": "framework"},
        {"id": LIVE_ALREADY_FIRST, "title": "live first goal",
         "status": "pending", "category": "framework"},
    ],
}
NEW_ASP = {
    "id": ASP_NEW, "title": "new home", "status": "active",
    "goals": [
        {"id": REHOMED, "title": "moved goal", "status": "in-progress",
         "category": "framework", "claimed_by": "alpha",
         "rehomed_from": ASP_OLD},
        {"id": TWO_LIVE, "title": "twin live goal", "status": "pending",
         "category": "framework"},
        {"id": TWO_DEAD, "title": "twin dead goal", "status": "superseded",
         "category": "framework"},
        {"id": LIVE_ALREADY_FIRST, "title": "live first goal",
         "status": "superseded", "category": "framework"},
    ],
}

PROJECTION_KEYS = {"goal_id", "asp_id", "source", "title", "status", "category"}


class _Paths:
    def __init__(self, world, agent):
        self.world = world
        self.agent = agent


class _Ctx:
    def __init__(self, world, agent, query=None):
        self.paths = _Paths(world, agent)
        self.query = query or {}
        self.headers = {"x-mind-agent": "zeta"}


@pytest.fixture
def world(tmp_path):
    base = tmp_path / "world"
    base.mkdir(parents=True, exist_ok=True)
    (base / "aspirations.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in (OLD_ASP, NEW_ASP)),
        encoding="utf-8")
    return base


def _rows(resp):
    assert isinstance(resp.body, bytes), resp
    return json.loads(resp.body.decode("utf-8")), resp.status


def _id_query(world, goal_id, field="id", full=False):
    ctx = _Ctx(world, None)
    ctx.query = {"goal_field_name": field, "goal_field_value": goal_id}
    if full:
        ctx.query["full"] = "true"
    return _rows(query_ep.query(ctx))


def _order(rows):
    return [(r["asp_id"], r["status"]) for r in rows]


# --- the precondition --------------------------------------------------------

def test_fixture_reproduces_the_production_order(world):
    """The stub's aspiration is EARLIER in the file than the live copy's — the
    production shape. Without this the load-bearing tests pass against the
    unfixed endpoint as well."""
    lines = (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()
    asp_ids = [json.loads(line)["id"] for line in lines]
    assert asp_ids.index(ASP_OLD) < asp_ids.index(ASP_NEW), asp_ids


# --- the fix (load-bearing) --------------------------------------------------

def test_rehomed_goal_lists_the_live_copy_first_full(world):
    """THE LOAD-BEARING ASSERTION (). rows[0] of a re-homed goal is
    the live copy; the stub follows, returned unchanged and unmarked."""
    rows, status = _id_query(world, REHOMED, full=True)
    assert status == 200, rows
    assert _order(rows) == [(ASP_NEW, "in-progress"), (ASP_OLD, "superseded")], rows
    assert rows[0]["claimed_by"] == "alpha", rows[0]
    assert rows[1]["outcome_note"] == STUB_NOTE, rows[1]
    assert rows[1]["rehomed_to"] == ASP_NEW, rows[1]
    assert all("disposition" not in r for r in rows), rows


def test_rehomed_goal_lists_the_live_copy_first_projection(world):
    """The default six-key projection orders the same way and keeps its shape."""
    rows, status = _id_query(world, REHOMED)
    assert status == 200, rows
    assert _order(rows) == [(ASP_NEW, "in-progress"), (ASP_OLD, "superseded")], rows
    assert all(set(r) == PROJECTION_KEYS for r in rows), rows


def test_goal_id_alias_lists_the_live_copy_first(world):
    """`goal_id` is aliased to `id` before matching, so it is an identity lookup
    too — a caller keyed on the projection's own name gets the same order."""
    rows, status = _id_query(world, REHOMED, field="goal_id", full=True)
    assert status == 200, rows
    assert _order(rows) == [(ASP_NEW, "in-progress"), (ASP_OLD, "superseded")], rows


# --- the controls ------------------------------------------------------------

def test_two_live_copies_keep_file_order(world):
    """Equal on the sort key: the partition is stable, so it never reorders two
    live copies of one id (the rb-100415 duplicate shape stays as it was)."""
    rows, status = _id_query(world, TWO_LIVE)
    assert status == 200, rows
    assert _order(rows) == [(ASP_OLD, "pending"), (ASP_NEW, "pending")], rows


def test_two_superseded_copies_keep_file_order(world):
    rows, status = _id_query(world, TWO_DEAD)
    assert status == 200, rows
    assert _order(rows) == [(ASP_OLD, "superseded"), (ASP_NEW, "superseded")], rows


def test_live_copy_already_first_stays_first(world):
    rows, status = _id_query(world, LIVE_ALREADY_FIRST)
    assert status == 200, rows
    assert _order(rows) == [(ASP_OLD, "pending"), (ASP_NEW, "superseded")], rows


def test_lone_row_is_untouched(world):
    rows, status = _id_query(world, SINGLE)
    assert status == 200, rows
    assert rows == [{"goal_id": SINGLE, "asp_id": ASP_OLD, "source": "world",
                     "title": "lone goal", "status": "pending",
                     "category": "framework"}], rows


def test_sweeps_keep_file_order(world):
    """guard-1562 — the reorder is scoped to an identity lookup. A status sweep
    and a title sweep list the stub (old aspiration) before the live copy (new
    aspiration), exactly as file order does."""
    ctx = _Ctx(world, None)
    ctx.query = {"goal_status": "superseded,in-progress"}
    rows, status = _rows(query_ep.query(ctx))
    assert status == 200, rows
    moved = [r for r in rows if r["goal_id"] == REHOMED]
    assert _order(moved) == [(ASP_OLD, "superseded"), (ASP_NEW, "in-progress")], rows

    ctx.query = {"title_contains": "moved goal"}
    rows, status = _rows(query_ep.query(ctx))
    assert status == 200, rows
    assert _order(rows) == [(ASP_OLD, "superseded"), (ASP_NEW, "in-progress")], rows
