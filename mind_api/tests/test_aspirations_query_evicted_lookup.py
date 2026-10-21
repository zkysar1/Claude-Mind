""" — a recordless goal id must never be an ambiguous empty.

THE DEFECT. `aspirations-query.sh --goal-field id <id>` returned `[]` for a
goal whose record had left the live stores — either EVICTED (the id survives
only as a bare string in the owning aspiration's `archived_census.evicted_ids`)
or re-homed by a WHOLE-ASPIRATION ARCHIVAL (the record moves to
`aspirations-archive.jsonl`). The empty was byte-identical to the answer for a
goal that never existed, and was read that way: three duplicate investigations
and a false silent-record-loss escalation (g-115-6818), a hypothesis that
would have resolved CONFIRMED against the wrong denominator (zeta, cc-02,
2026-09-29), and a worker Body burned ~8 tool calls on a 409 whose remedy
pointed at the AGENT queue file for a WORLD-queue id (g-335-1743, Gap A).

READ THE MUTATION CONTRACT BEFORE ADDING ANYTHING HERE.

Two separate blind lanes are pinned, and each needs its own positive control:

  * EVICTION-blind: an implementation that scans only the live stores returns
    `[]` for every evicted id — byte-for-byte the behaviour this change
    removes. `test_evicted_id_returns_a_tombstone_row` is the load-bearing
    assertion for that lane: a census-blind implementation fails it.
  * ARCHIVE-blind: an implementation that never reads
    `aspirations-archive.jsonl` returns `[]` for a record that simply moved
    with its aspiration. `test_archived_record_comes_back_stamped` is its
    load-bearing assertion; a census-only fix (no archive leg) fails it.

The negative controls matter as much as the positives:

  * `test_unknown_id_still_returns_empty` — an id nobody ever minted must NOT
    gain a disposition. Overclaiming `evicted` turns a benign gap into
    fabricated provenance; 1,294 measured interior gaps are unattributed.
  * `test_legacy_counts_only_census_is_not_enumerable` — an aspiration whose
    census is `by_status` counts only (no `evicted_ids`) is structurally
    unenumerable (guard-4093): the zero against it is UNREACHABLE, not
    empty, and must not be answered as either.
  * `test_non_id_filters_do_not_consult_the_tombstones` — guard-1562: the
    tombstone gate fires ONLY on the id-lookup empty. A status sweep that
    returned a tombstone row would mix a recordless id into a live population;
    a title sweep that returned an archived record would make "LIVE only" a
    lie for non-id filters.

Run: STORAGE_BACKEND=local python -m pytest \
    mind_api/tests/test_aspirations_query_evicted_lookup.py -q
"""
from __future__ import annotations

import json

import pytest

from mind_api.src import peer_queue_read as pqr
from mind_api.src.endpoints import aspirations_query as query_ep

ASP_LIVE = "asp-evq"
ASP_LEGACY = "asp-legacy"
ASP_ARCH = "asp-arch"

GOAL_LIVE = "g-evq-001"
GOAL_EVICTED_COMPLETED = "g-evq-002"
GOAL_EVICTED_SKIPPED = "g-evq-003"
GOAL_LEGACY = "g-legacy-001"
GOAL_ARCHIVED = "g-arch-001"
GOAL_NEVER = "g-zzz-999"

LIVE_ASP = {
    "id": ASP_LIVE, "title": "eviction regression", "status": "active",
    "goals": [
        {"id": GOAL_LIVE, "title": "live target goal", "status": "pending",
         "category": "framework"},
    ],
    # Post-cutover census: id-set per status. g-evq-002/003 have NO record in
    # any store — exactly the phantom signature.
    "archived_census": {
        "by_status": {"completed": 2, "skipped": 1},
        "evicted_ids": {"completed": [GOAL_EVICTED_COMPLETED],
                        "skipped": [GOAL_EVICTED_SKIPPED]},
    },
}
# Pre-cutover census: counts only, no id set. Structurally unenumerable —
# g-legacy-001 cannot be resolved against it by any implementation.
LEGACY_ASP = {
    "id": ASP_LEGACY, "title": "legacy census", "status": "active",
    "goals": [],
    "archived_census": {"by_status": {"completed": 5}},
}
ARCHIVED_ASP = {
    "id": ASP_ARCH, "title": "archived aspiration", "status": "completed",
    "goals": [
        {"id": GOAL_ARCHIVED, "title": "archived target goal",
         "status": "completed", "category": "framework",
         "description": "moved here with the aspiration"},
    ],
}


class _Paths:
    def __init__(self, world, agent):
        self.world = world
        self.agent = agent


class _Ctx:
    def __init__(self, world, agent, query=None):
        self.paths = _Paths(world, agent)
        self.query = query or {}
        self.headers = {"x-mind-agent": "zeta"}


