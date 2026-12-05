""" — a by-id goal read walks a changed store instead of re-parsing it.

An id lookup used to parse the whole queue file into the daemon's cache to
answer about one record. `JsonlCache.find_child()` walks a cold or changed file
one goal at a time; every miss still reads the full lists.

Pinned here:
  * the walk answers byte for byte what the full read answers, for each record
    shape and both projections;
  * a hit does not parse a store whole (positive control: a miss does);
  * a current cache entry is used as it is, and a line the walk cannot follow
    is left to the full read;
  * `_narrow_line` agrees with `json.loads`.

Run: STORAGE_BACKEND=local python -m pytest \
    mind_api/tests/test_aspirations_query_by_id_walk.py -q
"""
from __future__ import annotations

import json

import pytest

from mind_api.src import jsonl_cache as jc_mod
from mind_api.src import peer_queue_read as pqr
from mind_api.src.endpoints import aspirations_query as query_ep

# A few goals this long push each store past SMALL_FILE_BYTES, where the cache
# (and so the walk) takes over from the plain read.
PAD = "x" * 6000
TRICKY = 'braces } ] , \\ " and "goals": [ inside a string'

ONE_OFF = {"id": "g-walk-001", "title": TRICKY, "status": "pending",
           "category": "framework", "description": PAD}
RECURRING = {"id": "g-walk-002", "title": "recurring", "status": "pending",
             "recurring": True, "interval_hours": 2, "category": "framework",
             "description": PAD}
BLOCKED = {"id": "g-walk-003", "title": "blocked with a defer",
           "status": "blocked", "defer_reason": "precondition_unmet: gate",
           "blocked_by": ["g-walk-001"], "category": "framework"}
STUB = {"id": "g-walk-004", "title": "old home", "status": "superseded",
        "category": "framework"}
# Names g-walk-001 in a field that is not its id.
MENTION = {"id": "g-walk-006", "title": "mentions", "status": "pending",
           "category": "framework", "origin": "g-walk-001"}
LIVE = {"id": "g-walk-004", "title": "new home", "status": "pending",
        "category": "framework"}
AGENT_GOAL = {"id": "g-walk-005", "title": "agent queue", "status": "pending",
              "category": "framework", "description": PAD * 2}

WORLD = [
    {"id": "asp-walk-a", "title": "a", "goals": [ONE_OFF, RECURRING, BLOCKED],
     "archived_census": {"by_status": {"completed": 1},
                         "evicted_ids": {"completed": ["g-walk-900"]}}},
    {"id": "asp-walk-b", "title": "b", "goals": [STUB, MENTION]},
    {"id": "asp-walk-c", "title": "c", "goals": [LIVE]},
]
AGENT = [{"id": "asp-walk-agent", "title": "own", "goals": [AGENT_GOAL]}]
ARCHIVE = [{"id": "asp-walk-old", "title": "old", "goals": [
    {"id": "g-walk-901", "title": "moved with its aspiration",
     "status": "completed", "category": "framework"}]}]


class _Paths:
    def __init__(self, world, agent):
        self.world = world
        self.agent = agent


class _Ctx:
    def __init__(self, stores, query):
        self.paths = _Paths(*stores)
        self.query = query
        self.headers = {"x-mind-agent": "zeta"}


def _seed(base, records):
    base.mkdir(parents=True, exist_ok=True)
    path = base / "aspirations.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records),
                    encoding="utf-8")
    assert path.stat().st_size >= jc_mod.SMALL_FILE_BYTES
    return base


