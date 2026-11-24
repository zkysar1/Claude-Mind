""": the goal-duplication gate's whole-file reads are memoized by
content, and every answer stays what the per-call reads returned.

The gate runs before the store lock on every filing. Offline against a copy of
the live world it spent about 5 s of CPU per filing, almost all of it parsing
the same files again: the 3.3 MB tree index (about 2 s), the 42.7 MB queue
twice (about 1 s) and 41 MB of board channel (about 0.5 s). Those reads are now
kept under the md5 of the bytes they parsed, and the queue also per line, since
every write anywhere in the fleet rewrites it whole but changes one line.

What is pinned here, hermetically (tmp worlds only, never the live world):
  * the memoized readers return exactly what the pre-change reads returned, on
    edge bytes (CRLF, lone CR, BOM, Unicode whitespace, non-JSON and non-object
    lines, invalid UTF-8 at the start, in the middle and past the 8 KiB text
    decode chunk) and on seeded random bytes;
  * a changed file is a miss, and a changed queue parses only its changed lines;
  * what a caller gets back cannot change what the next filing reads.
The REFERENCE functions below are the pre-change loops, copied verbatim, so a
drift in either direction shows up as a difference.
"""
from __future__ import annotations

import json
import os
import random
import sys
import types
from pathlib import Path

import pytest
import yaml

