"""The composite layout's fast path: cached split/join, equal to the slow path byte for byte ().

Pure-Python: no backend, no daemon, no network. The slow path is the reference: every comparison computes it
with OWNCLOUD_COMPOSITE_CACHE_MB=0, so the reference neither reads nor fills a cache.

Coverage:
  1. split and join equal the slow path exactly (head, segments and manifest in order, joined bytes) on fixed
     fixtures, cold and warm, and on seeded random stores walked through edits (a goal edit, an append that
     makes a tail, a removal, a re-sort, a shell edit, an aspiration added or dropped), with plan_write and
     plan_refresh compared against the cache-off result at every step
  2. every refusal and every integrity failure raises the slow path's own exception and message, including a
     stale segment whose manifest md5 the warm cache already knows
  3. poisoned cache entries (a line key mapped to another version's parts; a segment's entries replaced while
     its body object is kept) are caught by the round trip and the joined md5, never returned
  4. the caches are used: a one-goal edit parses one line, a join's lines are remembered for the next split,
     and a refresh from the file this process just wrote hashes no segment body
  5. a body is trusted by identity only: an equal copy, another md5 or a stale body is hashed and compared
  6. a zero or negative budget turns the fast path off; an unreadable value reads as the default; a tiny budget
     evicts and stays correct, and the cost counters equal what the caches hold
  7. a caller mutating a returned Split cannot reach the cache; concurrent callers agree with the slow path
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _owncloud_composite as c  # noqa: E402

SPAN = c.SEGMENT_SPAN


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.delenv(c.CACHE_ENV, raising=False)
    c.clear_caches()
    yield
    c.clear_caches()


def _dump(rec) -> str:
    return json.dumps(rec, ensure_ascii=True)


def _legacy(records) -> bytes:
    return "".join(_dump(r) + "\n" for r in records).encode("ascii")


def _goal(asp, n, **extra):
    g = {"id": "g-%s-%d" % (asp, n), "title": "goal %d of %s" % (n, asp), "status": "pending", "description": "x" * 120}
    g.update(extra)
    return g


def _aspiration(asp, numbers, **extra):
    goals = sorted((_goal(asp, n) for n in numbers), key=lambda g: g["id"])  # plain string order
    rec = {"id": "asp-%s" % asp, "title": "aspiration %s" % asp, "status": "active", "goals": goals}
    rec.update(extra)
    return rec


def _fixture():
    numbers = list(range(1, 261)) + [1000]  # straddles a range edge; string order differs from numeric order
    odd = _aspiration("2", [1, 2, 3])
    odd["goals"][0]["title"] = "naïve — 漢字 \U0001F600"
    return [_aspiration("1", numbers), odd, {"id": "asp-3", "title": "no goals key"},
            {"id": "asp-4", "title": "empty goals", "goals": []}]


def _multi_bucket():
    """Six aspirations of 759 goals each: four segments per aspiration, so an edit leaves three unchanged."""
    return [_aspiration(str(a), range(1, 760)) for a in range(6)]


def _tailed():
    recs = _fixture()
    recs[0]["goals"] += [_goal("1", 11940), _goal("1", 11939)]  # appended after the last merge: a tail
    return recs


def _numeric_order():
    recs = _fixture()
    recs[0]["goals"].sort(key=lambda g: int(g["id"].rsplit("-", 1)[1]))
    return recs


class _CacheOff:
    """The reference: the fast path off, so nothing is read from or written to a cache."""

    def __enter__(self):
        self.old = os.environ.get(c.CACHE_ENV)
        os.environ[c.CACHE_ENV] = "0"

    def __exit__(self, *exc):
        if self.old is None:
            os.environ.pop(c.CACHE_ENV, None)
        else:
            os.environ[c.CACHE_ENV] = self.old


def _slow(fn, *args):
    with _CacheOff():
        return fn(*args)


def _outcome(fn, *args):
    try:
        return ("ok", fn(*args))
    except c.CompositeError as exc:
        return (type(exc).__name__, str(exc))


def _shape(s):
    """A Split with ORDER kept: dict equality ignores order, and the manifest order is the head's bytes."""
    return (s.head, list(s.segments.items()), list(s.manifest.items()))


def _comparable(outcome):
    return ("ok", _shape(outcome[1])) if outcome[0] == "ok" else outcome


def _plan(p):
    return (p.head, list(p.segments.items()))


def _refresh(r):
    return (list(r.fetch.items()), list(r.reuse.items()))


def _caches_empty():
    return not c._LINES and not c._SEGMENTS and not c._CARRIED


# --- 1. equal to the slow path ---------------------------------------------------------------------------------

