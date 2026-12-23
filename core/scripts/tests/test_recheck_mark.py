"""Tests for recheck-mark.py (precheck 0.5k re-fire disposal). Injected query and append."""
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("rm", HERE.parent / "recheck-mark.py")
rm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rm)

TODAY = date(2026, 12, 19)


class Store:
    def __init__(self, status="pending", claimed_by=None, note="", rc=0):
        self.row = {"id": "g-115-10165", "source": "world", "status": status, "claimed_by": claimed_by,
                    "progress_note": note}
        self.rc, self.appends = rc, []

    def query(self, goal_id, source):
        return dict(self.row)

    def append(self, source, goal_id, sentinel, line):
        self.appends.append((source, goal_id, sentinel, line))
        if self.rc == 0:
            self.row["progress_note"] += ("\n" if self.row["progress_note"] else "") + line + f" [appended:{sentinel}]"
        return self.rc, "", "refused"


def test_appends_a_word_first_line_and_reports_the_lift():
    s = Store(note="census re-fired [recheck:alpha 2026-12-17]: no delta")
    res = rm.mark("g-115-10165", "unchecked-write-ratchet", "no delta", agent="bravo", today=TODAY,
                  query=s.query, append=s.append)
    assert s.appends == [("world", "g-115-10165", "recheck-bravo-20261219",
                          "unchecked-write-ratchet re-fired [recheck:bravo 2026-12-19]: no delta")]
    assert res["appended"] and res["marker_seen"]
    assert res["agents_in_window"] == ["alpha", "bravo"] and res["lift_eligible"] is True


def test_single_agent_is_not_a_lift():
    s = Store()
    res = rm.mark("g-115-10165", "census", "count 41 -> 43", agent="bravo", today=TODAY, query=s.query, append=s.append)
    assert res["agents_in_window"] == ["bravo"] and res["lift_eligible"] is False


@pytest.mark.parametrize("kw,reason", [
    ({"claimed_by": "alpha"}, "owner claimed_by=alpha"),
    ({"status": "completed"}, "owner status=completed"),
])
def test_claimed_or_closed_owner_is_refused(kw, reason):
    s = Store(**kw)
    res = rm.mark("g-115-10165", "census", "x", agent="bravo", today=TODAY, query=s.query, append=s.append)
    assert res == {"goal_id": "g-115-10165", "appended": False, "reason": reason} and s.appends == []


def test_missing_owner_and_dry_run():
    res = rm.mark("g-1", "census", "x", agent="b", today=TODAY, query=lambda g, s: None, append=None)
    assert res["reason"] == "owner goal not found"
    s = Store()
    dry = rm.mark("g-115-10165", "census", "x", agent="b", today=TODAY, dry_run=True, query=s.query, append=s.append)
    assert dry["dry_run"] and dry["line"] == "census re-fired [recheck:b 2026-12-19]: x" and s.appends == []


def test_line_must_open_with_a_word_and_failed_append_raises():
    with pytest.raises(ValueError):
        rm.build_line("[census]", "b", "x", TODAY)
    with pytest.raises(ValueError):
        rm.build_line("census", "b", "  ", TODAY)
    s = Store(rc=5)
    with pytest.raises(RuntimeError):
        rm.mark("g-115-10165", "census", "x", agent="b", today=TODAY, query=s.query, append=s.append)


def test_the_line_parses_with_the_ssot_parser():
    line = rm.build_line("census", "bravo", "no delta", TODAY)
    assert rm.recheck_marker.lift_for(line, now=TODAY)["latest"] == {"bravo": "2026-12-19"}


def test_main_exit_codes(monkeypatch, capsys):
    s = Store(claimed_by="alpha")
    monkeypatch.setenv("MIND_AGENT", "bravo")
    monkeypatch.setattr(rm.recheck_marker, "_query_goal", s.query)
    assert rm.main(["--goal", "g-115-10165", "--lane", "census", "--clause", "x"]) == 3
    assert json.loads(capsys.readouterr().out)["appended"] is False


def test_the_always_loaded_line_asks_for_the_number_before_it_gives_the_command():
    skill = HERE.parents[2] / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md"
    line = next(l for l in skill.read_text(encoding="utf-8").splitlines() if "recheck-mark.sh --goal" in l)
    assert line.index("re-derive the number yourself") < line.index("recheck-mark.sh --goal")