_HERE = Path(__file__).resolve().parent
_SCRIPTS = _HERE.parent
for _p in (str(_SCRIPTS), str(_SCRIPTS / "gates")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _board_paths  # noqa: E402
import goal_duplication as gd  # noqa: E402


# --- the pre-change reads, verbatim -----------------------------------------

def _ref_stream(path):
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except Exception:
                continue


def _ref_recurring_goal_ids(world_dir):
    ids = set()
    paths = []
    if world_dir is not None:
        paths.append(world_dir / "aspirations.jsonl")
    try:
        env_root = os.environ.get("MIND_AGENTS_ROOT", "").strip()
        agents_root = Path(env_root) if env_root else gd._agents_root()
        if agents_root.is_dir():
            for agent_dir in sorted(agents_root.iterdir()):
                if agent_dir.is_dir():
                    paths.append(agent_dir / "aspirations.jsonl")
    except Exception:
        pass
    for jp in paths:
        try:
            if not jp.exists():
                continue
            with open(jp, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        asp = json.loads(line)
                    except Exception:
                        continue
                    for g in asp.get("goals", []) or []:
                        if isinstance(g, dict) and g.get("recurring") is True:
                            gid = g.get("id")
                            if gid:
                                ids.add(gid)
        except Exception:
            continue
    return ids


def _ref_iter_pending(jsonl_path, proposed_id, statuses=None):
    if not jsonl_path.exists():
        return
    try:
        with open(jsonl_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    asp = json.loads(line)
                except Exception:
                    continue
                asp_id = asp.get("id") or ""
                for g in asp.get("goals", []) or []:
                    if not isinstance(g, dict):
                        continue
                    if statuses is not None and g.get("status") not in statuses:
                        continue
                    if proposed_id and g.get("id") == proposed_id:
                        continue
                    yield (asp_id, g)
    except Exception:
        return


def _ref_scan_affects_tags(records, type_filter, required_tag, self_agent, cutoff):
    expected = set()
    try:
        for rec in records:
            if type_filter and rec.get("type") != type_filter:
                continue
            ts = rec.get("timestamp") or rec.get("posted_at") or rec.get("created")
            if ts:
                rec_time = gd.parse_naive_iso(ts)
                if rec_time is not None and rec_time < cutoff:
                    continue
            if rec.get("author") == self_agent:
                continue
            tags = rec.get("tags") or []
            if required_tag and required_tag not in tags:
                continue
            for t in tags:
                if isinstance(t, str) and t.startswith("affects:"):
                    path = t.split(":", 1)[1]
                    if path:
                        expected.add(path.lower())
    except Exception:
        return set()
    return expected


def _drain(iterable):
    """Every item an iterable yields, and the exception it stopped on."""
    items = []
    try:
        for x in iterable:
            items.append(x)
    except Exception as e:  # the stop is part of the answer
        return items, type(e).__name__
    return items, None


# --- the queue reader --------------------------------------------------------

_JSONL_CASES = {
    "lf": b'{"a": 1}\n{"b": 2}\n',
    "crlf": b'{"a": 1}\r\n{"b": 2}\r\n',
    "lone_cr": b'{"a": 1}\r{"b": 2}\r',
    "mixed_newlines": b'{"a": 1}\r\n\r{"b": 2}\n\n{"c": 3}',
    "bom": b'\xef\xbb\xbf{"a": 1}\n{"b": 2}\n',
    "blank_and_space_lines": b'\n   \n\t\n{"a": 1}\n  {"b": 2}  \n',
    "unicode_whitespace": ' {"a": 1}\n　{"b": 2} \n\x85{"c": 3}\x1c\n\x0c{"d": 4}\x0b\n'.encode(),
    "garbage_lines": b'not json\n{"a": 1}\n{broken\n',
    "non_object_lines": b'1\n"x"\n[1, 2]\nnull\nfalse\n0\n""\n{"a": 1}\n',
    "line_separator_inside_a_string": '{"a": "x y\u0085z"}\n'.encode(),
    "duplicate_lines": b'{"a": 1}\n{"a": 1}\n',
    "empty": b"",
    "bad_utf8_first_line": b'\xff{"a": 1}\n{"b": 2}\n',
    "bad_utf8_truncated_sequence": b'{"a": 1}\n\xe2\x82\n{"b": 2}\n',
    "bad_utf8_past_first_decode_chunk": b'{"a": 1}\n' * 2000 + b'\xff\n{"b": 2}\n',
}


@pytest.mark.parametrize("case", sorted(_JSONL_CASES))
def test_jsonl_objects_reads_what_the_text_mode_loop_read(tmp_path, case):
    p = tmp_path / "q.jsonl"
    p.write_bytes(_JSONL_CASES[case])
    want = _drain(_ref_stream(p))
    assert _drain(gd._jsonl_objects(p)) == want
    assert _drain(gd._jsonl_objects(p)) == want  # and again, from the memo


def test_jsonl_objects_seeded_random_bytes(tmp_path):
    rng = random.Random(13964)
    atoms = [b'{"a": 1}', b'{"t": "\xc3\xa9\xe2\x80\x94"}', b"[1]", b"null", b"0", b"x", b"{",
             b" ", b"\t", b"\r", b"\r\n", b"\n", b"\x0c", b"\x1c", b"\xc2\x85", b"\xc2\xa0",
             b"\xe2\x80\xa8", b"\xef\xbb\xbf"]
    bad = [b"\xff", b"\xe2\x82", b"\xc0\xaf", b"\xed\xa0\x80"]
    for i in range(300):
        parts = [rng.choice(atoms) for _ in range(rng.randrange(1, 60))]
        if i % 5 == 0:
            parts.insert(rng.randrange(len(parts) + 1), rng.choice(bad))
        if i % 7 == 0:
            parts = [b'{"pad": "' + b"p" * 9000 + b'"}\n'] + parts
        p = tmp_path / ("r%d.jsonl" % i)
        p.write_bytes(b"".join(parts))
        assert _drain(gd._jsonl_objects(p)) == _drain(_ref_stream(p)), i


def test_changed_queue_is_a_miss_and_parses_only_changed_lines(tmp_path, monkeypatch):
    p = tmp_path / "aspirations.jsonl"
    lines = [json.dumps({"id": "asp-%d" % i, "goals": [{"id": "g-%d-01" % i, "title": "t%d" % i}]})
             for i in range(5)]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    calls = []

    def counting_loads(s, *a, **k):
        calls.append(s)
        return json.loads(s, *a, **k)

    monkeypatch.setattr(gd, "json", types.SimpleNamespace(loads=counting_loads))
    first = gd._jsonl_objects(p)
    assert len(calls) == 5
    assert gd._jsonl_objects(p) is first  # same bytes: a hit, nothing parsed
    assert len(calls) == 5

    lines[2] = json.dumps({"id": "asp-2", "goals": [{"id": "g-2-01", "title": "changed"}]})
    p.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")  # CRLF too: same lines
    calls.clear()
    second = gd._jsonl_objects(p)
    assert calls == [lines[2]]
    assert list(second) == list(_ref_stream(p))
    assert second[2]["goals"][0]["title"] == "changed"


def test_recurring_and_pending_reads_match_the_pre_change_loops(tmp_path, monkeypatch):
    world = tmp_path
    agents = tmp_path / "agents"  # hermetic: the scan also reads every agent queue
    for name, body in (
            ("bravo", b'{"id": "asp-9", "goals": [{"id": "g-9-01", "recurring": true}]}\n'),
            ("charlie", b'{"id": "asp-8", "goals": [{"id": "g-8-01", "recurring": true}]}\n\xff\n'),
            ("delta", None)):
        (agents / name).mkdir(parents=True)
        if body is not None:
            (agents / name / "aspirations.jsonl").write_bytes(body)
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(agents))
    rows = [
        {"id": "asp-1", "goals": [
            {"id": "g-1-01", "status": "pending", "recurring": True, "title": "a"},
            {"id": "g-1-02", "status": "completed", "recurring": "yes", "title": "b"},
            "not a goal",
            {"id": "g-1-03", "status": "in-progress", "title": "c"}]},
        {"id": "asp-2", "goals": None},
        {"id": "asp-3", "goals": [{"id": "g-3-01", "status": "blocked", "recurring": True}]},
    ]
    body = "\n".join(json.dumps(r) for r in rows) + "\n{torn\n\n"
    jp = world / "aspirations.jsonl"
    jp.write_text(body, encoding="utf-8")
    for _ in range(2):  # miss, then hit
        # charlie's queue is not UTF-8, so the text-mode read raised on its
        # first chunk and the scan skipped that whole file: g-8-01 is absent.
        assert gd._recurring_goal_ids(world) == _ref_recurring_goal_ids(world) == {
            "g-1-01", "g-3-01", "g-9-01"}
        for statuses in (None, ("pending", "in-progress"), ("completed",)):
            for proposed in ("", "g-1-03"):
                assert (list(gd._iter_pending_goals_from_jsonl(jp, proposed, statuses=statuses))
                        == list(_ref_iter_pending(jp, proposed, statuses=statuses)))
    # A non-object line stops both reads where it stands, as the loop always did.
    jp.write_text(json.dumps(rows[0]) + "\n7\n" + json.dumps(rows[2]) + "\n", encoding="utf-8")
    # g-1-01 was collected before the bad line stopped the file; asp-3 never was.
    assert gd._recurring_goal_ids(world) == _ref_recurring_goal_ids(world) == {"g-1-01", "g-9-01"}
    assert (list(gd._iter_pending_goals_from_jsonl(jp, "", statuses=None))
            == list(_ref_iter_pending(jp, "", statuses=None)))


def test_a_caller_cannot_change_what_the_next_filing_reads(tmp_path):
    jp = tmp_path / "aspirations.jsonl"
    jp.write_text(json.dumps({"id": "asp-1", "goals": [{"id": "g-1-01", "status": "pending",
                                                        "title": "kept"}]}) + "\n", encoding="utf-8")
    for _asp, g in gd._iter_pending_goals_from_jsonl(jp, "", statuses=None):
        g["title"] = "MUTATED"
        g["added"] = True
    again = list(gd._iter_pending_goals_from_jsonl(jp, "", statuses=None))
    assert again == [("asp-1", {"id": "g-1-01", "status": "pending", "title": "kept"})]


# --- the tree index ----------------------------------------------------------

def _write_tree(world, nodes):
    d = world / "knowledge" / "tree"
    d.mkdir(parents=True, exist_ok=True)
    (d / "_tree.yaml").write_text(yaml.safe_dump({"nodes": nodes}), encoding="utf-8")


def test_saturated_nodes_parse_once_per_content_and_return_fresh_lists(tmp_path, monkeypatch):
    _write_tree(tmp_path, {"n1": {"file": "n1.md", "saturated_topics": ["cognitive load", " "]},
                           "n2": {"file": "n2.md"}})
    parsed = []
    real = gd._yaml_safe_load

    def counting(stream):
        parsed.append(1)
        return real(stream)

    monkeypatch.setattr(gd, "_yaml_safe_load", counting)
    first = gd._load_saturated_nodes(tmp_path)
    assert first == [("n1", "n1.md", ["cognitive load"])] and len(parsed) == 1
    first[0][2].append("poison")
    assert gd._load_saturated_nodes(tmp_path) == [("n1", "n1.md", ["cognitive load"])]
    assert len(parsed) == 1  # same bytes: a hit

    _write_tree(tmp_path, {"n1": {"file": "n1.md", "saturated_topics": "audit cadence"}})
    assert gd._load_saturated_nodes(tmp_path) == [("n1", "n1.md", ["audit cadence"])]
    assert len(parsed) == 2  # changed bytes: a miss

    (tmp_path / "knowledge" / "tree" / "_tree.yaml").write_bytes(b"nodes: [\xff")
    assert gd._load_saturated_nodes(tmp_path) == []  # corrupt bytes still fail open


# --- the board ---------------------------------------------------------------

def _board_fuzz_bytes(rng, big):
    recs = [{"id": "c1", "type": "review-request", "author": "bravo", "tags": ["affects:core/x.py"]},
            {"id": "c2", "type": "status", "author": "alpha", "tags": []},
            {"id": "c3", "type": "review-request", "author": "alpha", "text": "— é"},
            {"id": "c4", "type": ["review-request"]}, {"id": "c5"}]
    atoms = [json.dumps(r).encode() for r in recs] + [
        b"[1]", b"7", b"null", b"{", b"x", b" ", b"\r", b"\r\n", b"\n", b"\x0b", b"\x0c",
        b"\x1c", b"\x1e", b"\xc2\x85", b"\xc2\xa0", b"\xe2\x80\xa8", b"\xe2\x80\xa9",
        b"\xef\xbb\xbf", b"\xff", b"\xe2\x82", b"\xc0\xaf", b"\xed\xa0\x80"]
    parts = [rng.choice(atoms) for _ in range(rng.randrange(1, 80))]
    if big:
        parts = [b'{"type": "review-request", "pad": "' + b"q" * 8180 + b'"}\n'] + parts
    return b"".join(parts)


def test_board_read_paths_returns_what_read_paths_returns(tmp_path):
    rng = random.Random(378)
    for i in range(150):
        d = tmp_path / ("b%d" % i)
        d.mkdir()
        paths = []
        for k in range(rng.randrange(1, 4)):
            p = d / ("coordination-%d.jsonl" % k)
            p.write_bytes(_board_fuzz_bytes(rng, big=(i + k) % 6 == 0))
            paths.append(p)
        if i % 10 == 0:
            paths.append(d / "evicted.jsonl")  # gone: reason "evicted"
        if i % 15 == 0:
            (d / "a-dir.jsonl").mkdir()
            paths.append(d / "a-dir.jsonl")  # present, cannot be opened as a file
        want_records, want_missing = _board_paths.read_paths(paths)
        for _ in range(2):  # miss, then hit
            got_records, got_missing = gd._board_read_paths(paths)
            assert got_records == want_records, i
            assert got_missing == want_missing, i
            assert gd._board_read_paths(paths, "review-request")[0] == [
                r for r in want_records if r.get("type") == "review-request"], i


def test_board_channel_reads_and_affects_scan_match_the_pre_change_reads(tmp_path):
    board = tmp_path / "board"
    board.mkdir()
    now = gd.dt.datetime.now()
    fresh = now.strftime("%Y-%m-%dT%H:%M:%S")
    stale = (now - gd.dt.timedelta(hours=100)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = [
        {"type": "review-request", "author": "bravo", "timestamp": fresh, "tags": ["affects:Core/A.py"]},
        {"type": "review-request", "author": "alpha", "timestamp": fresh, "tags": ["affects:core/self.py"]},
        {"type": "review-request", "author": "bravo", "timestamp": stale, "tags": ["affects:core/old.py"]},
        {"type": "status", "author": "bravo", "timestamp": fresh, "tags": ["affects:core/status.py"]},
        {"type": "review-request", "author": "echo", "posted_at": fresh, "tags": ["affects:", "x"]},
        {"type": "review-request", "author": "echo", "timestamp": "not a time", "tags": ["affects:core/b.py"]},
    ]
    (board / "coordination.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n",
                                              encoding="utf-8")
    (board / "coordination-2026-11-23.jsonl").write_text(json.dumps(
        {"type": "review-request", "author": "foxtrot", "timestamp": fresh,
         "tags": ["affects:core/seg.py"]}) + "\n", encoding="utf-8")
    paths = _board_paths.channel_paths(board, "coordination", include_archive=False)
    everything = _board_paths.read_paths(paths)[0]
    assert gd._board_channel_records(tmp_path, "coordination") == everything
    assert gd._board_channel_records(tmp_path, "coordination", "review-request") == [
        r for r in everything if r.get("type") == "review-request"]
    cutoff = now - gd.dt.timedelta(hours=24)
    for who in ("alpha", "bravo", ""):
        want = _ref_scan_affects_tags(everything, "review-request", None, who, cutoff)
        for _ in range(2):  # miss, then hit
            assert gd._scan_affects_tags(tmp_path, "coordination", "review-request", None, who,
                                         cutoff) == want
    assert gd._scan_affects_tags(tmp_path, "coordination", "review-request", None, "alpha",
                                 cutoff) == {"core/a.py", "core/b.py", "core/seg.py"}

    # A shared record handed back by one filing is the same record the next one
    # reads: the memo must never be poisoned by the gate's own reads.
    first = gd._board_channel_records(tmp_path, "coordination")
    assert all(a is b for a, b in zip(first, gd._board_channel_records(tmp_path, "coordination")))


# --- the bound ----------------------------------------------------------------

def test_memo_stays_bounded(tmp_path):
    for i in range(gd._FILE_MEMO_MAX + 8):
        p = tmp_path / ("q%d.jsonl" % i)
        p.write_text('{"i": %d}\n' % i, encoding="utf-8")
        assert gd._jsonl_objects(p) == ({"i": i},)
    assert len(gd._file_memo) <= gd._FILE_MEMO_MAX
