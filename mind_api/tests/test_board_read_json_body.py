""": the /v1/board/read json=1 body is newline-terminated.

The defect: the body was `"\n".join(records)` — no newline after the LAST
record. A reader that byte-concatenates several channel reads with `>>`
(the ZDS cross-world inbound poll, the generate-domain-goals Phase 0.5
double-read) therefore welded the last record of one channel onto the first
of the next; the welded line fails `json.loads` with Extra data and BOTH
records are lost — and they are the NEWEST of each chunk.

The fix: each record carries its own terminating newline. These tests drive
the LIVE endpoint (running_daemon, the same shape test_runtime_pr4.py uses
for board reads) rather than re-implementing the join: the contract lives in
the bytes the endpoint emits, and a test that re-derives the join would
drift from it (rb-8183: drive the real producer, never copy its literal).

Consumer-safety invariant pinned here too: a whole-document `json.loads` over
a SINGLE record still succeeds (trailing whitespace after a JSON value is
ignored), so the whole-input parse shapes in the fleet's readers degrade
gracefully; per-line readers strip/skip the one empty element a trailing
newline adds. See the goal description for the sweep.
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
    board = project_root / "world" / "board"
    board.mkdir(parents=True, exist_ok=True)
    (board / f"{channel}.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )


def _parse_lines_strict(body: str) -> list[dict]:
    """Parse the JSONL body the way a seam-victim reader does: one
    `json.loads` per line. A welded line (two objects) raises Extra data —
    this is the mutation arm, and it must never fire."""
    records = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)  # raises if a line holds two objects
        assert isinstance(obj, dict)
        records.append(obj)
    return records


def test_non_empty_json_body_ends_with_a_newline(running_daemon):
    """Verification outcome 1: a read holding >=1 record ends with a newline."""
    project_root, port = running_daemon
    status, body = _get(port, "/v1/board/read",
                        {"channel": "general", "json": "1"})
    assert status == 200
    # The fixture seeds general with msg-1 and msg-2.
    assert body, "fixture channel general must hold records"
    assert body.endswith("\n"), \
        f"json body must be newline-terminated, last 20 bytes: {body[-20:]!r}"
    # Exactly one newline per record: n newlines for n records (the pre-fix
    # shape was n-1).
    records = _parse_lines_strict(body)
    assert len(records) == 2
    assert body.count("\n") == len(records)


def test_two_non_empty_channels_concatenate_to_n1_plus_n2(running_daemon):
    """Verification outcome 2: concatenating two channel reads with the
    bytes a `>>` reader would join yields exactly n1 + n2 parseable lines,
    none holding two objects."""
    project_root, port = running_daemon
    _seed_channel(project_root, "coordination", [
        {"id": "c-1", "author": "zeta", "timestamp": "2026-10-20T01:00:00",
         "channel": "coordination", "type": "status", "text": "a",
         "reply_to": None, "tags": []},
        {"id": "c-2", "author": "echo", "timestamp": "2026-10-20T02:00:00",
         "channel": "coordination", "type": "claim", "text": "b",
         "reply_to": None, "tags": ["g-x"]},
        {"id": "c-3", "author": "alpha", "timestamp": "2026-10-20T03:00:00",
         "channel": "coordination", "type": "status", "text": "c",
         "reply_to": None, "tags": []},
    ])
    _, body1 = _get(port, "/v1/board/read",
                    {"channel": "general", "json": "1"})
    _, body2 = _get(port, "/v1/board/read",
                    {"channel": "coordination", "json": "1"})
    n1, n2 = len(_parse_lines_strict(body1)), len(_parse_lines_strict(body2))
    assert (n1, n2) == (2, 3)

    # The defect: byte-concatenate the two reads, exactly what
    # `board-read.sh --channel a --json >> out; board-read.sh --channel b
    # --json >> out` produces. Pre-fix this left one welded line.
    joined = body1 + body2
    records = _parse_lines_strict(joined)
    assert len(records) == n1 + n2, \
        f"concatenation lost records: {len(records)} != {n1 + n2}"
    # And nothing welded: the strict per-line parse above is the weld
    # detector (json.loads raises Extra data on a two-object line).


def test_empty_channel_still_returns_an_empty_body(running_daemon):
    """Verification outcome 3: a channel with zero records (here: filtered
    to zero) still yields an empty body — no bare newline, no text line.
    (A MISSING channel is a different, pre-existing shape: the plain-text
    'empty or does not exist' line, pinned in test_runtime_pr4.py.)"""
    project_root, port = running_daemon
    status, body = _get(port, "/v1/board/read",
                        {"channel": "general", "json": "1",
                         "type": "no-such-type"})
    assert status == 200
    assert body == "", f"filtered-empty json body must be empty, got {body!r}"


def test_single_record_body_is_still_whole_document_parseable(running_daemon):
    """Consumer-safety arm: a whole-input json.loads (the parse shape of
    _board_paths-style readers and the first branch of the fleet's tolerant
    parsers) over a single-record body must still succeed — a trailing
    newline after a JSON value is ignored by the decoder."""
    project_root, port = running_daemon
    _seed_channel(project_root, "solo", [
        {"id": "s-1", "author": "alpha", "timestamp": "2026-10-20T04:00:00",
         "channel": "solo", "type": "status", "text": "only",
         "reply_to": None, "tags": []},
    ])
    status, body = _get(port, "/v1/board/read",
                        {"channel": "solo", "json": "1"})
    assert status == 200
    assert body.endswith("\n")
    # Whole-document parse (json.loads tolerates trailing whitespace):
    whole = json.loads(body)
    assert whole["id"] == "s-1"
    # Per-line parse yields exactly one record, not one record plus a
    # phantom: the trailing empty element must be droppable.
    assert len(_parse_lines_strict(body)) == 1
