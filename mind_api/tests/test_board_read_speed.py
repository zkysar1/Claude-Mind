"""Board-read cost cuts must not change what a read returns ().

`GET /v1/board/read` spent ~3.3 s of daemon CPU per coordination read on the
Windows box (measured 2026-10-28): every since-read re-parsed all 32 local day
segments and called datetime.strptime 3-4 times per record. Two cuts landed:

  * `_parse_ts` takes a fast path for the canonical 19-character shape and
    sends everything else to strptime. The first group below proves the two
    agree, field by field, against strptime itself.
  * a since-read skips a date segment whose newest record predates the cutoff,
    using bounds cached against the file's (mtime_ns, size). The second group
    proves a skipping read returns the same bytes as a read that skips nothing
    and parses with strptime alone, that a changed segment is read again, and
    that the archive still opens for the moved-day gap (g-358-221).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

os.environ["STORAGE_BACKEND"] = "local"

from mind_api.src.endpoints import board  # noqa: E402

CH = "coordination"
TS = "%Y-%m-%dT%H:%M:%S"


def _strptime_only(s):
    """The pre- `_parse_ts`, verbatim: the oracle."""
    if not s:
        return None
    try:
        return datetime.strptime(s, TS)
    except (ValueError, TypeError):
        return None


def _same(s):
    got, want = board._parse_ts(s), _strptime_only(s)
    assert got == want and type(got) is type(want), (s, got, want)


# --- _parse_ts agrees with strptime -------------------------------------------

@pytest.mark.parametrize("year", ["2024", "2025", "2000", "1900", "0000", "0001", "9999"])
def test_every_month_day_pair_parses_as_strptime_does(year):
    # Leap, non-leap, leap century, non-leap century, and the range edges.
    for mm in range(100):
        for dd in range(100):
            _same(f"{year}-{mm:02d}-{dd:02d}T12:34:56")


@pytest.mark.parametrize("field", ["hour", "minute", "second"])
def test_every_two_digit_time_field_parses_as_strptime_does(field):
    for v in range(100):
        hh, mi, ss = (v, 34, 56) if field == "hour" else (12, v, 56) if field == "minute" else (12, 34, v)
        _same(f"2026-10-28T{hh:02d}:{mi:02d}:{ss:02d}")


@pytest.mark.parametrize("s", [
    "2026-10-28t10:00:00",        # strptime is case-insensitive on the T
    "2026-1-5T1:2:3",             # strptime accepts single-digit fields
    "2026-10- 5T10:00:00",        # and a space-padded day
    "2026-10-28 10:00:00",        # space separator
    "2026-10-28T10:00:00Z",       # trailing zone
    "2026-10-28T10:00:00.123",    # fractional seconds
    " 2026-10-28T10:00:00",       # leading space
    "2026-10-28T10:00",           # no seconds
    "２０２６-10-28T10:00:00",      # fullwidth digits (\\d matches them)
    "٢٠٢٦-١٠-٢٨T١٠:٠٠:٠٠",        # Arabic-Indic digits
    "2026-10-28T10:00:0²",        # superscript is not a decimal digit
    "2026-1a-28T10:00:00",        # canonical length, a letter in a field
    "abcd-ef-ghTij:kl:mn",        # canonical punctuation, no digits
    "", None, 0, 20261028, 1.5, b"2026-10-28T10:00:00", ["2026-10-28T10:00:00"], {},
])
def test_non_canonical_inputs_parse_as_strptime_does(s):
    _same(s)


# --- skipping out-of-window segments changes nothing --------------------------

class _FakePaths:
    def __init__(self, world: Path):
        self.world = world
        self.agent_name = "alpha"


class _FakeCtx:
    def __init__(self, world: Path, query: dict):
        self.paths = _FakePaths(world)
        self.query = query
        self.headers = {}


def _post(mid, when: datetime, ts: str | None = None):
    return {"id": mid, "author": "bravo", "session_id": "", "timestamp": ts or when.strftime(TS),
            "channel": CH, "type": "status", "text": mid, "reply_to": None, "tags": []}


def _write(path: Path, recs):
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


def _seg(board_dir: Path, day) -> Path:
    return board_dir / f"{CH}-{day.isoformat()}.jsonl"


def _seed(tmp_path: Path):
    """Base file + old segments + a current segment + an archive.

    Each segment is named after its own records' date. One record per old
    segment carries a non-canonical stamp so both parse paths are exercised.
    """
    now = datetime.now().replace(microsecond=0)
    world = tmp_path / "world"
    b = world / "board"
    b.mkdir(parents=True)
    _write(b / f"{CH}-archive.jsonl", [_post("msg-arch-1", now - timedelta(days=40)),
                                       _post("msg-base-1", now - timedelta(days=25))])
    _write(b / f"{CH}.jsonl", [_post("msg-base-1", now - timedelta(days=25)),
                               _post("msg-base-2", now - timedelta(days=24))])
    for n in (20, 9, 6, 3, 2):
        day = (now - timedelta(days=n)).date()
        recs = [_post(f"msg-d{n}-{h}", datetime.combine(day, time(h))) for h in (1, 9, 17)]
        recs.append(_post(f"msg-d{n}-odd", now, ts=f"{day.isoformat()}t20:00:00"))
        _write(_seg(b, day), recs)
    fresh = now - timedelta(minutes=10)
    _write(_seg(b, fresh.date()), [_post("msg-now-1", fresh),
                                   _post("msg-now-2", now - timedelta(minutes=50))])
    return world, now


def _body(world: Path, query: dict) -> str:
    resp = board.read(_FakeCtx(world, dict({"channel": CH}, **query)))
    return resp.body.decode("utf-8") if isinstance(resp.body, bytes) else str(resp.body)


class _NeverHit(dict):
    """A bounds cache that never answers: the read skips nothing."""

    def get(self, *a, **k):
        return None

    def __setitem__(self, k, v):
        pass


def _opened(monkeypatch):
    seen = []
    real = board._board_paths.read_paths

    def spy(paths):
        seen.extend(Path(p).name for p in paths)
        return real(paths)

    monkeypatch.setattr(board._board_paths, "read_paths", spy)
    return seen


@pytest.mark.parametrize("since", ["30m", "2h", "24h", "7d", "45d", None])
@pytest.mark.parametrize("as_json", [True, False])
def test_a_skipping_read_returns_what_an_unskipped_read_returns(tmp_path, monkeypatch, since, as_json):
    world, _now = _seed(tmp_path)
    q = {"json": "1"} if as_json else {}
    if since:
        q["since"] = since
    monkeypatch.setattr(board, "_SEGMENT_TS_BOUNDS", {})
    first = _body(world, q)
    second = _body(world, q)          # bounds now cached: skips what it can
    monkeypatch.setattr(board, "_SEGMENT_TS_BOUNDS", _NeverHit())
    monkeypatch.setattr(board, "_parse_ts", _strptime_only)
    reference = _body(world, q)
    assert first == reference
    assert second == reference


def test_the_fixture_has_something_to_skip(tmp_path, monkeypatch):
    """Positive control for the test above: on a 30m read the second pass
    really does skip the old segments, so that test compares two different
    code paths and not the same one twice."""
    world, now = _seed(tmp_path)
    monkeypatch.setattr(board, "_SEGMENT_TS_BOUNDS", {})
    _body(world, {"since": "30m"})
    opened = _opened(monkeypatch)
    body = _body(world, {"since": "30m"})
    assert opened == [_seg(world / "board", (now - timedelta(minutes=10)).date()).name]
    assert "msg-now-1" in body and "msg-now-2" not in body


def test_a_skipped_segment_that_changes_is_read_again(tmp_path, monkeypatch):
    """A late post in an OLD day's file (a lock wait across midnight, or a
    merged peer copy) must reach the window: bounds are keyed on the file's
    stat and measured from its records, never read off its name."""
    world, now = _seed(tmp_path)
    monkeypatch.setattr(board, "_SEGMENT_TS_BOUNDS", {})
    _body(world, {"since": "30m", "json": "1"})
    old = _seg(world / "board", (now - timedelta(days=9)).date())
    with open(old, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(_post("msg-late-in-old-file", now - timedelta(minutes=5))) + "\n")
    body = _body(world, {"since": "30m", "json": "1"})
    assert "msg-late-in-old-file" in body


def test_a_segment_with_no_parseable_stamp_is_never_skipped(tmp_path, monkeypatch):
    world, now = _seed(tmp_path)
    bad = _seg(world / "board", (now - timedelta(days=4)).date())
    _write(bad, [_post("msg-bad-1", now, ts="not a time"), _post("msg-bad-2", now, ts="")])
    monkeypatch.setattr(board, "_SEGMENT_TS_BOUNDS", {})
    _body(world, {"since": "30m"})
    opened = _opened(monkeypatch)
    _body(world, {"since": "30m"})
    assert bad.name in opened


def test_the_moved_day_gap_still_opens_the_archive_once_bounds_are_cached(tmp_path, monkeypatch):
    """'s case with the cache warm: retention moved days -15/-14 into
    the archive, so a 16d window must still read the archive on every read."""
    now = datetime.now().replace(microsecond=0)
    world = tmp_path / "world"
    b = world / "board"
    b.mkdir(parents=True)
    moved = [_post("msg-d15", now - timedelta(days=15)), _post("msg-d14", now - timedelta(days=14))]
    _write(b / f"{CH}-archive.jsonl", [_post("msg-arch-1", now - timedelta(days=40))] + moved)
    _write(b / f"{CH}.jsonl", [_post("msg-base-1", now - timedelta(days=25))])
    for n in (2, 0):
        when = now - timedelta(days=n, minutes=1)
        _write(_seg(b, when.date()), [_post(f"msg-d{n}", when)])
    monkeypatch.setattr(board, "_SEGMENT_TS_BOUNDS", {})
    calls = []
    real = board._read_archive_tail
    monkeypatch.setattr(board, "_read_archive_tail",
                        lambda *a, **k: calls.append(a) or real(*a, **k))
    for _ in range(2):
        body = _body(world, {"since": "16d", "json": "1"})
        assert "msg-d15" in body and "msg-d14" in body
    assert len(calls) == 2
