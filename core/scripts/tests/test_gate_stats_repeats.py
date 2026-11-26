"""gate-stats repeats_per_gate: records beside their distinct payloads and sessions.

A gate's block count alone cannot say whether it refused N writes or judged the same few
texts N times. Measured 2026-11-24 over one day on one box: the capability gate logged
1,596 blocks from 74 distinct payloads (one text 116 times), and 1,591 of them carried no
session id, so a sessionless sweep re-judging the same goals wrote nearly all of them. The
new section puts those counts beside the record count, and it counts a record with no
payload or no session as such, never dropping it (rb-5980).

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_gate_stats_repeats.py -q
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

SID_A = "aaaaaaaa-1111-2222-3333-444444444444"
SID_B = "bbbbbbbb-1111-2222-3333-444444444444"


def _load():
    path = SCRIPT_DIR / "gate-stats.py"
    spec = importlib.util.spec_from_file_location("gate_stats_repeats", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rec(gate, decision, payload_hash=None, session_id=None):
    rec = {"ts": "2026-11-24T00:00:00", "gate_id": gate, "decision": decision}
    if payload_hash is not None:
        rec["payload_hash"] = payload_hash
    if session_id is not None:
        rec["session_id"] = session_id
    return rec


def _repeats(firings, gate_filter=None):
    return _load()._build_stats(firings, [], gate_filter=gate_filter)["repeats_per_gate"]


def test_one_text_judged_again_and_again_reads_as_few_payloads():
    firings = [_rec("g", "block", "h1") for _ in range(5)]
    firings += [_rec("g", "block", h, SID_A) for h in ("h2", "h3", "h4")]
    cell = _repeats(firings)["g"]["block"]
    assert cell["records"] == 8
    assert cell["distinct_payloads"] == 4
    assert cell["top_payload_repeats"][0] == 5
    assert sorted(cell["top_payload_repeats"]) == [1, 1, 1, 5]


def test_sessions_are_counted_by_their_8_char_id_and_a_missing_one_is_kept():
    firings = [_rec("g", "block", "h1") for _ in range(4)]
    firings += [_rec("g", "block", "h2", SID_A), _rec("g", "block", "h3", SID_A),
                _rec("g", "block", "h4", SID_B)]
    cell = _repeats(firings)["g"]["block"]
    assert cell["no_session"] == 4
    assert cell["distinct_sessions"] == 2
    assert cell["top_sessions"] == {"aaaaaaaa": 2, "bbbbbbbb": 1}
    assert cell["records"] == cell["no_session"] + sum(cell["top_sessions"].values())


def test_a_record_with_no_payload_is_counted_not_dropped_or_made_distinct():
    firings = [_rec("g", "block"), _rec("g", "block"), _rec("g", "block", "h1")]
    cell = _repeats(firings)["g"]["block"]
    assert (cell["records"], cell["distinct_payloads"], cell["no_payload"]) == (3, 1, 2)
    assert cell["top_payload_repeats"] == [1]


def test_each_gate_and_decision_is_its_own_cell():
    firings = [_rec("g", "block", "h1"), _rec("g", "noop", "h1"), _rec("g", "noop", "h1"),
               _rec("other", "block", "h9")]
    rep = _repeats(firings)
    assert rep["g"]["block"]["records"] == 1
    assert rep["g"]["noop"]["records"] == 2 and rep["g"]["noop"]["distinct_payloads"] == 1
    assert rep["other"]["block"]["records"] == 1
    assert set(_repeats(firings, gate_filter="g")) == {"g"}
