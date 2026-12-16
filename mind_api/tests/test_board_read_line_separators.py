""": GET /v1/board/read must escape U+2028, U+2029 and U+0085.

The defect (observed 2026-11-09, fire 83 fleet police sweep): the stored
board row is ASCII-safe (writer serializes with ensure_ascii=True), but the
read endpoint's as_json branch calls json.dumps(m, ensure_ascii=False),
which re-emits U+2028 (LINE SEPARATOR), U+2029 (PARAGRAPH SEPARATOR) and
U+0085 (NEXT LINE) as RAW bytes.  str.splitlines() cuts a line at each of
them, so a reader that splits the endpoint output with splitlines() breaks
the post in half and both halves fail json.loads.  Thirteen in-repo readers
were affected, board-triage scan and dispose among them.

The fix: the as_json branch escapes the three characters at the endpoint
boundary, so the output is ASCII-safe and splitlines() agrees with
split("\\n") on piece count.  These tests drive the LIVE endpoint (the
running_daemon fixture, the same shape test_board_read_json_body.py uses)
and pin the contract at the byte level.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request


def _get(port: int, path: str, query: dict) -> tuple[int, str]:
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}"
    req = urllib.request.Request(url)
    req.add_header("X-Mind-Agent", "alpha")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


def _seed_channel(project_root, channel: str, records: list[dict]) -> None:
    """Seed a channel in the writer's form (ensure_ascii=True)."""
    board = project_root / "world" / "board"
    board.mkdir(parents=True, exist_ok=True)
    (board / f"{channel}.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in records),
        encoding="utf-8",
    )


def _piece_count_splitlines(body: str) -> int:
    """Count pieces under str.splitlines() — the split a victim reader uses."""
    return len(body.splitlines())


def _piece_count_split_lf(body: str) -> int:
    """Count pieces under a split on LF only — the safe shape."""
    return len([p for p in body.split("\n") if p])


def test_separator_characters_escaped_in_json_output(running_daemon):
    """Verification outcome 1: a channel seeded with a post whose text holds
    U+2028, U+2029 and U+0085 returns a body whose splitlines() piece count
    equals its split-on-LF piece count, and json.loads of the post's line
    returns the original text."""
    project_root, port = running_daemon

    # The three characters that str.splitlines() cuts at but valid JSON
    # may legally carry raw (U+2028, U+2029, U+0085).  U+000B (VT), U+000C
    # (FF), U+001C-FS, U+001D-GS, U+001E-RS are control characters that
    # valid JSON must escape, so these three are the whole set.
    separator_text = (
        "before\u2028after\u2029end\u0085tail"
        "before\u2028after\u2029end\u0085tail"  # repeat to make the count
        "more text with separators: \u2028\u2029\u0085 again"
    )

    records = [
        {
            "id": "sep-1",
            "author": "alpha",
            "timestamp": "2026-11-09T12:00:00",
            "channel": "sep-test",
            "type": "status",
            "text": separator_text,
            "reply_to": None,
            "tags": ["g-115-14655"],
        },
    ]
    _seed_channel(project_root, "sep-test", records)

    status, body = _get(port, "/v1/board/read",
                        {"channel": "sep-test", "json": "1"})
    assert status == 200
    assert body, "fixture must return a non-empty body"

    # The core assertion: splitlines() and split("\n") must agree on piece
    # count.  If the three characters are raw, splitlines() produces extra
    # pieces (one cut per occurrence of each character).
    pieces_sl = _piece_count_splitlines(body)
    pieces_lf = _piece_count_split_lf(body)
    assert pieces_sl == pieces_lf, (
        f"splitlines() piece count ({pieces_sl}) != split-on-LF piece "
        f"count ({pieces_lf}): the endpoint is re-emitting U+2028/U+2029/"
        f"U+0085 raw.  Body has {len(body)} bytes, "
        f"{body.count(chr(0x2028))} raw U+2028, "
        f"{body.count(chr(0x2029))} raw U+2029, "
        f"{body.count(chr(0x85))} raw U+0085."
    )

    # The post's line must parse and return the original text intact.
    for line in body.split("\n"):
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        assert isinstance(obj, dict)
        if obj.get("id") == "sep-1":
            assert obj["text"] == separator_text, (
                f"original text not preserved: {obj['text']!r}"
            )
            break
    else:
        raise AssertionError("seeded post sep-1 not found in output")

    # No raw separator characters anywhere in the body.
    assert "\u2028" not in body, "raw U+2028 found in endpoint output"
    assert "\u2029" not in body, "raw U+2029 found in endpoint output"
    assert "\u0085" not in body, "raw U+0085 found in endpoint output"


