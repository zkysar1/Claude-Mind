"""test_uncommitted_work_names.py — kills mutants M2b-M4c + M3c.

The close-landing change (78552e54ad, g-306-718) introduced two functions in
``gates/uncommitted_work.py`` that the mutation screen (g-378-19042) found
under-tested: ``_names`` (recursive text scan for goal IDs and commit shas)
and ``_carrier_record`` (JSONL queue reader with torn-line counting).

Eight mutants survived the screen because no test exercised the specific code
paths each one altered. This file kills them:

  M2b — hex-run look-behind dropped (``(?<![A-Za-z0-9_])``)
  M2c — hex-run look-ahead dropped (``(?![A-Za-z0-9_])``)
  M2d — hex-run must START the sha (``startswith`` → ``in``)
  M2e — hex-run minimum length 7 → 1
  M3c — AttributeError arm dropped from torn-line catch
  M4b — dict keys not read (only values)
  M4c — lists not read (only tuples)

Each test is designed so the mutant produces a DIFFERENT result than the real
code. The test asserts the real-code result, which fails on the mutant.

Run: py -3 -m pytest core/scripts/tests/test_uncommitted_work_names.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "gates"))

from gates.uncommitted_work import _names, _carrier_record  # noqa: E402


# ---------------------------------------------------------------------------
# M2b — look-behind: a hex run embedded in a longer alnum token
# ---------------------------------------------------------------------------

def test_hex_run_inside_longer_alnum_token_does_not_match():
    """M2b: without the look-behind ``(?<![A-Za-z0-9_])``, a hex substring
    embedded in a longer alnum token (preceded by a letter) would match as a
    standalone run. With it, ``sha1abc1234def`` yields no run (the candidate
    is preceded by '1', a word char)."""
    text = "sha1abc1234def"
    shas = ["abc1234def00000000"]
    # Real code: look-behind blocks the match (preceded by '1').
    # No run extracted → False.
    assert _names(text, "g-test-01", shas) is False
    # Mutant M2b (no look-behind): "abc1234def" (10 chars) matches inside
    # the token (no look-behind check). sha "abc1234def00000000" starts
    # with "abc1234def" → True. This assertion fails on M2b.


def test_hex_run_inside_word_prefixed_token_does_not_match():
    """M2b variant: a hex run preceded by a letter. The look-behind
    prevents the inner portion from being extracted as a separate run."""
    text = "zabc1234def5678"
    shas = ["abc1234def56780000"]
    # Real code: "abc1234def5678" (14 chars) preceded by 'z' (word char) →
    # look-behind blocks. No run → False.
    assert _names(text, "g-test-01", shas) is False
    # Mutant M2b (no look-behind): matches "abc1234def5678".
    # sha starts with it → True. Fails on M2b.


# ---------------------------------------------------------------------------
# M2c — look-ahead: a hex run followed by a letter
# ---------------------------------------------------------------------------

def test_hex_run_followed_by_letter_does_not_match():
    """M2c: without the look-ahead ``(?![A-Za-z0-9_])``, a hex run that is
    followed by a letter would match. With it, ``abcdef12abc1234def`` yields
    no runs (the only candidate ``abc1234def`` is followed by nothing at end
    — wait, that IS at end. Let me use a different example."""
    text = "token-abcdef1a"
    shas = ["abcdef1000000000"]
    # Real code: "abcdef1" is followed by 'a' (a letter), so look-ahead
    # blocks it. No run extracted. False.
    # Mutant M2c (no look-ahead): "abcdef1" (7 chars) matches, and sha
    # "abcdef1000000000".startswith("abcdef1") → True.
    assert _names(text, "g-test-01", shas) is False


def test_hex_run_followed_by_underscore_does_not_match():
    """M2c variant: a hex run followed by underscore (also blocked by the
    look-ahead ``(?![A-Za-z0-9_])``)."""
    text = "abcdef1_ghijkl"
    shas = ["abcdef1000000000"]
    # Real code: "abcdef1" followed by '_' → blocked. False.
    assert _names(text, "g-test-01", shas) is False


# ---------------------------------------------------------------------------
# M2d — hex run must START the sha (startswith → in)
# ---------------------------------------------------------------------------

def test_hex_run_not_at_sha_start_does_not_match():
    """M2d: real code uses ``sha.lower().startswith(r)``. A hex run that is a
    substring of the sha but not at its start does not identify the commit.
    Mutant uses ``r in sha.lower()`` which would match."""
    text = "commit ef12345 done"
    shas = ["abcdef1234567890"]
    # Real code: run "ef12345" is found. sha "abcdef1234567890" does NOT
    # start with "ef12345". False.
    # Mutant M2d ("in"): "ef12345" IS in "abcdef1234567890" → True.
    assert _names(text, "g-test-01", shas) is False


def test_hex_run_at_sha_start_matches():
    """Control: a hex run that IS at the start of the sha matches (both real
    and mutant agree). This is the positive control for M2d."""
    text = "commit abc1234 done"
    shas = ["abc1234567890000"]
    # Real code: run "abc1234". sha starts with "abc1234" → True.
    assert _names(text, "g-test-01", shas) is True


# ---------------------------------------------------------------------------
# M2e — hex-run minimum length 7 → 1
# ---------------------------------------------------------------------------

def test_hex_run_shorter_than_seven_does_not_match():
    """M2e: real code requires ``{7,40}`` — a run shorter than 7 characters is
    not a valid hex run. The mutant changes to ``{1,40}`` and matches 1+ chars.
    """
    text = "ref abc1234 done"  # "abc1234" is exactly 7 chars — this is the minimum
    shas = ["abc1234567890000"]
    # Real code: "abc1234" (7 chars) matches {7,40}. sha starts with it → True.
    assert _names(text, "g-test-01", shas) is True

    text_short = "ref abc12 done"  # "abc12" is only 5 chars
    # Real code: "abc12" (5 chars) does NOT match {7,40}. No runs → False.
    # Mutant M2e ({1,40}): "abc12" matches. sha "abc1234567890000" starts
    # with "abc12" → True. This fails on M2e.
    assert _names(text_short, "g-test-01", shas) is False


def test_single_hex_digit_does_not_match():
    """M2e: a single hex digit 'a' (length 1) should not match with {7,40}.
    Mutant {1,40} would match it."""
    text = "id a end"
    shas = ["abcdef1234567890"]
    # Real code: "a" is 1 char, {7,40} needs 7+. No run → False.
    # Mutant M2e: "a" matches {1,40}, sha starts with "a" → True.
    assert _names(text, "g-test-01", shas) is False


# ---------------------------------------------------------------------------
# M4b — dict keys not read (only values)
# ---------------------------------------------------------------------------

def test_goal_id_as_dict_key_matches():
    """M4b: real code reads BOTH keys and values of a dict via
    ``_names(k, ...) or _names(v, ...)``. The mutant drops keys.
    A goal ID that appears as a dict KEY should match."""
    rec = {"g-test-01": "some value"}
    # Real code: key "g-test-01" matches the goal_id regex → True.
    # Mutant M4b (values only): value "some value" does not contain the
    # goal_id → False.
    assert _names(rec, "g-test-01", []) is True


def test_commit_sha_as_dict_key_matches():
    """M4b: a commit sha appearing as a dict key (not just a value)."""
    rec = {"abc1234def5678": "the commit"}
    shas = ["abc1234def56780000"]
    # Real code: key "abc1234def5678" is a hex run, sha starts with it → True.
    # Mutant M4b: only value "the commit" checked → False.
    assert _names(rec, "g-test-01", shas) is True


# ---------------------------------------------------------------------------
# M4c — lists not read (only tuples)
# ---------------------------------------------------------------------------

def test_goal_id_inside_list_matches():
    """M4c: real code checks ``isinstance(rec, (list, tuple))``. The mutant
    narrows to ``isinstance(rec, tuple)``, dropping list traversal.
    A goal ID inside a list should match."""
    rec = ["g-test-01", "other"]
    # Real code: isinstance(rec, (list, tuple)) → True, iterates elements.
    # "g-test-01" matches → True.
    # Mutant M4c (tuple only): isinstance(rec, tuple) → False (it's a list).
    # Falls through to isinstance(rec, str) → False.
    assert _names(rec, "g-test-01", []) is True


def test_commit_sha_inside_list_matches():
    """M4c: a commit sha inside a list."""
    rec = ["prefix", "abc1234def5678", "suffix"]
    shas = ["abc1234def56780000"]
    # Real code: iterates list, "abc1234def5678" is a hex run, sha starts
    # with it → True.
    # Mutant M4c: list not traversed → False.
    assert _names(rec, "g-test-01", shas) is True


def test_goal_id_inside_tuple_still_matches():
    """Control: a goal ID inside a tuple matches in both real and mutant code
    (the mutant only drops lists, not tuples)."""
    rec = ("g-test-01", "other")
    assert _names(rec, "g-test-01", []) is True


# ---------------------------------------------------------------------------
# M3c — AttributeError arm dropped from torn-line catch
# ---------------------------------------------------------------------------

def test_valid_json_non_dict_line_counted_as_torn():
    """M3c: ``_carrier_record`` catches ``(ValueError, AttributeError)`` when
    parsing a JSONL line. The ``AttributeError`` arm fires when the line is
    valid JSON but NOT a dict (e.g. a list or scalar), so ``.get("goals")``
    raises AttributeError. The mutant drops this arm, letting the non-dict
    line pass silently instead of counting it as torn.

    When the target goal is NOT found in any readable line, the function
    raises ``ValueError`` if ``torn > 0``. This test verifies that a
    valid-JSON-but-not-object line IS counted as torn, so the function
    raises ValueError (real code) rather than returning None (mutant).
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = Path(tmpd)
        # Seed a JSONL with a valid-JSON-but-not-object line that contains
        # the needle (the goal ID as a JSON string). The needle check is
        # ``json.dumps(gid)`` which is '"g-test-01"'.
        jsonl = world / "aspirations.jsonl"
        # A JSON array containing the goal ID string as an element.
        # json.loads parses it to a list; .get("goals") raises AttributeError.
        jsonl.write_text(
            '["g-test-01"]\n',
            encoding="utf-8",
        )
        # Also seed a readable queue that does NOT contain the target goal,
        # so read_any is True but the goal is not found.
        # Actually, the same file IS the queue. Let me seed a second line
        # that is a valid dict but does not hold the goal.
        jsonl.write_text(
            '["g-test-01"]\n'
            '{"goals": [{"id": "g-other-01"}]}\n',
            encoding="utf-8",
        )
        # Real code: line 1 → AttributeError → torn += 1.
        #            line 2 → parsed OK, goal "g-test-01" not found.
        # After loop: read_any=True, torn=1, goal not found → raises ValueError.
        with pytest.raises(ValueError, match="torn queue line"):
            _carrier_record("g-test-01", world, "")
        # Mutant M3c (only ValueError): line 1 → json.loads succeeds (returns
        # list), .get("goals") → AttributeError NOT caught → propagates up.
        # Actually, the mutant's except clause is ``except ValueError:``, so
        # AttributeError propagates UNCAUGHT. The test would see an
        # AttributeError, not a ValueError. Either way, the assertion
        # ``pytest.raises(ValueError)`` fails on the mutant.


def test_malformed_json_line_counted_as_torn():
    """Control: a malformed JSON line (not valid JSON) triggers ValueError
    in both real and mutant code. This is the control for M3c."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = Path(tmpd)
        jsonl = world / "aspirations.jsonl"
        jsonl.write_text(
            'not json at all "g-test-01"\n'
            '{"goals": [{"id": "g-other-01"}]}\n',
            encoding="utf-8",
        )
        # Both real and mutant: ValueError from json.loads → torn += 1.
        with pytest.raises(ValueError, match="torn queue line"):
            _carrier_record("g-test-01", world, "")


def test_valid_json_non_dict_found_before_torn_check():
    """M3c edge: when the goal IS found in a later readable line, the torn
    count does not prevent the return. The AttributeError on the non-dict
    line is caught, torn increments, but the goal is found on the next line.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = Path(tmpd)
        jsonl = world / "aspirations.jsonl"
        jsonl.write_text(
            '["g-test-01"]\n'
            '{"goals": [{"id": "g-test-01", "status": "in-progress"}]}\n',
            encoding="utf-8",
        )
        # Real code: line 1 → torn += 1. line 2 → goal found → returns the
        # goal dict. The torn count does not prevent the return.
        rec = _carrier_record("g-test-01", world, "")
        assert rec is not None
        assert rec["id"] == "g-test-01"