def _seed(base, records):
    base.mkdir(parents=True, exist_ok=True)
    (base / "aspirations.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return base


@pytest.fixture
def world(tmp_path):
    """Live stores: one evicting aspiration + one legacy-census aspiration.
    Archive store: one completed aspiration that re-homed its record."""
    w = _seed(tmp_path / "world", [LIVE_ASP, LEGACY_ASP])
    (w / "aspirations-archive.jsonl").write_text(
        json.dumps(ARCHIVED_ASP) + "\n", encoding="utf-8")
    return w


def _rows(resp):
    assert isinstance(resp.body, bytes), resp
    return json.loads(resp.body.decode("utf-8")), resp.status


def _id_query(ctx, goal_id, full=False):
    ctx.query = {"goal_field_name": "id", "goal_field_value": goal_id}
    if full:
        ctx.query["full"] = "true"
    return query_ep.query(ctx)


@pytest.fixture(autouse=True)
def _clean_verdict_cache():
    pqr.reset_cache()
    yield
    pqr.reset_cache()


# --- the eviction lane (load-bearing) ---------------------------------------

def test_evicted_id_returns_a_tombstone_row(world):
    """THE LOAD-BEARING ASSERTION. A census-blind implementation answers this
    with `[]` — the exact ambiguity the change removes — and fails here.

    The tombstone carries the ONLY status fact the census holds: it says a
    goal went terminal, never WHEN. No record fields leak in, so the row is a
    small explicit shape, not a fake record."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_EVICTED_COMPLETED))
    assert status == 200, rows
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["disposition"] == "evicted", row
    assert row["goal_id"] == GOAL_EVICTED_COMPLETED, row
    assert row["asp_id"] == ASP_LIVE, row
    assert row["terminal_status"] == "completed", row
    assert row["source"] == "world:archived_census", row
    assert row["census"] == "archived_census.evicted_ids", row
    # A tombstone is NOT a record: no title, no status field, no timestamp.
    assert "title" not in row and "status" not in row, row
    assert "completed_at" not in row and "last_modified" not in row, row


def test_evicted_id_other_status_bucket(world):
    """The census is per-status; the `skipped` bucket must resolve too, with
    its own status (the sweep consumers need the status class, not just
    terminal-ness)."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_EVICTED_SKIPPED))
    assert status == 200 and len(rows) == 1, rows
    assert rows[0]["disposition"] == "evicted", rows
    assert rows[0]["terminal_status"] == "skipped", rows


def test_evicted_id_full_mode_is_the_same_tombstone(world):
    """`--full` is the mode a cross-agent probe actually uses; it must not
    change the tombstone shape (there is no record to expand)."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_EVICTED_COMPLETED, full=True))
    assert status == 200, rows
    assert rows[0]["disposition"] == "evicted", rows
    assert rows[0]["terminal_status"] == "completed", rows


# --- the archive lane (load-bearing) ----------------------------------------

def test_archived_record_comes_back_stamped(world):
    """Whole-aspiration archival re-homes the RECORD (unlike per-goal
    eviction). The zeta-cc02 2026-09-29 case: a closed aspiration whose
    members the live query answered [] for. A census-only fix (no archive
    leg) answers [] and fails here."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_ARCHIVED))
    assert status == 200, rows
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["disposition"] == "archived", row
    assert row["goal_id"] == GOAL_ARCHIVED, row
    assert row["asp_id"] == ASP_ARCH, row
    assert row["source"] == "world", row
    assert row["status"] == "completed", row
    assert row["title"] == "archived target goal", row


def test_archived_record_full_mode_carries_the_raw_record(world):
    """In full mode the row is the raw record — the description the
    duplication gate reads — plus the disposition stamp."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_ARCHIVED, full=True))
    assert status == 200, rows
    row = rows[0]
    assert row["disposition"] == "archived", row
    assert row["id"] == GOAL_ARCHIVED, row
    assert row["description"] == "moved here with the aspiration", row
    assert row["asp_id"] == ASP_ARCH and row["source"] == "world", row


# --- the negative controls ---------------------------------------------------

def test_unknown_id_still_returns_empty(world):
    """An id nobody ever minted must stay `[]` — the honest `unknown`.
    Overclaiming `evicted` here would turn a benign gap into fabricated
    provenance (the 1,294 unattributed interior gaps)."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_NEVER))
    assert status == 200, rows
    assert rows == [], rows


def test_legacy_counts_only_census_is_not_enumerable(world):
    """guard-4093: a `by_status`-only census cannot enumerate, so a zero
    against it is UNREACHABLE, not empty and not evicted. Answering `evicted`
    here would be exactly the over-claim the goal's scope note forbids
    (1,294 measured interior gaps remain unattributed)."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_LEGACY))
    assert status == 200, rows
    assert rows == [], rows


def test_live_id_hit_is_unchanged_and_unstamped(world):
    """Positive control, opposite direction: a live hit takes the hit path —
    the six-key projection, no `disposition` key at all. The tombstone gate
    must not touch rows that come back from the live scan."""
    ctx = _Ctx(world, None)
    rows, status = _rows(_id_query(ctx, GOAL_LIVE))
    assert status == 200, rows
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["goal_id"] == GOAL_LIVE, row
    assert row["status"] == "pending", row
    assert "disposition" not in row, row
    assert set(row) == {"goal_id", "asp_id", "source", "title", "status",
                        "category"}, row


def test_non_id_filters_do_not_consult_the_tombstones(world):
    """guard-1562 — enumerate what would NEWLY fire. The tombstone gate
    guards `identity_lookup and not results`; a status sweep must not return
    a recordless id as a row (it would mix a recordless id into a live
    population), and a title sweep must not surface an archived record (the
    non-id filters stay LIVE only)."""
    ctx = _Ctx(world, None)
    # status sweep: the live completed set is empty (g-evq-001 is pending);
    # the evicted COMPLETED id must NOT appear.
    ctx.query = {"goal_status": "completed"}
    rows, status = _rows(query_ep.query(ctx))
    assert status == 200, rows
    assert rows == [], rows
    # title sweep: the archived goal's title is unfindable by design.
    ctx.query = {"title_contains": "archived target"}
    rows, status = _rows(query_ep.query(ctx))
    assert status == 200, rows
    assert rows == [], rows
    # a title sweep that matches a live goal: ordinary row, no disposition.
    ctx.query = {"title_contains": "live target"}
    rows, status = _rows(query_ep.query(ctx))
    assert status == 200 and len(rows) == 1, rows
    assert "disposition" not in rows[0], rows


# --- Gap A: the unverified-agent caveat must not swallow a verified answer --

def _own(monkeypatch, owned, provenance="live-claims"):
    monkeypatch.setattr(pqr, "_owned_now",
                        lambda: (frozenset(owned), provenance))


def _name(monkeypatch, name):
    monkeypatch.setattr(pqr, "agent_name_for", lambda _p: name)


def test_unowned_box_world_evicted_id_is_a_tombstone_not_a_409(
        monkeypatch, world):
    """THE  REPRODUCTION. A worker Body owns zero agent dirs, so
    the unverified-agent condition held while the WORLD leg was authoritative
    — the worker got 409 `agent_queue_unverified_empty` whose remedy pointed
    at the AGENT queue file, for a world-queue id. A found record or
    tombstone is a VERIFIED answer and must run before the 409."""
    agent = _seed(world.parent / "agents" / "zeta",
                  [{"id": "asp-100", "title": "A",
                    "goals": [{"id": "g-001-109", "title": "peer",
                               "status": "pending", "category": "framework"}]}])
    _own(monkeypatch, set())
    _name(monkeypatch, "zeta")
    ctx = _Ctx(world, agent)
    resp = _id_query(ctx, GOAL_EVICTED_COMPLETED)
    body = resp.body.decode("utf-8")
    assert resp.status == 200, body
    rows = json.loads(body)
    assert rows[0]["disposition"] == "evicted", rows
    assert "agent_queue_unverified_empty" not in body


def test_409_names_the_full_store_resolver(monkeypatch, world):
    """Gap A, the refusal that DOES still fire (id in no store, no
    tombstone, unowned agent leg): its text must name `goal-resolve.py`, the
    full-store resolver, instead of leaving the reader pointing only at the
    agent queue file for an id that file cannot hold."""
    agent = _seed(world.parent / "agents" / "zeta",
                  [{"id": "asp-100", "title": "A",
                    "goals": [{"id": "g-001-109", "title": "peer",
                               "status": "pending", "category": "framework"}]}])
    _own(monkeypatch, set())
    _name(monkeypatch, "zeta")
    ctx = _Ctx(world, agent)
    resp = _id_query(ctx, GOAL_NEVER)
    body = resp.body.decode("utf-8")
    assert resp.status == 409, body
    assert "agent_queue_unverified_empty" in body, body
    assert "goal-resolve.py" in body, body
    assert "never existed" in body, body


def test_owned_queue_unknown_id_still_returns_empty(monkeypatch, world):
    """The gate must not change the ordinary empty either: owned leg, id in
    no store and no tombstone — the honest `[]` stands (the 409 is the
    unowned-leg case, pinned in test_409_names_the_full_store_resolver)."""
    agent = _seed(world.parent / "agents" / "zeta",
                  [{"id": "asp-100", "title": "A",
                    "goals": [{"id": "g-001-109", "title": "peer",
                               "status": "pending", "category": "framework"}]}])
    _own(monkeypatch, {"zeta"})
    _name(monkeypatch, "zeta")
    ctx = _Ctx(world, agent)
    resp = _id_query(ctx, GOAL_NEVER)
    assert resp.status == 200, resp.body.decode("utf-8")
    assert json.loads(resp.body.decode("utf-8")) == []
