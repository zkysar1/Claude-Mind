"""Tests for backlog-report.py (the /backlog-report skill as a script).

Every store read goes through `_run`, which these tests replace with a fake
that answers each wrapper call from in-memory fixtures, so nothing touches a
daemon or a real store. The report is written only to tmp_path.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("backlog_report", SCRIPTS / "backlog-report.py")
br = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(br)

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)


def _asp(aid, priority="MEDIUM", goals=(), title=None):
    return {"id": aid, "title": title or f"Aspiration {aid}", "status": "active",
            "priority": priority, "motivation": "Keep things | tidy", "goals": list(goals)}


def _goal(gid, status="pending", **kw):
    g = {"id": gid, "title": f"Goal {gid}", "status": status, "category": "cat"}
    g.update(kw)
    return g


def _data(**kw):
    base = {
        "world": [_asp("asp-001", "HIGH", [
            _goal("g-001-01", recurring=True, interval_hours=4,
                  lastAchievedAt="2026-12-18T10:00:00", currentStreak=3),
            _goal("g-001-02", recurring=True, interval_hours=1,
                  lastAchievedAt="2026-12-17T09:00:00"),
            _goal("g-001-03", recurring=True),
            _goal("g-001-04", status="completed"),
            _goal("g-001-05", status="blocked"),
            _goal("g-001-06", participants=["agent", "user"]),
            _goal("g-001-07", status="completed", participants=["user"]),
        ])],
        "agent": [_asp("asp-900", "LOW", [_goal("g-900-01", status="in-progress")])],
        "select": [{"goal_id": "g-001-03", "aspiration_id": "asp-001", "title": "Goal g-001-03",
                    "score": 8.66, "category": "cat", "recurring": True},
                   {"goal_id": "g-900-01", "aspiration_id": "asp-900", "title": "x" * 70,
                    "score": 2.0, "category": "cat", "recurring": False}],
        "blocked": {"blocked_goals": [{"goal_id": "g-001-05", "aspiration_id": "asp-001",
                                       "title": "Goal g-001-05", "block_reason": "explicit_status",
                                       "block_detail": "awaiting data"}],
                    "by_reason": {"infrastructure": {"count": 0, "goal_ids": []},
                                  "explicit_status": {"count": 1, "goal_ids": ["g-001-05"]}},
                    "bottlenecks": [{"goal_id": "g-001-05", "aspiration_id": "asp-001",
                                     "title": "Goal g-001-05", "cause": "explicit block",
                                     "downstream_count": 0}],
                    "summary": {"total_blocked": 1, "total_active_goals": 6}},
        "pqs": [{"id": "pq-001", "created": "2026-12-01T00:00:00", "question": "I decided X",
                 "default_action": "do X", "type": "priority-review"}],
        "hyps": [{"id": "h1", "title": "Ready", "confidence": 0.7, "type": "calibration",
                  "category": "c", "resolves_by": "2027-01-10"},
                 {"id": "h2", "title": "Later", "confidence": 0.9,
                  "resolves_no_earlier_than": "2027-02-01"}],
        "velocity": {"entries": [{"goal_id": "g-001-04", "ohs_delta_since_previous_ohs_run": 0.45}]},
    }
    base.update(kw)
    return base


class FakeStore:
    def __init__(self, d, fail=None):
        self.d, self.fail, self.calls = d, fail or set(), []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv))
        key = (name, argv)
        if name in self.fail:
            return 1, "", "boom"
        if name == "aspirations-read.sh":
            return 0, json.dumps(self.d[argv[1]]), ""
        if key == ("goal-selector.sh", ("select",)):
            return 0, json.dumps(self.d["select"]), ""
        if key == ("goal-selector.sh", ("blocked",)):
            return 0, json.dumps(self.d["blocked"]), ""
        if name == "pending-questions-read.sh":
            return 0, json.dumps(self.d["pqs"]), ""
        if name == "pipeline-read.sh":
            return 0, json.dumps(self.d["hyps"]), ""
        if name == "meta-read.sh":
            return 0, json.dumps(self.d["velocity"]), ""
        if name == "learning-ratio.sh":
            return 0, "ratio " + " ".join(argv), ""
        if name == "backend-cat.sh":
            return self.d.get("pq_head_rc", 0), "", ""
        raise AssertionError(f"unexpected call {key}")


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(br, "_agent_dir", lambda: Path("/agents/alpha"), raising=False)

    def make(d=None, fail=None):
        fake = FakeStore(d or _data(), fail)
        monkeypatch.setattr(br, "_run", fake)
        return fake
    return make


def _report(store, d=None):
    store(d)
    data = br.gather()
    idx = br.build(data, NOW)
    return data, idx, br.render(data, idx, NOW)


def test_reads_both_queues(store):
    fake = store()
    data = br.gather()
    assert {a["id"] for a in data["aspirations"]} == {"asp-001", "asp-900"}
    assert ("aspirations-read.sh", ("--source", "agent", "--active")) in fake.calls


def test_required_read_failure_raises(store):
    store(fail={"goal-selector.sh"})
    with pytest.raises(br.ReadError):
        br.gather()


def test_optional_reads_degrade(store):
    store(fail={"meta-read.sh", "learning-ratio.sh"})
    data = br.gather()
    assert data["velocity"] is None and data["ratios"] == [None, None]
    assert "(learning ratio unavailable)" in br.render(data, br.build(data, NOW), NOW)


def test_recurring_order_and_cells(store):
    _data_, idx, md = _report(store)
    assert [r["goal"]["id"] for r in idx["recurring"]] == ["g-001-03", "g-001-02", "g-001-01"]
    assert "| g-001-03 | Goal g-001-03 | 24h | never | never done | 0 |" in md
    assert "| g-001-02 | Goal g-001-02 | 1h | yesterday 09:00 | 26.0h | 0 |" in md
    assert "| g-001-01 | Goal g-001-01 | 4h | 10:00 today | — | 3 |" in md


def test_terminal_recurring_goal_is_excluded(store):
    d = _data()
    d["world"][0]["goals"].append(_goal("g-001-99", status="completed", recurring=True))
    _d, idx, _md = _report(store, d)
    assert "g-001-99" not in [r["goal"]["id"] for r in idx["recurring"]]


def test_user_goals_filter_and_historical_note(store):
    d = _data()
    d["pqs"][0]["carrier_goal"] = "g-001-99"
    _d, idx, md = _report(store, d)
    assert [g["id"] for g, _a in idx["user_goals"]] == ["g-001-06"]
    assert "(showing 1 of 2 total user-routed goals;" in md


def test_question_carrier_goal_not_listed_twice(store):
    d = _data()
    d["pqs"][0]["carrier_goal"] = "g-001-06"
    _d, idx, md = _report(store, d)
    assert idx["user_goals"] == []
    assert "### Goals Needing You" not in md and "### Pending Decisions" in md


def test_action_items_omitted_when_empty(store):
    d = _data(pqs=[])
    d["world"][0]["goals"] = [g for g in d["world"][0]["goals"] if "participants" not in g]
    _d, _i, md = _report(store, d)
    assert "## Your Action Items" not in md


def test_next_actions_truncation_and_recur(store):
    _d, _i, md = _report(store)
    assert "| 1 | g-001-03 | asp-001 | Goal g-001-03 | 8.7 | HIGH | cat | 24h |" in md
    assert "| " + "x" * 50 + "... |" in md


def test_aspiration_sections(store):
    _d, _i, md = _report(store)
    assert md.index("## asp-001") < md.index("## asp-900")
    assert "## asp-001: Aspiration asp-001 [ACTIVE] (2/7 goals) | OHS Δ: +0.45 (1/2)" in md
    assert "## asp-900: Aspiration asp-900 [ACTIVE] (0/1 goals) | OHS Δ: n/a" in md
    assert "**Motivation**: Keep things \\| tidy" in md
    assert "| g-001-05 | Goal g-001-05 | blocked | HIGH | BLK |" in md
    assert "\n2 completed\n" in md
    sec = md[md.index("## asp-001"):md.index("## asp-900")]
    assert sec.index("g-001-03 |") < sec.index("g-001-05 |")


def test_blocked_section(store):
    _d, _i, md = _report(store)
    assert "## Blocked Goals (1 of 6 active)" in md
    assert "### Bottlenecks" not in md
    assert "### Infrastructure" not in md
    assert "### Explicitly Blocked (1)\n- g-001-05: Goal g-001-05 — awaiting data" in md


def test_hypotheses_and_footer(store):
    _d, _i, md = _report(store)
    assert "## Hypotheses Ready to Test (1)" in md
    assert "| h1 | Ready | 0.70 | calibration | c | — – Jan 10 |" in md
    assert ("**Summary**: 2 aspirations | 6 active goals | 2 selectable | 1 blocked "
            "| 1 pending decisions | 1 testable hypotheses") in md


def test_pattern_is_read_from_scanner_and_redacts():
    pat = br.load_pattern()
    key, tok = "AKIA" + "ABCD" * 3 + "WXYZ", "ghp" + "_" + "a1" * 12
    text, n = br.redact(f"key {key} and {tok}.", pat)
    assert n == 2 and "AKIA-REDACTED-WXYZ" in text and "[REDACTED-GITHUB-TOKEN]" in text
    assert key not in text and tok not in text


@pytest.mark.parametrize("line", ["", "patterns=''", "patterns='(x*)'", "patterns='(nomatch_[0-9]{99})'"])
def test_untrustworthy_pattern_refused(tmp_path, line):
    f = tmp_path / "scanner.sh"
    f.write_text(f"#!/bin/bash\n{line}\n")
    with pytest.raises(ValueError):
        br.load_pattern(f)


def test_main_writes_redacted_report_and_summary(store, tmp_path, capsys):
    d = _data()
    d["world"][0]["goals"][0]["title"] = "rotate " + "AKIA" + "ABCD" * 3 + "HOR1"
    store(d)
    out = tmp_path / "BACKLOG.md"
    assert br.main(["--out", str(out)]) == 0
    text = out.read_text()
    assert "AKIA-REDACTED-HOR1" in text and "ABCDABCDABCDHOR1" not in text
    summary = capsys.readouterr().out
    assert "2 credential-shaped string(s) redacted" in summary  # its section and recurring health
    assert "ABCDABCDABCDHOR1" not in summary
    assert "Priority review pending — run /priority-review to reorder" in summary
    assert f"Full report written to: {out.resolve()}" in summary


def test_main_writes_nothing_on_read_failure(store, tmp_path):
    store(fail={"pipeline-read.sh"})
    out = tmp_path / "BACKLOG.md"
    assert br.main(["--out", str(out)]) == 1
    assert not out.exists()


def test_main_refuses_when_scrub_untrusted(store, tmp_path, monkeypatch):
    store()
    monkeypatch.setattr(br, "load_pattern", lambda: (_ for _ in ()).throw(ValueError("bad")))
    out = tmp_path / "BACKLOG.md"
    assert br.main(["--out", str(out)]) == 1
    assert not out.exists()


# ---- pending questions read from a file copy that is not the store's () ----

def test_file_questions_marked_when_copy_differs(store):
    d = _data()
    d["pq_head_rc"] = 3
    data, idx, md = _report(store, d)
    assert data["pq_copy"] == "differs"
    assert "1 pending decision(s) come from this machine's copy of pending-questions.yaml" in md
    assert "which differs from the store copy" in md
    assert "| pq-001 (unchecked) |" in md
    assert "| 1 pending decisions (1 unchecked) " in md
    summary = br.terminal_summary(data, idx, NOW, None, 0)
    assert "1 pending decisions (1 unchecked)," in summary
    assert "which differs from the store copy" in summary


def test_unreadable_comparison_is_not_a_clean_count(store):
    d = _data()
    d["pq_head_rc"] = 4
    data, idx, md = _report(store, d)
    assert data["pq_copy"] == "unread"
    assert "could not be compared with the store copy" in md
    assert "(1 unchecked)" in md


def test_goal_backed_questions_need_no_file_check(store):
    d = _data()
    d["pqs"][0]["carrier_goal"] = "g-001-06"
    d["pq_head_rc"] = 3
    fake = store(d)
    data = br.gather()
    assert data["pq_copy"] is None
    assert not [c for c in fake.calls if c[0] == "backend-cat.sh"]


def test_matching_copy_adds_nothing(store):
    fake = store()
    data = br.gather()
    idx = br.build(data, NOW)
    assert data["pq_copy"] == "same"
    assert ("backend-cat.sh", ("head", "/agents/alpha/session/pending-questions.yaml",
                               "--exit-on-drift")) in fake.calls
    assert "unchecked" not in br.render(data, idx, NOW)
