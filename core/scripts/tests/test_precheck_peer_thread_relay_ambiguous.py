"""cmd_peer_thread_relay names its ambiguous rows (, the remainder of ).

The ambiguous branch of the summary was a bare count, so a reader could not tell WHICH peer-thread
goals needed the qualified `<agent>@<env-id>` form; the rows (goal_id, title, peer_agent, reason)
sat only in the JSON result. The summary now carries `<goal-id> [<tag>]` for each row, capped at
6 like the undelivered branch, and still does when undelivered rows exist too. Every key of the
result is unchanged.

Hermetic: the sweep script is replaced by a canned JSON answer, nothing is read from a store.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
_spec = importlib.util.spec_from_file_location("precheck_eval", SCRIPT_DIR / "precheck-eval.py")
pe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pe)

RESULT_KEYS = {"subcommand", "flags", "summary", "undelivered", "ambiguous", "peer_acked",
               "closed_acked", "scanned", "status_keyed_control"}


def _amb(goal_id, tag, peer="zeta"):
    return {"goal_id": goal_id, "title": "[%s] relay the reply" % tag if tag else "relay the reply",
            "peer_agent": peer, "reason": "name is both local and a peer's"}


def _run(monkeypatch, **data):
    payload = {"undelivered": [], "ambiguous": [], "scanned": 3}
    payload.update(data)
    monkeypatch.setattr(pe, "_run_script", lambda argv, **kw: (json.dumps(payload), "", 0))
    return pe.cmd_peer_thread_relay(None, {}, None)


def test_the_ambiguous_summary_names_the_row_and_its_tag(monkeypatch):
    """The  shape: one ambiguous row, tag Zeta."""
    res = _run(monkeypatch, ambiguous=[_amb("g-115-13371", "Zeta")])
    assert "1 ambiguous peer-thread name(s)" in res["summary"]
    assert "g-115-13371 [Zeta]" in res["summary"], res["summary"]
    assert res["flags"] == ["peer_thread_ambiguous"]


def test_the_ambiguous_rows_are_named_when_undelivered_rows_exist_too(monkeypatch):
    und = [{"goal_id": "g-115-20000", "age_days": 2.0}]
    res = _run(monkeypatch, undelivered=und, ambiguous=[_amb("g-115-13371", "Zeta")])
    assert "g-115-20000" in res["summary"] and "never relayed" in res["summary"]
    assert "g-115-13371 [Zeta]" in res["summary"], res["summary"]
    assert res["flags"] == ["peer_thread_unrelayed", "peer_thread_ambiguous"]


def test_the_names_are_capped_at_six(monkeypatch):
    rows = [_amb("g-115-%d" % (30000 + i), "T%d" % i) for i in range(8)]
    res = _run(monkeypatch, ambiguous=rows)
    assert "8 ambiguous peer-thread name(s)" in res["summary"]
    assert "g-115-30005 [T5]" in res["summary"]
    assert "g-115-30006" not in res["summary"]


@pytest.mark.parametrize("row,expect", [
    (_amb("g-1-1", None, peer="echo"), "g-1-1 [echo]"),
    ({"goal_id": "g-1-2", "title": "no bracket at all"}, "g-1-2 [?]"),
    ({"goal_id": "g-1-3", "title": "[ ] empty tag", "peer_agent": "foxtrot"}, "g-1-3 [foxtrot]"),
])
def test_a_row_without_a_usable_bracket_tag_falls_back(monkeypatch, row, expect):
    assert expect in _run(monkeypatch, ambiguous=[row])["summary"]


def test_every_result_key_is_unchanged_and_the_clean_branch_too(monkeypatch):
    amb = _run(monkeypatch, ambiguous=[_amb("g-115-13371", "Zeta")])
    assert set(amb) == RESULT_KEYS
    assert amb["ambiguous"] == [_amb("g-115-13371", "Zeta")]
    clean = _run(monkeypatch)
    assert set(clean) == RESULT_KEYS
    assert clean["summary"] == "clean — all 3 inbound peer-thread goal(s) have a relay post"