FIXTURES = {
    "base": lambda: _legacy(_fixture()),
    "empty": lambda: b"",
    "multi-bucket": lambda: _legacy(_multi_bucket()),
    "tailed": lambda: _legacy(_tailed()),
    "numeric-order": lambda: _legacy(_numeric_order()),
    "records-without-goals": lambda: _legacy([{"id": "a"}, {"x": [1, 2.5, None, True], "y": {"z": " "}}]),
}


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_split_and_join_equal_the_slow_path_cold_and_warm(name):
    raw = FIXTURES[name]()
    want = _slow(c.split, raw)
    assert _caches_empty()
    for _ in range(2):  # cold, then warm
        assert c._split_fast(raw, SPAN) is not None  # the fast path, not the fallback, answers
        assert _shape(c.split(raw)) == _shape(want)
    assert c.join(want.head, want.segments) == raw == _slow(c.join, want.head, want.segments)


_TEXTS = ["plain", 'quote " and \\ backslash', "tab\tnew\nline", "naïve — 漢字 \U0001F600", "  ", "", "y" * 300]


def _value(rng):
    return rng.choice([0, -7, 2 ** 40, 0.1, 1e-7, 1.5e300, True, False, None, rng.choice(_TEXTS),
                       [1, "two", {"three": 3.0}], {"nested": {"deep": [None, 0.25]}}])


def _new_goal(rng, suffix, used):
    while True:
        if rng.random() < 0.9:
            gid = "g-%s-%d" % (suffix, rng.randint(1, 1300))  # numbered: spreads over six ranges of 250
        else:
            gid = "idea-%s-%s" % (suffix, rng.choice("abcdefgh"))  # no numeric tail: the "x" segment
        if gid not in used:
            used.add(gid)
            return {"id": gid, "title": rng.choice(_TEXTS), "status": rng.choice(["pending", "completed"]),
                    "v": _value(rng)}


def _order(rng, goals):
    goals = sorted(goals, key=lambda g: g["id"])
    how = rng.choice(["sorted", "sorted", "tail", "shuffled", "reversed"])
    if how == "tail" and len(goals) > 1:
        k = rng.randint(1, min(4, len(goals) - 1))
        head, tail = goals[:-k], goals[-k:]
        rng.shuffle(tail)
        return head + tail
    if how == "shuffled":
        rng.shuffle(goals)
    elif how == "reversed":
        goals.reverse()
    return goals


def _new_aspiration(rng, taken):
    while True:
        n = rng.randint(1, 999)
        if "asp-%d" % n not in taken:
            break
    used = set()
    goals = [_new_goal(rng, str(n), used) for _ in range(rng.randint(0, 30))]
    return {"id": "asp-%d" % n, "title": rng.choice(_TEXTS), "v": _value(rng), "goals": _order(rng, goals)}


def _random_store(rng):
    recs = []
    for k in range(rng.randint(1, 5)):
        if rng.random() < 0.15:
            recs.append({"id": "note-%d" % k, "v": _value(rng)})  # a record without goals
        else:
            recs.append(_new_aspiration(rng, {r["id"] for r in recs}))
    return recs


def _edit(rng, recs):
    recs = json.loads(json.dumps(recs))
    asps = [r for r in recs if "goals" in r]
    what = rng.choice(["status", "append", "remove", "merge", "shell", "new-asp", "drop"])
    if what == "new-asp" or not asps:
        recs.insert(rng.randint(0, len(recs)), _new_aspiration(rng, {r["id"] for r in recs}))
        return recs
    if what == "drop" and len(recs) > 1:
        recs.pop(rng.randrange(len(recs)))
        return recs
    asp = rng.choice(asps)
    goals = asp["goals"]
    if what == "status" and goals:
        g = rng.choice(goals)
        g["status"] = "completed" if g["status"] == "pending" else "pending"
    elif what == "append":
        goals.append(_new_goal(rng, asp["id"].split("-", 1)[1], {g["id"] for g in goals}))
    elif what == "remove" and goals:
        goals.pop(rng.randrange(len(goals)))
    elif what == "merge":
        goals.sort(key=lambda g: g["id"])
    else:
        asp["title"] = rng.choice(_TEXTS) + str(rng.random())
    return recs


