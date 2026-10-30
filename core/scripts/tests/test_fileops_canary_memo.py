""": the two JSONL parse canaries skip a parse only for bytes already proven clean.

save_history's pre-snapshot canary and _post_write_validate_jsonl both count records
through _jsonl_canary_counts, which records the md5 of bytes it parsed with no corrupt
line and answers byte-identical bytes from that record. Pinned here:

  * its counts and warnings are _parse_jsonl_skip_corrupt's on every input shape the
    parse can meet, including separators a str.splitlines() would cut differently;
  * byte-identical bytes are answered without a parse, whatever spelling of the path
    reached them, so the post-write canary of one write feeds the pre-snapshot canary
    of the next;
  * any other bytes are parsed, including a corruption that keeps the length, so both
    canaries still refuse a zero-parseable file after a clean one was recorded;
  * bytes with a corrupt line are never recorded: every call parses and warns again;
  * the record keeps one entry per path.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _fileops  # noqa: E402

CLEAN = (json.dumps({"id": "a", "v": 1}) + "\n" + json.dumps({"id": "b", "v": 2}) + "\n").encode("utf-8")

SHAPES = {
    "empty": b"",
    "clean": CLEAN,
    "crlf": CLEAN.replace(b"\n", b"\r\n"),
    "lone_cr": CLEAN.replace(b"\n", b"\r"),
    "no_trailing_newline": CLEAN.rstrip(b"\n"),
    "blank_and_whitespace_lines": b"\n  \t\n" + CLEAN + b"   \n",
    # U+2028 and U+0085 raw inside a JSON string: one line to text-mode reading, three
    # corrupt pieces to str.splitlines().
    "raw_separators_in_a_string": (json.dumps({"id": "c", "t": "a b\x85c"}, ensure_ascii=False)
                                   + "\n").encode("utf-8"),
    "unicode_whitespace_only_line": CLEAN + " \x85 \n".encode("utf-8"),
    "partially_corrupt": CLEAN + b"{not json\n",
    "all_nul": b"\x00" * 64,
}


@pytest.fixture(autouse=True)
def _fresh_record(monkeypatch):
    monkeypatch.setattr(_fileops, "_CANARY_CLEAN", {})
    monkeypatch.delenv("FILEOPS_HISTORY_USE_NEW_STORE", raising=False)
    monkeypatch.delenv("FILEOPS_HISTORY_KEEP_LEGACY_WRITES", raising=False)


def _no_parse(monkeypatch):
    def refuse(lines, path):
        raise AssertionError("parsed bytes already proven clean")
    monkeypatch.setattr(_fileops, "_parse_jsonl_lines", refuse)


def _write_text(text):
    return lambda handle: handle.write(text)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_counts_and_warnings_are_the_parses(tmp_path, capsys, shape):
    p = tmp_path / "s.jsonl"
    p.write_bytes(SHAPES[shape])
    items, corrupt, total = _fileops._parse_jsonl_skip_corrupt(p)
    warned = capsys.readouterr().err
    assert _fileops._jsonl_canary_counts(p) == (len(items), corrupt, total)
    assert capsys.readouterr().err == warned


def test_bytes_that_are_not_utf8_raise_as_the_parse_does(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(CLEAN + b"\xff\xfe\n")
    with pytest.raises(UnicodeDecodeError):
        _fileops._parse_jsonl_skip_corrupt(p)
    with pytest.raises(UnicodeDecodeError):
        _fileops._jsonl_canary_counts(p)


def test_identical_bytes_are_answered_without_a_parse(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    p = tmp_path / "s.jsonl"
    p.write_bytes(SHAPES["blank_and_whitespace_lines"])
    assert _fileops._jsonl_canary_counts(p) == (2, 0, 2)
    _no_parse(monkeypatch)
    assert _fileops._jsonl_canary_counts(tmp_path / "sub" / ".." / "s.jsonl") == (2, 0, 2)


def test_a_write_feeds_the_next_snapshot_check(tmp_path, monkeypatch):
    target = tmp_path / "store.jsonl"
    _fileops._atomic_write_with_fallback(target, _write_text(CLEAN.decode("utf-8")))
    snapshotted = []
    monkeypatch.setattr(_fileops, "_save_to_history_store",
                        lambda path, *a, **k: snapshotted.append(path))
    _no_parse(monkeypatch)
    _fileops.save_history(str(target), str(tmp_path), "test-agent")
    assert snapshotted == [target.resolve()]


def test_a_same_length_corruption_is_still_refused_before_a_snapshot(tmp_path, monkeypatch):
    target = tmp_path / "store.jsonl"
    target.write_bytes(CLEAN)
    assert _fileops._jsonl_canary_counts(target) == (2, 0, 2)
    target.write_bytes(b"\x00" * len(CLEAN))  # the rehydration shape, and the same size
    monkeypatch.setattr(_fileops, "_save_to_history_store",
                        lambda *a, **k: pytest.fail("snapshotted a zero-parseable source"))
    with pytest.raises(_fileops.CorruptSourceError, match="0 records parsed"):
        _fileops.save_history(str(target), str(tmp_path), "test-agent")


def test_a_corrupt_write_is_still_caught_after_a_clean_one(tmp_path):
    target = tmp_path / "store.jsonl"
    _fileops._atomic_write_with_fallback(target, _write_text(CLEAN.decode("utf-8")))
    with pytest.raises(_fileops.PostWriteValidationError):
        _fileops._atomic_write_with_fallback(target, _write_text("\x00" * len(CLEAN)))


def test_bytes_with_a_corrupt_line_are_parsed_and_warned_every_time(tmp_path, capsys):
    p = tmp_path / "s.jsonl"
    p.write_bytes(SHAPES["partially_corrupt"])
    assert _fileops._jsonl_canary_counts(p) == (2, 1, 3)
    first = capsys.readouterr().err
    assert _fileops._jsonl_canary_counts(p) == (2, 1, 3)
    assert "skipped corrupt line 3" in first and capsys.readouterr().err == first


def test_the_record_is_one_entry_per_path(tmp_path):
    p = tmp_path / "s.jsonl"
    for n in range(3):
        p.write_bytes((json.dumps({"id": n}) + "\n").encode("utf-8"))
        assert _fileops._jsonl_canary_counts(p) == (1, 0, 1)
    assert list(_fileops._CANARY_CLEAN) == [str(p.resolve())]
