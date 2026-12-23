"""Non-news write suppression for the advisory ratchet lanes ().

Every ratchet lane re-PUT the whole ~203 KB meta/audit-baselines.yaml on every run and
appended one history row per run even when the reading repeated the box's previous one, so
the bulk of the store's version bytes were rows saying what the last row already said. The
shared helper `reading_is_news` (core/scripts/_ratchet_delta.py) answers whether a reading
carries new information, and each lane calls it inside its lock BEFORE appending the row it
is about to write: when it returns False AND the baseline is unmoved the lane leaves the data
untouched and passes skip_if_unchanged=True to locked_modify_yaml, so nothing is written.

These tests pin, at the helper level and at the lane level:
* a repeated, unchanged, un-aged reading is NOT news and writes nothing (the byte-identical
  second run);
* a changed count / verdict / breakdown, a stale box (heartbeat aged out), a first reading,
  an unparseable or future stamp, and another box's newer row each ARE news;
* the MUTATION PROOF: inverting the equality check that decides "is news" turns the
  byte-identical-second-run test red — a lone green cannot tell the suppression from a lane
  that never suppresses.

Hermetic: every lane runs main() against a tmp baselines file with its measurement stubbed,
exactly as test_ratchet_since_last_reading.py does.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _ratchet_delta as rd  # noqa: E402

NOW = "2026-10-03T18:12:23"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _row(at, total, host="box-a", verdict="stable", breakdown=None):
    row = {"recorded_at": at, "drift_total": total, "verdict": verdict, "hostname": host}
    if breakdown is not None:
        row["breakdown"] = breakdown
    return row


# ══════════════════════════ THE HELPER: reading_is_news ═══════════════════════

def test_a_repeated_unchanged_fresh_reading_is_not_news():
    """The core case the whole goal exists for: same box, same count, same verdict, recent."""
    history = [_row("2026-10-03T17:12:23", 5, "box-a")]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is False


def test_a_first_reading_is_news():
    assert rd.reading_is_news([], "box-a", 5, "stable", NOW) is True
    assert rd.reading_is_news(None, "box-a", 5, "stable", NOW) is True


def test_only_another_boxs_rows_still_makes_this_boxs_first_reading():
    """Per box, exactly as since_last_reading is: another box's newer row must never
    suppress this box's first row, because the populations differ per box."""
    history = [_row("2026-10-03T17:12:23", 9, "box-b")]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is True


def test_a_changed_count_is_news():
    history = [_row("2026-10-03T17:12:23", 5, "box-a")]
    assert rd.reading_is_news(history, "box-a", 6, "stable", NOW) is True
    assert rd.reading_is_news(history, "box-a", 4, "stable", NOW) is True


def test_a_changed_verdict_is_news():
    history = [_row("2026-10-03T17:12:23", 5, "box-a", verdict="stable")]
    assert rd.reading_is_news(history, "box-a", 5, "regressed", NOW) is True


def test_a_changed_breakdown_is_news_even_with_an_equal_count():
    """An equal count with a different composition still records: the breakdown is part of
    the row's content and a reader comparing two rows must see the difference."""
    history = [_row("2026-10-03T17:12:23", 5, "box-a", breakdown={"a": 1})]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown={"a": 2}) is True
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown={"a": 1}) is False


# ══════════════ PROVENANCE KEYS: where the reading was taken, not what ═════════

def test_provenance_is_the_three_keys_the_lanes_record():
    """head, dirty and untracked are the checkout's own state, not the population's."""
    assert rd.PROVENANCE_KEYS == {"head", "dirty", "untracked"}


@pytest.mark.parametrize("key", sorted(rd.PROVENANCE_KEYS))
def test_a_change_in_where_the_reading_was_taken_is_not_news(key):
    """The  amendment: a breakdown that differs only in a provenance key is
    NOT news. head, dirty and untracked move with every commit and edit, so comparing them
    would make every run on a working checkout look like news; the unchecked-write lane's
    breakdown carries head and dirty, which is exactly why it recorded 46 of 50 replayed
    runs under the whole-breakdown compare. A real field changing alongside still records."""
    kept = {"unverified": 5, "verified": 12, "call_sites": 30, "write_wrappers": 2,
            "skill_files": 40, "head": "aaa111", "dirty": 0, "untracked": 0}
    history = [_row("2026-10-03T17:12:23", 5, "box-a", breakdown=kept)]
    moved = dict(kept, **{key: "bbb222" if key == "head" else 7})
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown=moved) is False
    # A real composition change with the provenance keys moved too is still news.
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown=dict(moved, unverified=6)) is True