@pytest.mark.parametrize("seed", range(8))
def test_seeded_random_stores_walked_through_edits_match_the_slow_path(seed):
    rng = random.Random(seed)
    recs = _random_store(rng)
    prev_raw = prev_head = None
    for step in range(12):
        raw = _legacy(recs)
        want = _slow(_outcome, c.split, raw)
        assert want[0] == "ok", (step, want)
        assert _comparable(_outcome(c.split, raw)) == _comparable(want), step
        s = want[1]
        assert c.join(s.head, s.segments) == raw, step
        assert _plan(c.plan_write(prev_head, raw)) == _plan(_slow(c.plan_write, prev_head, raw)), step
        if prev_raw is not None:
            assert _refresh(c.plan_refresh(prev_raw, s.head)) == _refresh(_slow(c.plan_refresh, prev_raw, s.head)), step
        prev_raw, prev_head = raw, s.head
        recs = _edit(rng, recs)


# --- 2. refusals and integrity failures are the slow path's own ------------------------------------------------

def _dup_goal():
    recs = _fixture()
    recs[1]["goals"].append(dict(recs[1]["goals"][0]))
    return _legacy(recs)


def _null_goals():
    recs = _fixture()
    recs[3]["goals"] = None
    return _legacy(recs)


def _goal_without_id():
    recs = _fixture()
    del recs[1]["goals"][0]["id"]
    return _legacy(recs)


REFUSED = {
    "no-newline": lambda: _legacy(_fixture())[:-1],
    "blank-line": lambda: _legacy(_fixture()) + b"\n",
    "not-json": lambda: b"not json\n",
    "not-object": lambda: b"[1, 2]\n",
    "dup-goal": _dup_goal,
    "null-goals": _null_goals,
    "goal-without-id": _goal_without_id,
    "unsafe-aspiration-id": lambda: _legacy([{"id": "asp/1", "goals": []}]),
    "dup-aspiration": lambda: _legacy([{"id": "asp-1", "goals": []}, {"id": "asp-1", "goals": []}]),
    "compact-json": lambda: "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in _fixture()).encode("ascii"),
    "unescaped-non-ascii": lambda: "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in _fixture()).encode("utf-8"),
    "not-utf8": lambda: b'{"id": "\xff"}\n',
    "already-a-head": lambda: _slow(c.split, _legacy(_fixture())).head,
}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_every_refusal_raises_the_slow_path_s_own_error(name):
    raw = REFUSED[name]()
    want = _slow(_outcome, c.split, raw)
    assert want[0] == "NotSplittable", want
    assert c._split_fast(raw, SPAN) is None
    assert _outcome(c.split, raw) == want
    c.split(_legacy(_fixture()))  # a warm cache changes nothing
    assert _outcome(c.split, raw) == want


def _with_doc(head, edit):
    doc = json.loads(head)
    edit(doc)
    return (_dump(doc) + "\n").encode("ascii")


def _integrity_cases():
    raw = _legacy(_fixture())
    s = _slow(c.split, raw)
    stale = dict(s.segments)
    stale["asp-2/0"] = _slow(c.split, _legacy([_aspiration("2", [1, 2])])).segments["asp-2/0"]
    return raw, {
        "missing-segment": (s.head, {k: v for k, v in s.segments.items() if k != "asp-2/0"}),
        "stale-segment": (s.head, stale),
        "joined-md5": (_with_doc(s.head, lambda d: d.update(joined_md5="0" * 32)), s.segments),
        "not-a-head": (raw, s.segments),
        "tails-not-an-object": (_with_doc(s.head, lambda d: d.update(tails=[])), s.segments),
        "tail-of-an-absent-aspiration": (_with_doc(s.head, lambda d: d.update(tails={"asp-9": ["g-9-1"]})), s.segments),
        "tail-names-an-absent-goal": (_with_doc(s.head, lambda d: d.update(tails={"asp-2": ["g-2-99"]})), s.segments),
        "md5-not-a-string": (_with_doc(s.head, lambda d: d["segments"]["asp-2/0"].update(md5=["x"])), s.segments),
    }


@pytest.mark.parametrize("name", sorted(_integrity_cases()[1]))
def test_every_integrity_failure_raises_the_slow_path_s_own_error_even_with_a_warm_cache(name):
    raw, cases = _integrity_cases()
    head, segments = cases[name]
    want = _slow(_outcome, c.join, head, segments)
    assert want[0] == "IntegrityError", want
    c.split(raw)  # warm: _SEGMENTS knows every genuine body, and the md5 the stale case's manifest names
    assert c._join_fast(head, segments) is None
    assert _outcome(c.join, head, segments) == want


# --- 3. a poisoned cache is caught, never returned -------------------------------------------------------------

