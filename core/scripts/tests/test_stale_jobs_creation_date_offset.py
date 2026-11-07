""" regression: _parse_creation_date must CONVERT the UTC offset, not discard it.

THE DEFECT THIS PINS. stale-jobs-scan.py::_parse_creation_date ended in
``dt.replace(tzinfo=None)``, which threw away the offset PowerShell's
``CreationDate.ToString('o')`` emits. PowerShell reports Windows SYSTEM local time;
Python's naive ``datetime.now()`` follows the TZ env. Discarding rather than
converting overstated every process age by exactly the box UTC offset -- measured
constant at 14400.00s on a 4h-offset box, at true ages 2.80s / 18.58s / 67.36s.

WHY IT IS WORTH A TEST RATHER THAN JUST A FIX. Both downstream consumers failed
toward MORE KILLING on ``scan --auto-kill``:
  1. the MIN_PROCESS_AGE_SECONDS newborn cooldown could never fire, because every
     age carried a +offset floor (a threshold under the offset sits in kill
     range from birth);
  2. _identity_matches (tolerance 5s, i.e. ~2880x smaller than the skew) inverted:
     a recycled PID whose true CreationDate is LATER than launched_at is meant to
     be rejected, but the skew drove the delta negative into the re-registration
     branch, so an innocent process became a kill candidate.

BOX-DEPENDENCE IS THE WHOLE TRAP, and it is why these tests construct their own
offsets instead of reading the machine's. The skew EQUALS the box UTC offset, so a
box whose system clock is UTC measures ZERO and reads clean against the broken code.
This file therefore runs identically on a UTC box and a non-UTC one: every assertion
is about the RELATIONSHIP between two strings, never about the local zone. Nothing
here hardcodes 4h, per the goal's own check 3.
"""

from __future__ import annotations

import datetime
import importlib.util
import os
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]


def _load_module():
    """Import stale-jobs-scan.py by path (hyphenated name is not importable)."""
    target = _SCRIPTS / "stale-jobs-scan.py"
    core_scripts = str(_SCRIPTS)
    added = core_scripts not in sys.path
    if added:
        sys.path.insert(0, core_scripts)
    try:
        spec = importlib.util.spec_from_file_location("_sjs_under_test", target)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if added:
            try:
                sys.path.remove(core_scripts)
            except ValueError:
                pass


@pytest.fixture(scope="module")
def parse():
    return _load_module()._parse_creation_date


def test_same_digits_different_offsets_are_different_instants(parse):
    """THE REGRESSION PIN (goal check 1). Under the defect both of these collapsed
    to the identical naive datetime, because the offset was dropped unread."""
    minus_four = parse("2026-09-06T19:38:15.7987281-04:00")
    plus_zero = parse("2026-09-06T19:38:15.7987281+00:00")
    assert minus_four is not None and plus_zero is not None
    assert minus_four != plus_zero, (
        "identical wall-clock digits with different offsets parsed to the same "
        "instant -- the offset is being discarded again (g-115-9298)"
    )
    assert abs((minus_four - plus_zero).total_seconds()) == 4 * 3600


def test_same_instant_written_two_ways_compares_equal(parse):
    """The other half of outcome 1, and the half a naive 'just make them differ'
    fix would break: two strings naming the SAME instant must still be equal."""
    as_offset = parse("2026-09-06T19:38:15.7987281-04:00")
    as_utc = parse("2026-09-06T23:38:15.7987281+00:00")
    assert as_offset == as_utc


@pytest.mark.parametrize(
    "offset_hours,offset_text",
    [(-4, "-04:00"), (5.5, "+05:30"), (-8, "-08:00"), (13, "+13:00")],
)
def test_conversion_is_offset_agnostic(parse, offset_hours, offset_text):
    """Goal check 3: no fixed offset may be baked into the fix or this test. The
    delta must track WHICHEVER offset the string carries -- including a
    half-hour zone and a >12h zone, which a naive hour-only fix would mishandle."""
    carried = parse(f"2026-09-06T12:00:00.0000000{offset_text}")
    utc = parse("2026-09-06T12:00:00.0000000+00:00")
    assert (utc - carried).total_seconds() == pytest.approx(offset_hours * 3600)


def test_a_one_second_old_process_reads_about_one_second_old(parse):
    """Goal check 2: the newborn cooldown must hold. Build a creation stamp for
    ~1s ago in a NON-UTC zone and confirm the computed age is ~1s, not ~1s plus
    the offset. Under the defect this returned offset+1s, which is why
    MIN_PROCESS_AGE_SECONDS could never fire."""
    far_zone = datetime.timezone(datetime.timedelta(hours=-4))
    born_aware = datetime.datetime.now(far_zone) - datetime.timedelta(seconds=1)
    parsed = parse(born_aware.isoformat())
    assert parsed is not None
    age = (datetime.datetime.now() - parsed).total_seconds()
    assert 0 <= age < 60, (
        f"age {age:.2f}s for a 1-second-old process -- an offset is leaking into "
        "the age, so the newborn cooldown cannot fire (g-115-9298)"
    )


def test_degenerate_inputs_still_return_none(parse):
    """Goal outcome 3: the existing empty / None / garbage handling is correct and
    must survive the change."""
    for bad in ("", None, "not-a-date", "2026-13-45T99:99:99", 12345, [], {}):
        assert parse(bad) is None, f"expected None for {bad!r}"


def test_offsetless_input_is_unchanged(parse):
    """A string with no offset is already in the zone datetime.now() uses, so the
    conversion must be a no-op there rather than shifting it by the local offset."""
    assert parse("2026-09-06T19:38:15") == datetime.datetime(2026, 9, 6, 19, 38, 15)


def test_the_fix_is_present_in_source(parse):
    """Breadth guard: the behavioural tests above would also pass if someone
    reverted the fix on a box whose offset happens to be zero (the trap named in
    this file's docstring). Assert the conversion literally."""
    src = (_SCRIPTS / "stale-jobs-scan.py").read_text(encoding="utf-8")
    assert "dt.astimezone().replace(tzinfo=None)" in src, (
        "the offset conversion is gone from _parse_creation_date -- on a UTC box "
        "every other test in this file still passes, so this is the only assertion "
        "that catches the revert (g-115-9298)"
    )