def test_separator_post_survives_round_trip(running_daemon):
    """Verification outcome 1 (cont): a post with separators in its tags and
    reply_to fields (not just text) also round-trips intact."""
    project_root, port = running_daemon

    records = [
        {
            "id": "sep-2",
            "author": "bravo",
            "timestamp": "2026-11-09T13:00:00",
            "channel": "sep-test2",
            "type": "review",
            "text": "plain text, no separators",
            "reply_to": "reply\u2028to\u2029this",
            "tags": ["tag\u0085with-sep", "normal-tag"],
        },
    ]
    _seed_channel(project_root, "sep-test2", records)

    status, body = _get(port, "/v1/board/read",
                        {"channel": "sep-test2", "json": "1"})
    assert status == 200

    pieces_sl = _piece_count_splitlines(body)
    pieces_lf = _piece_count_split_lf(body)
    assert pieces_sl == pieces_lf, (
        f"splitlines() ({pieces_sl}) != split-LF ({pieces_lf})"
    )

    for line in body.split("\n"):
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        if obj.get("id") == "sep-2":
            assert obj["reply_to"] == "reply\u2028to\u2029this", (
                f"reply_to not preserved: {obj['reply_to']!r}"
            )
            assert obj["tags"] == ["tag\u0085with-sep", "normal-tag"], (
                f"tags not preserved: {obj['tags']!r}"
            )
            break
    else:
        raise AssertionError("seeded post sep-2 not found in output")


def test_multiple_posts_with_separators_all_parse(running_daemon):
    """Verification outcome 1 (cont): a channel with multiple posts, some
    carrying separators, all parse under both split shapes."""
    project_root, port = running_daemon

    records = [
        {
            "id": "m-1",
            "author": "alpha",
            "timestamp": "2026-11-09T14:00:00",
            "channel": "sep-test3",
            "type": "status",
            "text": "clean post",
            "reply_to": None,
            "tags": [],
        },
        {
            "id": "m-2",
            "author": "bravo",
            "timestamp": "2026-11-09T14:01:00",
            "channel": "sep-test3",
            "type": "review",
            "text": "post with \u2028separator\u2029 inside",
            "reply_to": None,
            "tags": ["tag"],
        },
        {
            "id": "m-3",
            "author": "charlie",
            "timestamp": "2026-11-09T14:02:00",
            "channel": "sep-test3",
            "type": "status",
            "text": "another \u0085clean\u2028post",
            "reply_to": None,
            "tags": [],
        },
    ]
    _seed_channel(project_root, "sep-test3", records)

    status, body = _get(port, "/v1/board/read",
                        {"channel": "sep-test3", "json": "1"})
    assert status == 200

    pieces_sl = _piece_count_splitlines(body)
    pieces_lf = _piece_count_split_lf(body)
    assert pieces_sl == pieces_lf, (
        f"splitlines() ({pieces_sl}) != split-LF ({pieces_lf})"
    )

    # All three posts must parse and carry their original text.
    parsed = {}
    for line in body.split("\n"):
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        parsed[obj["id"]] = obj

    assert len(parsed) == 3, f"expected 3 posts, got {len(parsed)}"
    for rec in records:
        assert parsed[rec["id"]]["text"] == rec["text"], (
            f"text for {rec['id']} not preserved"
        )