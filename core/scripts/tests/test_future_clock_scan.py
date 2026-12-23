"""test_future_clock_scan.py -- both controls for the future-clock detector (, guard-1790).

POSITIVE: the 2026-11-04 groom evidence strings (probe times 10:35 to 10:41Z while date -u read 10:33:56Z) must flag.
NEGATIVE: a deadline phrase (slots free 11-04 14:00:33, resolves_by 2026-11-09T23:59:59) must not.
SCHEDULE WORDS (g-115-16874): each adopted word hides the time right after it and a paired control with "at" in its
place flags; a longer word or a clause further back hides nothing. DATES: a date after the time on another day skips it,
and a date naming the row's own day keeps the time from wrapping past midnight.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from datetime import datetime
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = CORE_SCRIPTS / "future-clock-scan.py"
_spec = importlib.util.spec_from_file_location("future_clock_scan", SCRIPT)
fcs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fcs)

NOW = datetime(2026, 11, 4, 10, 33, 56)


def test_groom_evidence_strings_flag():
    for t in ("10:35Z", "10:38Z", "10:41Z"):
        assert fcs.future_clock_tokens(f"Probe {t} read the queue", NOW) == [t[:-1]], t


def test_deadline_phrases_do_not_flag():
    assert fcs.future_clock_tokens("slots free 11-04 14:00:33", NOW) == []
    assert fcs.future_clock_tokens("resolves_by 2026-11-09T23:59:59", NOW) == []
    assert fcs.future_clock_tokens("fires at 11:30 tomorrow", NOW) == []


@pytest.mark.parametrize("ts, text", [
    (datetime(2026, 11, 25, 12, 33, 41), "build 1a2b3c; planned stop 12:59:17Z; monitoring"),
    (datetime(2026, 11, 27, 7, 17, 56), "background task 7, ends by itself about 09:10Z."),
    (datetime(2026, 10, 25, 18, 34, 8), "(about 17 calls/min), expected end ~20:15Z"),
    (datetime(2026, 11, 3, 23, 10, 17), "post step 5 (expected about 00:30Z"),
    (datetime(2026, 11, 7, 4, 22, 4), "Net re-armed to 05:22Z"),
], ids=["planned", "ends-by", "expected", "paren-expected", "armed-to"])
def test_stated_schedules_do_not_flag(ts, text):
    # one case per word adopted from a replay of the filing boxes' diaries ()
    assert fcs.future_clock_tokens(text, ts) == []


def test_a_longer_word_or_a_record_phrase_does_not_hide_a_typed_time():
    for t in ("unplanned restart seen 10:41Z", "an unexpected exit at 10:41Z",
              "net re-armed at 10:41Z", "read it about 10:41Z"):
        assert fcs.future_clock_tokens(t, NOW) == ["10:41"], t


def test_typed_ahead_reads_still_flag():
    # shapes of the typed-ahead rows the cadence pass has filed ( outcome 2)
    for ts, text, tok in (
        (datetime(2026, 11, 21, 12, 18, 48), "verified: health read 2026-11-21 ~12:25Z. Stage 1", "12:25"),
        (datetime(2026, 11, 21, 13, 7, 40), "verified: police fire 98 (agent-a, box-5, 2026-11-21 13:10Z): (a) verdict", "13:10"),
        (datetime(2026, 11, 21, 13, 12, 28), "OUTCOME 1: MET - lean unit (agent-a, box-5, 2026-11-21 ~13:15Z): probe", "13:15"),
        (datetime(2026, 11, 23, 13, 20, 33), "schema read (13:22Z): the per-creator cap groups cells", "13:22"),
        (datetime(2026, 11, 23, 13, 24, 27), "schema read 3 (13:40Z): Stage 1 candidate build", "13:40"),
    ):
        assert fcs.future_clock_tokens(text, ts) == [tok], text


def test_past_and_current_times_do_not_flag():
    assert fcs.future_clock_tokens("probe 10:33Z and 10:34:30Z and 09:12", NOW) == []


def test_replay_counts_flagged_over_scanned(tmp_path):
    rows = [{"timestamp": "2026-11-04T10:33:56", "content": "Probe 10:41Z"},
            {"timestamp": "2026-11-04T10:33:56", "content": "slots free 11-04 14:00:33"},
            {"timestamp": "2026-11-04T10:33:56", "content": "nothing typed"},
            {"timestamp": "2025-01-01T00:00:00", "content": "Probe 00:07Z"}]
    p = tmp_path / "rows.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    total, flagged, _ = fcs.replay(p, 7, "timestamp", "content", now=datetime(2026, 11, 5))
    assert (total, flagged) == (3, 1)
    r = subprocess.run([sys.executable, str(SCRIPT), "--replay", str(p), "--days", "36500"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and '"rows_scanned": 4' in r.stdout and '"rows_flagged": 2' in r.stdout


def test_replay_accepts_a_json_array(tmp_path):
    p = tmp_path / "rows.json"
    p.write_text(json.dumps([{"timestamp": "2026-11-04T10:33:56", "content": "Probe 10:41Z"}]), encoding="utf-8")
    total, flagged, _ = fcs.replay(p, 7, "timestamp", "content", now=datetime(2026, 11, 5))
    assert (total, flagged) == (1, 1)


# ── the ahead bound and the midnight rollover () ─────────────────

def test_last_nights_time_cited_just_after_midnight_does_not_flag():
    # a diary row written 00:09:52 that cites a merge at 23:37:55 the evening before
    ts = datetime(2026, 11, 19, 0, 9, 52)
    assert fcs.future_clock_tokens("the merge (105dfb024ada, 23:37:55Z) is verified", ts) == []


def test_a_time_just_after_midnight_typed_before_it_flags():
    ts = datetime(2026, 11, 19, 23, 50, 0)
    assert fcs.future_clock_tokens("Probe 00:10Z read the queue", ts) == ["00:10"]


def test_the_ahead_bound_is_inclusive_and_a_schedule_beyond_it_does_not_flag():
    ts = datetime(2026, 11, 4, 10, 0, 0)
    assert fcs.future_clock_tokens("at 11:59:59", ts) == ["11:59:59"]
    assert fcs.future_clock_tokens("at 12:00:00", ts) == ["12:00:00"]
    assert fcs.future_clock_tokens("at 12:00:01", ts) == []


def test_a_hit_carries_the_text_around_the_token_and_the_row_identity():
    text = "x" * 300 + " Probe 10:41Z read the queue " + "y" * 300
    rows = [{"timestamp": "2026-11-04T10:33:56", "content": text, "goal_id": "g-1-1"}]
    total, flagged, hits = fcs.scan_rows(rows, 1, "timestamp", "content", now=datetime(2026, 11, 4, 12))
    assert (total, flagged) == (1, 1)
    assert hits[0]["tokens"] == ["10:41"] and hits[0]["goal_id"] == "g-1-1"
    assert hits[0]["ts"] == "2026-11-04T10:33:56"
    assert "Probe 10:41Z" in hits[0]["context"] and len(hits[0]["context"]) <= 145


# ── schedule words and date guards () ────────────────────────────

# (word, a row text that states a schedule with it, the same text with "at" in the word's place). NOW is 10:33:56, so
# 10:41 is 7 minutes ahead: the control shows the time itself flags and only the word hides it.
_SCHEDULE_CASES = [
    ("by", "hold the lane by 10:41Z", "hold the lane at 10:41Z"),
    ("before", "do not merge before 10:41Z", "do not merge at 10:41Z"),
    ("floor", "time floor 10:41Z", "time at 10:41Z"),
    ("ends", "the run ends 10:41Z", "the run at 10:41Z"),
    ("start", "billed run start 10:41Z", "billed run at 10:41Z"),
    ("starts", "the probe starts 10:41Z", "the probe at 10:41Z"),
    ("cap", "time cap 10:41Z", "time at 10:41Z"),
    ("ceiling", "teardown ceiling 10:41Z", "teardown at 10:41Z"),
    ("opens", "the gate opens 10:41Z", "the gate at 10:41Z"),
    ("expires", "the hold expires 10:41Z", "the hold at 10:41Z"),
    ("owed", "the reply is owed 10:41Z", "the reply is at 10:41Z"),
    ("waiting for", "still waiting for 10:41Z", "still at 10:41Z"),
    ("waits for", "the sweep waits for 10:41Z", "the sweep at 10:41Z"),
]


@pytest.mark.parametrize("word, stated, control", _SCHEDULE_CASES, ids=[c[0] for c in _SCHEDULE_CASES])
def test_a_schedule_word_hides_the_time_after_it_and_the_control_flags(word, stated, control):
    assert word in fcs.SCHEDULE_WORDS
    assert not any(w in stated.lower() for w in fcs.DEADLINE_WORDS), "an older word would hide it, not this one"
    assert fcs.future_clock_tokens(stated, NOW) == [], stated
    assert fcs.future_clock_tokens(control, NOW) == ["10:41"], control


@pytest.mark.parametrize("text", ["ends about 10:41Z", "by ~10:41Z", "start-by 10:41Z", "waiting for the 10:41Z tick",
                                  "Start-By 10:41Z"])
def test_a_schedule_word_reaches_over_an_approximation_or_an_article(text):
    assert fcs.future_clock_tokens(text, NOW) == [], text


@pytest.mark.parametrize("text", [
    "the run started 10:41Z", "it showed 10:41Z", "on standby 10:41Z", "restart 10:41Z",
    "the sweep depends 10:41Z", "capped at 10:41Z", "bypass 10:41Z", "claimed_by 10:41Z", "beforehand 10:41Z",
    "the gate reopens 10:41Z",
])
def test_a_longer_word_does_not_hide_a_typed_time(text):
    # whole words only: started, showed, standby, restart, depends, capped, bypass, claimed_by, beforehand, reopens
    assert fcs.future_clock_tokens(text, NOW) == ["10:41"], text


def test_the_reach_of_a_schedule_word_is_a_few_characters_not_a_clause():
    reach = fcs.SCHEDULE_REACH
    assert fcs.future_clock_tokens("by" + " " * reach + "10:41Z", NOW) == []
    assert fcs.future_clock_tokens("by" + " " * (reach + 1) + "10:41Z", NOW) == ["10:41"]
    # the agent of a sentence is not a deadline
    assert fcs.future_clock_tokens("verified by hand at 10:41Z", NOW) == ["10:41"]
    assert fcs.future_clock_tokens("written by zeta at 10:41Z", NOW) == ["10:41"]


def test_bare_at_about_to_and_tilde_are_not_schedule_words():
    # each also introduces a time typed from estimate: the 21-day replay found typed-ahead rows after "at" 6, "to" 3
    # and "about" 1 ()
    assert not {"at", "about", "to", "~"} & set(fcs.SCHEDULE_WORDS)


@pytest.mark.parametrize("text", [
    "milestone 10:41Z: probe read the queue",
    "10:41Z gate: read the queue",
    "owner seat 10:41Z: reply posted",
    "heartbeat 10:41Z: alive",
    "still-mine read at 10:41 held",
    "gate unchanged at 10:41Z",
    "still holding at ~10:41Z",
    "unit 10:35Z to 10:41Z",
    "milestone 3 (about 10:41Z)",
])
def test_typed_ahead_shapes_from_the_replay_still_flag(text):
    # the shapes the 21-day replay classified as typed from estimate (): none may end up hidden
    assert "10:41" in fcs.future_clock_tokens(text, NOW), text


def test_a_date_after_the_time_that_names_another_day_does_not_flag():
    ts = datetime(2026, 12, 12, 12, 25, 0)
    assert fcs.future_clock_tokens("the unpatched sequencer rebuilt at 12:41Z 2026-12-10 reproduces", ts) == []
    assert fcs.future_clock_tokens("the unpatched sequencer rebuilt at 12:41Z reproduces", ts) == ["12:41"]


def test_a_date_after_the_time_naming_the_rows_own_day_pins_it_to_that_day():
    # a row written 23:59:44 citing a read at 01:13 that morning: without the date the time wraps to 73 minutes ahead
    ts = datetime(2026, 11, 30, 23, 59, 44)
    assert fcs.future_clock_tokens("saved with Disabled=true (read 01:13Z)' on 2026-11-30.", ts) == []
    assert fcs.future_clock_tokens("saved with Disabled=true (read 01:13Z)'.", ts) == ["01:13"]
    # on that day and later in it, a date after the time hides nothing
    assert fcs.future_clock_tokens("rebuilt at 12:41Z 2026-12-10", datetime(2026, 12, 10, 12, 30, 0)) == ["12:41"]


def test_a_date_before_the_time_naming_the_rows_own_day_pins_it_to_that_day():
    ts = datetime(2026, 11, 19, 23, 50, 0)
    assert fcs.future_clock_tokens("Probe 2026-11-19 00:10Z read the queue", ts) == []
    assert fcs.future_clock_tokens("Probe 00:10Z read the queue", ts) == ["00:10"]
    assert fcs.future_clock_tokens("Kept 2026-11-19 23:57Z: note", ts) == ["23:57"]


def test_a_short_date_after_the_time_is_not_read_as_a_date():
    # "10:41 05-10 min" is a count range: only a full ISO date after a time qualifies it
    assert fcs.future_clock_tokens("read at 10:41 05-10 min later", NOW) == ["10:41"]


# ── Lane M: the cadence call site () ─────────────────────────────

_hk_spec = importlib.util.spec_from_file_location("housekeeping_tick_lane_m", CORE_SCRIPTS / "housekeeping-tick.py")
hk = importlib.util.module_from_spec(_hk_spec)
_hk_spec.loader.exec_module(hk)

_ROWS = [{"timestamp": "2026-11-04T10:33:56", "content": "Probe 10:41Z"},
         {"timestamp": "2026-11-04T10:33:56", "content": "slots free 11-04 14:00:33"},
         {"timestamp": "2026-11-04T10:33:56", "content": "nothing typed"}]


def test_lane_m_reports_scanned_flagged_and_a_sample():
    out = hk.run_lane_m({"future_clock_window_hours": 24}, rows_fn=lambda: _ROWS, now=datetime(2026, 11, 5))
    assert (out["verdict"], out["rows_scanned"], out["rows_flagged"]) == ("flagged", 3, 1)
    assert out["sample"][0]["tokens"] == ["10:41"]
    assert out["feeds"] == {"diary": {"rows_scanned": 3, "rows_flagged": 1}}


def test_lane_m_clean_when_no_row_flags():
    out = hk.run_lane_m({"future_clock_window_hours": 24}, rows_fn=lambda: _ROWS[1:], now=datetime(2026, 11, 5))
    assert (out["verdict"], out["rows_scanned"], out["rows_flagged"]) == ("clean", 2, 0)


def test_lane_m_is_off_at_zero_and_skips_under_pytest_without_rows():
    assert hk.run_lane_m({"future_clock_window_hours": 0})["verdict"] == "disabled"
    assert hk.run_lane_m({"future_clock_window_hours": 24})["verdict"] == "skipped-under-pytest"


def test_lane_m_names_a_failed_read_as_error_not_clean():
    def boom():
        raise RuntimeError("wrapper down")
    out = hk.run_lane_m({"future_clock_window_hours": 24}, rows_fn=boom)
    assert out["verdict"] == "error" and out["skipped"] == "error" and "wrapper down" in out["error"]


def test_lane_m_is_registered_in_the_tick_defaults_and_the_shipped_config():
    assert hk.DEFAULTS["future_clock_window_hours"] == 24
    cfg = (CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8")
    assert "future_clock_window_hours: 24" in cfg


# ── Lane M's second feed: the grooming ledger's notes () ──────────

_LEDGER = [{"timestamp": "2026-11-04T10:33:56", "content": "Probe 10:38Z read the queue", "goal_id": "g-9-9"},
           {"timestamp": "2026-11-04T10:33:56", "content": "kept; resolves_by 2026-11-09T23:59:59"}]
_NOW = datetime(2026, 11, 5)


def _boom():
    raise RuntimeError("ledger wrapper down")


def _fake_run(stdout, rc=0, stderr="", seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, rc, stdout, stderr)
    return run


def test_lane_m_scans_the_ledger_beside_the_diary_and_reports_each_feed():
    out = hk.run_lane_m({"future_clock_window_hours": 24}, rows_fn=lambda: _ROWS,
                        ledger_rows_fn=lambda: _LEDGER, now=_NOW)
    assert (out["verdict"], out["rows_scanned"], out["rows_flagged"]) == ("flagged", 5, 2)
    assert out["feeds"] == {"diary": {"rows_scanned": 3, "rows_flagged": 1},
                            "groom_ledger": {"rows_scanned": 2, "rows_flagged": 1}}
    assert {s["feed"] for s in out["sample"]} == {"diary", "groom_ledger"}
    assert [s["goal_id"] for s in out["sample"] if s["feed"] == "groom_ledger"] == ["g-9-9"]


def test_lane_m_a_failed_feed_is_named_and_does_not_hide_the_other():
    out = hk.run_lane_m({"future_clock_window_hours": 24}, rows_fn=lambda: _ROWS,
                        ledger_rows_fn=_boom, now=_NOW)
    assert (out["verdict"], out["rows_flagged"]) == ("flagged", 1)
    assert out["skipped"] == "error" and "groom_ledger: ledger wrapper down" in out["error"]
    assert out["feeds"]["groom_ledger"] == {"error": "ledger wrapper down"}
    clean = hk.run_lane_m({"future_clock_window_hours": 24}, rows_fn=lambda: _ROWS[1:],
                          ledger_rows_fn=_boom, now=_NOW)
    assert clean["verdict"] == "error", "a clean feed beside a dead one is not a clean lane"


def test_lane_m_under_pytest_runs_only_the_feeds_it_was_handed():
    out = hk.run_lane_m({"future_clock_window_hours": 24}, ledger_rows_fn=lambda: _LEDGER, now=_NOW)
    assert list(out["feeds"]) == ["groom_ledger"]


def test_ledger_feed_keeps_the_typed_note_only_and_asks_for_the_whole_window(monkeypatch):
    page = {"truncated": False, "matched": 3, "rows": [
        {"ts": "2026-11-04T10:33:56", "goal_id": "g-1-1", "verdict": "keep", "evidence": {"note": "Probe 10:41Z"}},
        {"ts": "2026-11-04T10:34:00", "goal_id": "g-1-2", "verdict": "close-moot",
         "evidence": {"outcome_note": "copied from the goal record: 10:41Z"}},
        {"ts": "2026-11-04T10:35:00", "goal_id": "g-1-3", "verdict": "keep", "evidence": "not a dict"}]}
    cmds = []
    monkeypatch.setattr(hk, "subprocess", types.SimpleNamespace(run=_fake_run(json.dumps(page), seen=cmds)))
    rows = hk._ledger_rows_via_wrapper("2026-11-03T10:33:56")
    assert rows == [{"timestamp": "2026-11-04T10:33:56", "content": "Probe 10:41Z", "goal_id": "g-1-1"}]
    assert cmds[0][-4:] == ["--since", "2026-11-03T10:33:56", "--limit", "200000"]


@pytest.mark.parametrize("stdout,rc", [
    (json.dumps({"truncated": True, "matched": 9, "rows": []}), 0),
    (json.dumps({"rows": []}), 0),
    ("", 1)])
def test_ledger_feed_names_a_cut_short_page_or_a_failed_wrapper_as_an_error(monkeypatch, stdout, rc):
    monkeypatch.setattr(hk, "subprocess", types.SimpleNamespace(run=_fake_run(stdout, rc)))
    with pytest.raises(RuntimeError):
        hk._ledger_rows_via_wrapper("2026-11-03T10:33:56")