def test_a_line_key_poisoned_with_another_version_s_parts_is_caught_by_the_round_trip():
    recs = _fixture()
    raw = _legacy(recs)
    want = _slow(c.split, raw)
    recs[0]["goals"][5]["status"] = "completed"
    other = _legacy(recs)
    c.split(raw)
    c.split(other)
    line, other_line = raw.split(b"\n")[0], other.split(b"\n")[0]
    assert line != other_line
    c._LINES[(hashlib.md5(line).hexdigest(), SPAN)] = c._LINES[(hashlib.md5(other_line).hexdigest(), SPAN)]
    assert c._split_fast(raw, SPAN) is None
    assert _shape(c.split(raw)) == _shape(want)


def test_segment_entries_poisoned_under_a_known_body_are_caught_by_the_joined_md5():
    raw = _legacy(_fixture())
    s = c.split(raw)
    md5 = s.manifest["asp-2/0"]["md5"]
    entries, body, cost = c._SEGMENTS[md5]
    assert body is s.segments["asp-2/0"] and c._known_md5(body, md5)  # the digest check is skipped for it
    c._SEGMENTS[md5] = (entries[:-1], body, cost)  # one goal dropped from the entries, the body kept
    assert c._join_fast(s.head, s.segments) is None
    assert c.join(s.head, s.segments) == raw


# --- 4. the caches are used ------------------------------------------------------------------------------------

def _count_parses(monkeypatch):
    calls = []
    real = c._parse_line
    monkeypatch.setattr(c, "_parse_line", lambda bline, span: calls.append(len(bline)) or real(bline, span))
    return calls


def test_a_one_goal_edit_parses_only_its_own_line(monkeypatch):
    recs = _multi_bucket()
    c.split(_legacy(recs))
    calls = _count_parses(monkeypatch)
    recs[3]["goals"][7]["status"] = "completed"
    edited = _legacy(recs)
    assert _shape(c.split(edited)) == _shape(_slow(c.split, edited))
    assert len(calls) == 1


def test_a_join_remembers_its_lines_so_the_next_split_parses_none(monkeypatch):
    raw = _legacy(_multi_bucket())
    s = _slow(c.split, raw)  # a peer's write: nothing about it is cached here
    assert c.join(s.head, s.segments) == raw
    calls = _count_parses(monkeypatch)
    assert _shape(c.split(raw)) == _shape(s)
    assert calls == []


def test_a_refresh_from_the_file_this_process_just_wrote_hashes_no_segment_body(monkeypatch):
    recs = _multi_bucket()
    first = c.plan_write(None, _legacy(recs))
    recs[3]["goals"][7]["status"] = "completed"  # one of asp-3's four segments changes; three do not
    edited = _legacy(recs)
    plan = c.plan_write(first.head, edited)
    assert len(plan.segments) == 1
    sizes = []
    real = c._md5
    monkeypatch.setattr(c, "_md5", lambda data: sizes.append(len(data)) or real(data))
    r = c.plan_refresh(edited, plan.head)
    assert r.fetch == {} and len(r.reuse) == len(json.loads(plan.head)["segments"])
    assert sizes == [len(edited)]  # the local file's own digest (the carried lookup) and nothing else


def test_an_unchanged_segment_is_one_object_across_versions_of_its_line():
    recs = _multi_bucket()
    s1 = c.split(_legacy(recs))
    recs[3]["goals"][7]["status"] = "completed"
    s2 = c.split(_legacy(recs))
    changed = [k for k in s1.segments if s1.segments[k] != s2.segments[k]]
    assert len(changed) == 1 and changed[0].startswith("asp-3/")
    siblings = [k for k in s1.segments if k.startswith("asp-3/") and k not in changed]
    assert len(siblings) == 3  # cut again from the edited line, yet the very objects the first cut made
    assert all(s2.segments[k] is s1.segments[k] for k in s1.segments if k not in changed)


def test_a_value_equal_to_the_in_process_sentinel_is_still_reproduced():
    recs = _fixture()
    recs[0]["note"] = c._SENTINEL  # serializes exactly as the stand-in for the goals does
    raw = _legacy(recs)
    assert c._SENTINEL_JSON.encode("ascii") in raw
    assert c._split_fast(raw, SPAN) is None  # refused by the fast path, so the slow path answers
    s = c.split(raw)
    assert _shape(s) == _shape(_slow(c.split, raw)) and c.join(s.head, s.segments) == raw


# --- 5. a body is trusted by identity only ---------------------------------------------------------------------