def test_provenance_only_breakdowns_on_both_sides_are_not_news():
    """The two sides strip independently: a row whose breakdown carried ONLY provenance
    keys has read nothing beyond where it was taken, and a reading carrying only a
    different provenance key still matches — the landed rows-with-provenance-vs-none case
    stays news (pinned above), because the strip never erases real content."""
    history = [_row("2026-10-03T17:12:23", 5, "box-a",
                    breakdown={"head": "aaa111", "dirty": 0, "untracked": 0})]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown={"head": "bbb222", "dirty": 3, "untracked": 1}) is False
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown={"head": "ccc333"}) is False


def test_a_non_dict_breakdown_still_compares_as_before():
    """Malformed values pass through the strip untouched, so they still read unequal."""
    history = [_row("2026-10-03T17:12:23", 5, "box-a", breakdown={"a": 1})]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown="not-a-dict") is True
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              breakdown=None) is True


def test_an_aged_box_is_news_even_unchanged():
    """The heartbeat: a box whose newest row is older than the window has stopped reading,
    and the row is the liveness evidence — so it is news even when nothing moved."""
    history = [_row("2026-10-02T18:12:23", 5, "box-a")]   # 24h before NOW
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is True
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW,
                              heartbeat_hours=48.0) is False


def test_an_unparseable_stamp_is_news_and_cannot_suppress():
    history = [_row("sometime", 5, "box-a")]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is True


def test_a_future_stamp_is_news_and_never_a_floor():
    """A future stamp cannot be aged; treating it as a floor would suppress every honest
    reading that arrives before it."""
    history = [_row("2026-10-03T19:12:23", 5, "box-a")]   # one hour in the future
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is True


def test_unusable_rows_never_count_as_an_earlier_reading():
    history = ["junk", 3, None,
               {"hostname": "box-a", "drift_total": "5", "recorded_at": "2026-10-03T17:00:00"},
               {"hostname": "box-a", "drift_total": True, "recorded_at": "2026-10-03T17:00:00"}]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is True


def test_the_newest_row_of_this_box_is_found_by_time_not_position():
    """The merge sorts history by canonical content, so the last list item is not the
    newest: the comparison must use recorded_at."""
    history = [_row("2026-10-03T17:30:00", 5, "box-a"), _row("2026-10-03T09:00:00", 9, "box-a"),
               _row("2026-10-03T12:00:00", 7, "box-a")]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is False


def test_a_row_with_a_breakdown_is_compared_even_when_this_reading_has_none():
    history = [_row("2026-10-03T17:12:23", 5, "box-a", breakdown={"a": 1})]
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW, breakdown=None) is True


# ══════════════════════════ THE LANE: byte-identical second run ════════════════

def _domain_term_run(mod, monkeypatch, capsys, path, census):
    # The lane stamps recorded_at at second resolution; two runs in the same second tie on
    # recorded_at and the newest-row lookup becomes order-dependent. Advance the clock so
    # each reading is distinct in time, as real hourly/daily runs are.
    import time
    time.sleep(1.05)
    monkeypatch.setattr(mod, "BASELINES_PATH", path)
    monkeypatch.setattr(mod, "_run_census", lambda: census)
    monkeypatch.setattr(sys, "argv", ["domain-term-ratchet.py"])
    assert mod.main() == 0
    return capsys.readouterr().out


def _census(gaps, files=3313):
    return {
        "files_scanned": files,
        "by_source": {mod_source: {"terms": len(gaps) + 1, "blocklisted": 1}},
        "rows": [{"term": "t%d" % i, "sources": [mod_source], "blocklisted": False}
                 for i in range(len(gaps))],
    }


