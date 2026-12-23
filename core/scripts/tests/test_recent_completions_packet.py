"""Pins for recent_completions_packet.py's report modes (--journal, --user-goals).

agent-completion-report Phase 2 used to rebuild these joins by hand: a ten-entry
journal slice filtered by date, goal ids resolved to aspirations from the compact
index, debt closures counted from that set, and user goals filtered out of the
compact file. The packet now does it; these tests use an injected runner and
fixture stores only, never a daemon or a live queue.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import recent_completions_packet as rcp  # noqa: E402

SKILL = SCRIPTS.parent.parent / ".claude" / "skills" / "agent-completion-report" / "SKILL.md"
SINCE = datetime(2026, 12, 18, 12, 0, 0)


def _row(gid, asp, title, **kw):
    r = {"id": gid, "asp_id": asp, "source": "world", "title": title, "status": "completed"}
    r.update(kw)
    return r


def _window(records, rows, include_recurring=True, titles=None):
    return rcp.build_window(records, rows, titles or {"asp-1": "One", "asp-2": "Two"},
                            SINCE, include_recurring, ["2026-12-18", "2026-12-19"])


def test_three_goals_in_two_aspirations_group_correctly():
    rows = [_row("g-1-1", "asp-1", "a", completed_at="2026-12-18T13:00:00"),
            _row("g-2-1", "asp-2", "b", completed_at="2026-12-19T01:00:00"),
            _row("g-1-2", "asp-1", "c", completed_at="2026-12-19T02:00:00")]
    p = _window([{"session": 7, "goals_completed": ["g-1-1", "g-2-1"]},
                 {"session": 8, "goals_completed": ["g-1-2"]}], rows)
    assert p["goals_completed"] == ["g-1-1", "g-2-1", "g-1-2"] and p["count"] == 3
    assert p["aspirations"] == 2
    first, second = p["by_aspiration"]
    assert (first["asp_id"], first["asp_title"]) == ("asp-1", "One")
    assert [g["id"] for g in first["goals"]] == ["g-1-1", "g-1-2"]
    assert (second["asp_id"], [g["id"] for g in second["goals"]]) == ("asp-2", ["g-2-1"])
    assert first["source"] == "world"
    assert p["journal"]["sessions"] == [7, 8] and p["journal"]["goal_mentions"] == 3


def test_recurring_close_appears_only_with_include_recurring():
    rows = [_row("g-1-9", "asp-1", "sweep", status="pending", recurring=True,
                 lastAchievedAt="2026-12-19T05:00:00")]
    recs = [{"session": 1, "goals_completed": ["g-1-9"]}]
    off = _window(recs, rows, include_recurring=False)
    assert off["goals_completed"] == [] and off["excluded"] == [{"id": "g-1-9", "reason": "recurring"}]
    on = _window(recs, rows, include_recurring=True)
    assert on["goals_completed"] == ["g-1-9"]
    assert on["by_aspiration"][0]["goals"] == [{"id": "g-1-9", "title": "sweep", "recurring": True}]
    assert on["placed_by"]["last_achieved_at"] == 1


def test_two_goals_closing_the_same_node_count_two_events_one_key():
    rows = [_row("g-1-1", "asp-1", "a", completed_at="2026-12-19T01:00:00",
                 closes_knowledge_debt=["tree/node-x"]),
            _row("g-1-2", "asp-1", "b", completed_at="2026-12-19T02:00:00",
                 closes_knowledge_debt=["tree/node-x"]),
            _row("g-1-3", "asp-1", "c", completed_at="2026-12-19T03:00:00",
                 closes_knowledge_debt=[])]
    d = _window([{"goals_completed": ["g-1-1", "g-1-2", "g-1-3"]}], rows)["debt_closures"]
    assert d["events"] == 2 and d["node_keys"] == ["tree/node-x"]
    assert d["sample"][0] == {"goal_id": "g-1-1", "title": "a", "node_keys": ["tree/node-x"]}


def test_debt_sample_stops_at_three():
    rows = [_row("g-1-%d" % i, "asp-1", "t", completed_at="2026-12-19T01:00:00",
                 closes_knowledge_debt=["k%d" % i]) for i in range(5)]
    d = _window([{"goals_completed": [r["id"] for r in rows]}], rows)["debt_closures"]
    assert d["events"] == 5 and len(d["sample"]) == 3 and len(d["node_keys"]) == 5


def test_goal_completed_before_since_is_excluded_by_its_own_stamp():
    rows = [_row("g-1-1", "asp-1", "early", completed_at="2026-12-18T09:00:00"),
            _row("g-1-2", "asp-1", "dated", completed_date="2026-12-17"),
            _row("g-1-3", "asp-1", "same-day", completed_date="2026-12-18"),
            _row("g-1-4", "asp-1", "sweep", status="pending", recurring=True,
                 lastAchievedAt="2026-12-18T08:00:00")]
    p = _window([{"goals_completed": ["g-1-1", "g-1-2", "g-1-3", "g-1-4"]}], rows)
    assert p["goals_completed"] == ["g-1-3"]
    assert {e["id"]: e["reason"] for e in p["excluded"]} == {
        "g-1-1": "before_since", "g-1-2": "before_since", "g-1-4": "before_since"}
    assert p["placed_by"]["completed_date"] == 1


def test_an_id_the_live_queue_lacks_is_kept_and_listed_unresolved():
    p = _window([{"goals_completed": ["g-9-9", "g-9-9"]}], [])
    assert p["goals_completed"] == ["g-9-9"] and p["unresolved"] == ["g-9-9"]
    assert p["by_aspiration"] == [] and p["journal"]["goal_mentions"] == 2


def test_a_superseded_stub_does_not_hide_the_live_copy():
    rows = [_row("g-1-1", "asp-1", "stub", status="superseded", completed_at="2026-12-19T01:00:00"),
            _row("g-1-1", "asp-2", "live", completed_at="2026-12-19T01:00:00")]
    p = _window([{"goals_completed": ["g-1-1"]}], rows)
    assert p["by_aspiration"][0]["asp_id"] == "asp-2"


def test_journal_read_covers_every_day_not_a_ten_entry_slice(monkeypatch):
    calls = []

    def run(script, *args, **kw):
        calls.append((script, args))
        day = args[1]
        return json.dumps([{"session": "%s-%d" % (day, i), "date": day,
                            "goals_completed": ["g-%s-%d" % (day, i)]} for i in range(6)])

    monkeypatch.setattr(rcp, "_run", run)
    dates, records = rcp.fetch_journal(datetime(2026, 12, 17).date(), datetime(2026, 12, 19).date())
    assert dates == ["2026-12-17", "2026-12-18", "2026-12-19"]
    assert [c for c in calls] == [("journal-read.sh", ("--date", d)) for d in dates]
    assert len(records) == 18  # more than the ten the old step read


def test_titles_parse_both_summaries_and_keep_a_bracket_in_a_title(monkeypatch):
    out = {("--summary",): "asp-1: Fix [x] parser [ACTIVE] (2 pending, 1 done of 3)\n",
           ("--source", "agent", "--summary"): "asp-7: Mine [ACTIVE] (0 pending, 1 done of 1 + 2 recurring)"}
    monkeypatch.setattr(rcp, "_run", lambda script, *a, **k: out[a])
    assert rcp.fetch_asp_titles() == {"asp-1": "Fix [x] parser", "asp-7": "Mine"}


def _fake_runner(journal=None, fail=None):
    today = datetime.now(timezone.utc).date().isoformat()
    journal = journal if journal is not None else {today: [{"session": 3, "goals_completed": ["g-1-1"]}]}

    def run(script, *args, **kw):
        if script == fail:
            raise RuntimeError("%s exited 1: boom" % script)
        if script == "journal-read.sh":
            return json.dumps(journal.get(args[1], []))
        if script == "aspirations-query.sh":
            if "--goal-status" in args:
                return json.dumps([_row("g-1-1", "asp-1", "a", completed_at=today + "T00:00:01")])
            return json.dumps([])
        if script == "aspirations-read.sh":
            return "asp-1: One [ACTIVE] (0 pending, 1 done of 1)" if args == ("--summary",) else ""
        raise AssertionError(script)
    return run


def _main(monkeypatch, capsys, argv, run):
    monkeypatch.setattr(rcp, "_run", run)
    monkeypatch.setattr(sys, "argv", ["recent_completions_packet.py"] + argv)
    rc = rcp.main()
    return rc, capsys.readouterr()


def test_main_journal_mode_end_to_end(monkeypatch, capsys):
    since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00")
    rc, out = _main(monkeypatch, capsys, ["--journal", "--include-recurring", "--since", since, "--json"],
                    _fake_runner())
    assert rc == 0
    p = json.loads(out.out)
    assert p["goals_completed"] == ["g-1-1"] and len(p["journal"]["dates"]) == 2
    assert p["by_aspiration"][0]["asp_title"] == "One"


@pytest.mark.parametrize("fail", ["journal-read.sh", "aspirations-query.sh", "aspirations-read.sh"])
def test_a_failed_read_exits_2_with_no_packet(monkeypatch, capsys, fail):
    since = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rc, out = _main(monkeypatch, capsys, ["--journal", "--since", since], _fake_runner(fail=fail))
    assert rc == 2 and out.out == "" and "no packet printed" in out.err


@pytest.mark.parametrize("record", [{"session": 1, "goals_completed": "g-1-1"}, "g-1-1"])
def test_a_malformed_journal_record_exits_2(monkeypatch, capsys, record):
    today = datetime.now(timezone.utc).date().isoformat()
    rc, out = _main(monkeypatch, capsys, ["--journal", "--since", today],
                    _fake_runner(journal={today: [record]}))
    assert rc == 2 and out.out == ""


@pytest.mark.parametrize("argv", [["--journal"], ["--include-recurring"], ["--journal", "--since", "soon"],
                                  ["--user-goals", "--agent", ""]])
def test_misuse_exits_2(monkeypatch, capsys, argv):
    rc, out = _main(monkeypatch, capsys, argv, _fake_runner(fail="journal-read.sh"))
    assert rc == 2 and out.out == ""


def test_user_goals_leave_questions_out_and_mark_new():
    cands = [("world", [
        {"aspiration_id": "asp-1", "shape": "agent-user", "deliberate": False, "question": False,
         "goal": {"id": "g-1-1", "title": "approve", "status": "pending", "created_at": "2026-12-19T00:00:00"}},
        {"aspiration_id": "asp-1", "shape": "agent-user", "deliberate": False, "question": True,
         "goal": {"id": "g-1-2", "title": "a question", "status": "pending"}}]),
        ("agent", [
            {"aspiration_id": "asp-5", "shape": "user-only", "deliberate": True, "question": False,
             "goal": {"id": "g-5-1", "title": "parked", "status": "blocked", "created_at": "2026-11-01"}},
            {"aspiration_id": "asp-1", "goal": {"id": "g-1-1"}}])]
    u = rcp.build_user_goals(cands, SINCE)["user_goals"]
    assert u["count"] == 2 and u["questions_left_out"] == 1
    assert [(g["id"], g["source"], g["new_in_window"], g["deliberate"]) for g in u["goals"]] == [
        ("g-1-1", "world", True, False), ("g-5-1", "agent", False, True)]


def test_user_goals_use_the_shared_predicate_over_fixture_stores(tmp_path, monkeypatch):
    import _paths
    world = tmp_path / "world"
    agent = tmp_path / "agents" / "alpha"
    world.mkdir()
    agent.mkdir(parents=True)
    (world / "aspirations.jsonl").write_text(json.dumps({"id": "asp-1", "status": "active", "goals": [
        {"id": "g-1-1", "status": "pending", "participants": ["agent", "user"], "title": "open"},
        {"id": "g-1-2", "status": "completed", "participants": ["user"], "title": "done"},
        {"id": "g-1-3", "status": "pending", "participants": ["agent"], "title": "agent only"}]}) + "\n")
    (agent / "aspirations.jsonl").write_text(json.dumps({"id": "asp-9", "status": "active", "goals": [
        {"id": "g-9-1", "status": "blocked", "participants": ["user"], "title": "mine"}]}) + "\n")
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agent_dir", lambda name: tmp_path / "agents" / name)
    u = rcp.build_user_goals(rcp.fetch_user_candidates("alpha"), None)["user_goals"]
    assert [(g["id"], g["source"]) for g in u["goals"]] == [("g-1-1", "world"), ("g-9-1", "agent")]


def test_user_goals_refuse_an_unreadable_world_store(tmp_path, monkeypatch):
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path / "absent")
    with pytest.raises(RuntimeError):
        rcp.fetch_user_candidates("alpha")


def test_review_packet_default_is_unchanged():
    goals = [{"id": "g-1", "completed_date": "2026-12-19"},
             {"id": "g-2", "completed_date": "2026-12-18", "recurring": True}]
    p = rcp.build_packet(goals, {}, limit=10)
    assert [c["goal_id"] for c in p["completions"]] == ["g-1"]


def test_skill_phase_2_calls_the_packet_for_steps_1_3b_3c_and_8():
    text = SKILL.read_text(encoding="utf-8")
    phase = text[text.index("## Phase 2: Gather Delta Data"):text.index("2. Aspirations completed since last report")]
    assert "recent-completions-packet.sh --journal --include-recurring --since" in phase
    assert "journal-read.sh --recent" not in text
    s3 = text[text.index("3b. Goal details"):text.index("4. Hypotheses resolved")]
    assert "by_aspiration" in s3 and "debt_closures" in s3
    assert "3c. Knowledge-debt closures in the report window" in s3 and "closes_knowledge_debt" in s3
    s8 = text[text.index("8. Pending questions + user goals"):text.index("9. Blocked goals analysis")]
    assert "recent-completions-packet.sh --user-goals" in s8
    assert "pending-questions-read.sh --status pending" in s8
    assert 'Filter goals with participants containing "user"' not in s8