def test_a_digest_is_skipped_only_for_the_very_object_it_was_taken_from(monkeypatch):
    s = c.split(_legacy(_fixture()))
    key, body = next(iter(s.segments.items()))
    md5 = s.manifest[key]["md5"]
    assert c._known_md5(body, md5)
    assert not c._known_md5(bytes(bytearray(body)), md5)  # equal bytes, another object: hashed as before
    assert not c._known_md5(body, "0" * 32)
    assert not c._known_md5(body, ["not", "a", "string"])
    monkeypatch.setenv(c.CACHE_ENV, "0")
    assert not c._known_md5(body, md5)


def test_a_stale_local_segment_is_fetched_even_though_the_cache_knows_the_head_s_md5():
    recs = _fixture()
    head = c.plan_write(None, _legacy(recs)).head  # warm: every body of that file is known by identity
    recs[1]["goals"][0]["title"] = "locally edited"
    local = _legacy(recs)
    r = c.plan_refresh(local, head)
    assert list(r.fetch) == ["asp-2/0"] and len(r.reuse) == 3
    assert _refresh(r) == _refresh(_slow(c.plan_refresh, local, head))


# --- 6. the budget ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["0", "-5", " 0 "])
def test_a_zero_or_negative_budget_turns_the_fast_path_off(monkeypatch, value):
    monkeypatch.setenv(c.CACHE_ENV, value)
    raw = _legacy(_fixture())
    assert c._cache_budget() == 0
    assert c._split_fast(raw, SPAN) is None
    s = c.split(raw)
    assert c._join_fast(s.head, s.segments) is None
    assert c.join(s.head, s.segments) == raw
    assert _refresh(c.plan_refresh(raw, s.head))[0] == []
    assert _caches_empty()


@pytest.mark.parametrize("value, mb", [("", c.CACHE_DEFAULT_MB), ("abc", c.CACHE_DEFAULT_MB), ("64", 64), ("0.5", 0.5)])
def test_the_budget_reads_the_env_and_an_unreadable_value_is_the_default(monkeypatch, value, mb):
    monkeypatch.setenv(c.CACHE_ENV, value)
    assert c._cache_budget() == int(mb * 1024 * 1024)


def test_a_tiny_budget_evicts_and_stays_correct_and_the_counters_equal_the_contents(monkeypatch):
    monkeypatch.setenv(c.CACHE_ENV, "0.05")  # about 52 KB: below one aspiration's parts
    recs = _multi_bucket()
    raw = _legacy(recs)
    want = _slow(c.split, raw)
    for _ in range(2):
        assert _shape(c.split(raw)) == _shape(want)
    recs[0]["goals"][0]["status"] = "completed"
    edited = _legacy(recs)
    assert _shape(c.split(edited)) == _shape(_slow(c.split, edited))
    assert c.join(want.head, want.segments) == raw
    assert len(c._LINES) == 1  # every entry is over the budget, so only the newest is kept
    assert c._cache_cost["lines"] == sum(p.cost for p in c._LINES.values())
    assert c._cache_cost["segments"] == sum(v[-1] for v in c._SEGMENTS.values())
    assert c._cache_cost["segments"] <= max(c._segments_budget(), max(v[-1] for v in c._SEGMENTS.values()))


def test_the_counters_equal_the_contents_at_the_default_budget_and_clear_caches_zeroes_them():
    recs = _multi_bucket()
    c.split(_legacy(recs))
    recs[1]["goals"][1]["status"] = "completed"
    s = c.split(_legacy(recs))
    c.join(s.head, s.segments)
    assert c._cache_cost["lines"] == sum(p.cost for p in c._LINES.values()) > 0
    assert c._cache_cost["segments"] == sum(v[-1] for v in c._SEGMENTS.values()) > 0
    c.clear_caches()
    assert _caches_empty() and c._cache_cost == {"lines": 0, "segments": 0}


# --- 7. isolation ----------------------------------------------------------------------------------------------

def test_a_caller_mutating_a_returned_split_cannot_reach_the_cache():
    raw = _legacy(_fixture())
    want = _shape(_slow(c.split, raw))
    s = c.split(raw)
    s.segments.clear()
    for meta in s.manifest.values():
        meta["md5"] = "0" * 32
    assert _shape(c.split(raw)) == want
    r = c.plan_refresh(raw, want[0])
    assert r.fetch == {} and len(r.reuse) == len(want[1])


def test_concurrent_splits_and_joins_agree_with_the_slow_path():
    stores = [_legacy(_random_store(random.Random(seed))) for seed in range(4)]
    wants = [_shape(_slow(c.split, raw)) for raw in stores]
    errors = []

    def work(i):
        try:
            for _ in range(5):
                raw = stores[i % 4]
                s = c.split(raw)
                assert _shape(s) == wants[i % 4]
                assert c.join(s.head, s.segments) == raw
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(repr(exc))

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