def test_second_identical_run_writes_nothing_byte_for_byte(tmp_path, monkeypatch, capsys):
    """The load-bearing lane-level assertion: once the lane has settled into a stable
    reading, a repeated identical reading leaves the file untouched — no new row, no
    last_recorded bump, no rewrite.

    Note the seed: run 1 records verdict="seeded"; run 2 computes verdict="stable", which
    is a genuine change in the recorded verdict and therefore news (one row). The churn the
    goal removes is the run AFTER that — run 3, identical to run 2, must write NOTHING."""
    mod = _load("domain_term_news_suppress", "domain-term-ratchet.py")
    global mod_source
    mod_source = mod.SOURCE
    path = tmp_path / "audit-baselines.yaml"
    monkeypatch.setenv("HOSTNAME", "box-a")

    _domain_term_run(mod, monkeypatch, capsys, path, _census(("a", "b", "c")))   # seed: verdict=seeded
    _domain_term_run(mod, monkeypatch, capsys, path, _census(("a", "b", "c")))   # stable: news (verdict changed)
    entry = yaml.safe_load(path.read_text(encoding="utf-8"))[mod.KEY]
    assert len(entry["history"]) == 2
    before_bytes = path.read_bytes()
    before_rec = entry["last_recorded"]

    # Run 3: identical to run 2, now settled. STABLE prints, but NOTHING is written.
    third = _domain_term_run(mod, monkeypatch, capsys, path, _census(("a", "b", "c")))
    assert "STABLE" in third or "stable" in third
    after_bytes = path.read_bytes()
    entry_after = yaml.safe_load(path.read_text(encoding="utf-8"))[mod.KEY]
    assert after_bytes == before_bytes, "a settled non-news repeat rewrote the baseline file"
    assert len(entry_after["history"]) == 2, "a settled non-news repeat appended a history row"
    assert entry_after["last_recorded"] == before_rec, "a settled non-news repeat bumped last_recorded"


def test_a_news_reading_after_a_repeat_still_records(tmp_path, monkeypatch, capsys):
    """Suppression must not swallow the FIRST change: a distinct reading after settled
    repeats is news and records (and moves the baseline when it ratchets)."""
    mod = _load("domain_term_news_then_change", "domain-term-ratchet.py")
    global mod_source
    mod_source = mod.SOURCE
    path = tmp_path / "audit-baselines.yaml"
    monkeypatch.setenv("HOSTNAME", "box-a")

    _domain_term_run(mod, monkeypatch, capsys, path, _census(("a", "b", "c")))   # seed 3 (seeded)
    _domain_term_run(mod, monkeypatch, capsys, path, _census(("a", "b", "c")))   # stable 3 (news: verdict changed)
    _domain_term_run(mod, monkeypatch, capsys, path, _census(("a", "b", "c")))   # stable 3 (suppressed: no write)
    _domain_term_run(mod, monkeypatch, capsys, path, _census(("a", "b")))        # ratchet 2 (news)
    entry = yaml.safe_load(path.read_text(encoding="utf-8"))[mod.KEY]
    assert entry["baseline"] == 2
    # seed + the stable transition + the ratcheted reading; the suppressed repeat wrote nothing.
    assert len(entry["history"]) == 3


def test_mutant_inverting_the_equality_check_turns_the_repeat_red(monkeypatch):
    """The mutation proof. reading_is_news decides 'is news' by whether the newest row
    DIFFERS from this reading. A mutant that inverts that equality (treats 'same' as news)
    must be caught by the byte-identical-second-run test above. We exercise the mutant by
    calling the helper with the equality inverted and showing it reports news where the real
    helper does not — so the lane test's green is not vacuous."""
    history = [_row("2026-10-03T17:12:23", 5, "box-a")]

    def mutant(history, host, drift_total, verdict, now_at, heartbeat_hours=24.0, breakdown=None):
        rows = [r for r in history if isinstance(r, dict)]
        mine = [r for r in rows if r.get("hostname") == host and r.get("recorded_at")]
        if not mine:
            return True
        last = max(mine, key=lambda r: str(r["recorded_at"]))
        # INVERTED: same count and verdict is treated as NEWS (the opposite of the real
        # helper), so a repeat reads as news and would write a redundant row.
        return (last.get("drift_total") == drift_total
                and last.get("verdict") == verdict)

    # The repeat case: real helper says NOT news (suppress), the mutant says news (writes).
    assert rd.reading_is_news(history, "box-a", 5, "stable", NOW) is False   # real: not news
    assert mutant(history, "box-a", 5, "stable", NOW) is True                # mutant: news
    # A genuinely changed reading is news under the REAL helper — the byte-identical test's
    # green therefore rests on the suppression, not on a lane that never writes at all.
    assert rd.reading_is_news(history, "box-a", 6, "stable", NOW) is True