@pytest.fixture
def stores(tmp_path):
    world = _seed(tmp_path / "world", WORLD)
    (world / "aspirations-archive.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in ARCHIVE), encoding="utf-8")
    return world, _seed(tmp_path / "agent", AGENT)


@pytest.fixture(autouse=True)
def _cold_caches():
    jc_mod.cache().clear()
    pqr.reset_cache()
    yield
    jc_mod.cache().clear()
    pqr.reset_cache()


def _answer(stores, goal_id, full=False, **extra):
    query = {"goal_field_name": "id", "goal_field_value": goal_id, **extra}
    if full:
        query["full"] = "true"
    resp = query_ep.query(_Ctx(stores, query))
    return resp.status, resp.body


def _full_read_answer(monkeypatch, stores, goal_id, full=False, **extra):
    """The answer with the walk switched off, i.e. from the full cached lists."""
    jc_mod.cache().clear()
    with monkeypatch.context() as m:
        m.setattr(jc_mod.JsonlCache, "find_child", lambda self, *a: None)
        answer = _answer(stores, goal_id, full, **extra)
    jc_mod.cache().clear()
    return answer


def _spy_whole_reads(monkeypatch):
    seen = []
    real = jc_mod.JsonlCache._read_uncached

    def spy(path):
        seen.append(path)
        return real(path)

    monkeypatch.setattr(jc_mod.JsonlCache, "_read_uncached", staticmethod(spy))
    return seen


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("goal_id", [
    "g-walk-001", "g-walk-002", "g-walk-003", "g-walk-004", "g-walk-005",
    "g-walk-900", "g-walk-901", "g-walk-999",   # evicted, archived, unknown
])
def test_walk_answers_what_the_full_read_answers(monkeypatch, stores, goal_id, full):
    expected = _full_read_answer(monkeypatch, stores, goal_id, full)
    assert _answer(stores, goal_id, full) == expected


def test_rehomed_goal_still_lists_the_live_copy_first(stores):
    _, body = _answer(stores, "g-walk-004", full=True)
    assert [r["asp_id"] for r in json.loads(body)] == ["asp-walk-c", "asp-walk-b"]


@pytest.mark.parametrize("extra", [
    {"goal_status": "completed"},   # id found, filtered out: the miss path
    {"goal_status": "pending"},
])
def test_extra_filters_match_the_full_read(monkeypatch, stores, extra):
    expected = _full_read_answer(monkeypatch, stores, "g-walk-001", **extra)
    assert _answer(stores, "g-walk-001", **extra) == expected


@pytest.mark.parametrize("goal_id", ["g-walk-001", "g-walk-005"])
def test_a_hit_does_not_parse_a_store_whole(monkeypatch, stores, goal_id):
    whole = _spy_whole_reads(monkeypatch)
    status, body = _answer(stores, goal_id, full=True)
    assert status == 200 and [r["id"] for r in json.loads(body)] == [goal_id]
    assert whole == []
    # Positive control: a miss reads the stores whole, so the spy can see it.
    _answer(stores, "g-walk-999")
    assert whole


def test_a_current_cache_entry_is_used_without_walking(monkeypatch, stores):
    for base in stores:
        jc_mod.cache().get(base / "aspirations.jsonl")

    def no_walk(*args):
        raise AssertionError("walked a file the cache already holds")

    monkeypatch.setattr(jc_mod, "_walk_for_child", no_walk)
    _, body = _answer(stores, "g-walk-002", full=True)
    assert json.loads(body)[0]["title"] == "recurring"


def test_a_changed_record_is_not_answered_from_the_stale_cache(stores):
    # A CHANGED record, not a new one: a new id would miss in the stale lists and
    # be re-read by the miss fallback, which hides a stale answer.
    jc_mod.cache().get(stores[0] / "aspirations.jsonl")
    retitled = {**WORLD[0], "goals": [ONE_OFF, {**RECURRING, "title": "retitled"}, BLOCKED]}
    _seed(stores[0], [retitled, *WORLD[1:]])
    _, body = _answer(stores, "g-walk-002", full=True)
    assert [r["title"] for r in json.loads(body)] == ["retitled"]


def test_a_line_the_walk_cannot_follow_goes_to_the_full_read(monkeypatch, stores):
    world = stores[0] / "aspirations.jsonl"
    with world.open("a", encoding="utf-8") as f:
        f.write('{"id": "asp-bad", "goals": [{"id": "g-walk-001"},]}\n')
    assert jc_mod.cache().find_child(world, "goals", "g-walk-001") is None
    expected = _full_read_answer(monkeypatch, stores, "g-walk-001", full=True)
    assert _answer(stores, "g-walk-001", full=True) == expected
    assert [r["asp_id"] for r in json.loads(expected[1])] == ["asp-walk-a"]


def test_an_id_json_would_escape_is_not_walked(stores):
    world = stores[0] / "aspirations.jsonl"
    assert jc_mod.cache().find_child(world, "goals", 'g-"quoted') is None


def _expected_narrow(line):
    record = json.loads(line)
    hits = [g for g in record["goals"] if g.get("id") == "g-1"]
    return {**record, "goals": hits} if hits else None


@pytest.mark.parametrize("line", [
    json.dumps({"id": "asp-x", "goals": [{"id": "g-1", "t": TRICKY}, {"id": "g-2"}],
                "z": {"goals": [{"id": "g-1"}]}}),
    '{"goals":[{"id":"g-1","n":[[1],{"a":"b"}]}],"id":"asp-y"}',
    '  { "id" : "asp-z" , "goals" : [ { "id" : "g-1" } , { "id" : "g-1" , "v" : 2 } ] }  \n',
    '{"id": "asp-two", "goals": [{"id": "g-1"}], "goals": [{"id": "g-2"}]}',
    '{"id": "asp-none", "goals": []}',
    '{"id": "asp-dup", "id": "asp-dup2", "goals": [{"id": "g-1"}]}',
])
def test_narrow_line_agrees_with_json_loads(line):
    assert jc_mod._narrow_line(line, "goals", "g-1") == _expected_narrow(line)


@pytest.mark.parametrize("line", [
    '{"id": "a", "goals": [{"id": "g-1"},]}',
    '{"id": "a", "goals": [{"id": "g-1"}],}',
    '{"id": "a", "goals": [{"id": "g-1"}]} x',
    '{"id": "a", "goals": [{"id": "g-1"}]',
    '{"id": "a", "goals": [{"id": "g-1"} {"id": "g-2"}]}',
    '{id: "a", "goals": []}',
])
def test_narrow_line_rejects_what_json_loads_rejects(line):
    with pytest.raises(ValueError):
        json.loads(line)
    with pytest.raises(ValueError):
        jc_mod._narrow_line(line, "goals", "g-1")


@pytest.mark.parametrize("line", [
    '[{"id": "g-1"}]',
    '{"id": "a", "goals": {"id": "g-1"}}',
])
def test_narrow_line_leaves_an_unexpected_shape_to_the_full_read(line):
    with pytest.raises(ValueError):
        jc_mod._narrow_line(line, "goals", "g-1")
