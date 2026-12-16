"""lane_trace: the PM-first lane trace helper and its claim-step advisory ().

The helper composes the mechanical half of a trace (pick, order, scorer rank, lane goals passed over
with their partner hold) from machine sources, refuses a real post without the judgement half, and
prints ONE advisory line at the claim step when a goal outside the boosted lanes has no trace. Every
subprocess call goes through one seam (the "run" argument), so these tests script it and assert both
what the helper prints and which calls it was NOT allowed to make (the cheap-first ordering is part of
the contract: a worker, a non-holder and an in-lane claim must cost no board read).
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _focus_scope  # noqa: E402
import _paths  # noqa: E402
import lane_trace as lt  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

NOW = datetime(2026, 11, 24, 12, 0, 0)
DIRECTIVE = "BOOSTED: asp-10 and asp-20[tag:core]. History: asp-20 was boosted whole until today."
LANES, SCOPE = _focus_scope.parse(DIRECTIVE)
AGENT = "agent-a"
CLAIMED_BY_RETURN = '[ -z "$' + '{claimed_by:-}" ] && return 0'


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """The suite may itself run inside a worker Body: BODY_WM_PATH must never leak into these cases."""
    monkeypatch.delenv("BODY_WM_PATH", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.delenv("MIND_SID", raising=False)


def goal(gid, asp, tags=None, claimed_by="", status="pending", claimed_at=""):
    row = {"id": gid, "goal_id": gid, "asp_id": asp, "source": "world", "title": "Title of %s" % gid,
           "status": status, "category": "cat"}
    if tags:
        row["tags"] = tags
    if claimed_by:
        row["claimed_by"] = claimed_by
        row["claimed_at"] = claimed_at or "2026-11-24T11:55:00"
    return row


def post(author=AGENT, type_="reasoning", tags=None, text="", minutes_ago=2, now=NOW):
    ts = (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"id": "msg-%s-%s" % (author, minutes_ago), "author": author, "timestamp": ts, "channel": "coordination",
            "type": type_, "text": text, "tags": tags or []}


class Fake:
    """A scripted stand-in for lane_trace._run: routes by script name and records every call."""

    def __init__(self, focus=DIRECTIVE, goals=None, board=(), post_rc=0, focus_rc=0, board_rc=0, focus_out=None,
                 board_out=None):
        self.focus, self.goals, self.board = focus, dict(goals or {}), list(board)
        self.post_rc, self.focus_rc, self.board_rc = post_rc, focus_rc, board_rc
        self.focus_out, self.board_out = focus_out, board_out
        self.calls = []

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        name = Path(cmd[1]).name
        self.calls.append((name, list(cmd), input_text))
        if name == "team-state-read.sh":
            if self.focus_rc:
                return self.focus_rc, "", "boom"
            if self.focus_out is not None:
                return 0, self.focus_out, ""
            return 0, json.dumps({"primary": self.focus} if self.focus is not None else None), ""
        if name == "aspirations-query.sh":
            row = self.goals.get(cmd[cmd.index("id") + 1])
            if row is None:
                return 0, "[]", ""
            if "--full" not in cmd:        # the compact projection: six keys, no tags, no claimed_by
                row = {k: row[k] for k in ("goal_id", "asp_id", "source", "title", "status", "category")}
            return 0, json.dumps([row]), ""
        if name == "board-read.sh":
            if self.board_rc:
                return self.board_rc, "", "boom"
            if self.board_out is not None:
                return 0, self.board_out, ""
            return 0, "\n".join(json.dumps(r) for r in self.board), ""
        if name == "board-post.sh":
            return (self.post_rc, "msg-new-1\n", "") if not self.post_rc else (self.post_rc, "", "denied")
        raise AssertionError("unexpected call %r" % (cmd,))

    def names(self):
        return [c[0] for c in self.calls]


def claim_file(tmp_path, gid, **extra):
    p = tmp_path / ("claim-%s.json" % gid)
    p.write_text(json.dumps(dict({"id": gid, "status": "in-progress", "claimed_by": AGENT}, **extra)), encoding="utf-8")
    return p


@pytest.fixture
def holder(tmp_path, monkeypatch):
    """AGENT's own self.md carries the rule; its scorer sidecar sits in a tmp state dir."""
    (tmp_path / AGENT / "session").mkdir(parents=True)
    (tmp_path / AGENT / "self.md").write_text("# Self\n## PM-First Gate\nTrace before a claim outside the lane.\n", encoding="utf-8")
    monkeypatch.setattr(_paths, "agent_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: tmp_path / name / "session")
    return tmp_path


def write_verdict(root, top_ids, banners=None, ts="2026-11-24T11:50:00"):
    d = {"top_goal_id": top_ids[0], "top_score": 9.5, "ts": ts,
         "top_5": [{"goal_id": g, "score": 9.5 - i} for i, g in enumerate(top_ids)],
         "banners": banners or {}}
    (root / AGENT / "session" / "scorer-verdict.json").write_text(json.dumps(d), encoding="utf-8")
    return d


# ------------------------------------------------------------------ pure logic

def test_is_outside_for_a_bare_lane_a_scoped_lane_and_no_lane():
    assert not lt.is_outside(lt._norm_goal(goal("g-1", "asp-10")), LANES, SCOPE)
    assert lt.is_outside(lt._norm_goal(goal("g-2", "asp-99")), LANES, SCOPE)
    assert lt.is_outside(lt._norm_goal(goal("g-3", "asp-20")), LANES, SCOPE)                       # scoped lane, no tag
    assert not lt.is_outside(lt._norm_goal(goal("g-4", "asp-20", tags=["core"])), LANES, SCOPE)    # scoped lane, tag
    assert not lt.is_outside(lt._norm_goal(goal("g-5", "asp-99")), set(), {})                      # nothing to be outside of


def test_now_is_naive_utc_whatever_timezone_the_process_runs_under():
    """The board and the sidecar write naive UTC: a local-clock read would skew every age and window.
    The zone is set on a child process: Windows has no time.tzset to switch it in this one."""
    child = ("import sys; from datetime import datetime, timezone; sys.path.insert(0, sys.argv[1]); import lane_trace; "
             "want = datetime.now(timezone.utc).replace(tzinfo=None); got = lane_trace._now(); "
             "print(abs((datetime.now() - want).total_seconds()), got.tzinfo, abs((got - want).total_seconds()))")
    r = subprocess.run([sys.executable, "-c", child, str(SCRIPTS)], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "TZ": "XXX-13"})   # a POSIX zone 13 h ahead needs no tz database
    assert r.returncode == 0, r.stderr
    local_skew, tz, got_skew = r.stdout.split()
    assert float(local_skew) > 12 * 3600, "positive control: the TZ switch took effect"
    assert tz == "None" and float(got_skew) < 5


def test_passed_over_keeps_scorer_rank_order_and_flags_unreadable_records():
    verdict = {"top_5": [{"goal_id": "g-pick", "score": 9}, {"goal_id": "g-lane", "score": 8},
                         {"goal_id": "g-out", "score": 7}, {"goal_id": "g-gone", "score": 6}]}
    details = {"g-lane": lt._norm_goal(goal("g-lane", "asp-10")), "g-out": lt._norm_goal(goal("g-out", "asp-99")),
               "g-gone": None}
    named, unread, not_lane = lt.passed_over("g-pick", verdict, details, LANES, SCOPE)
    assert [g["id"] for g in named] == ["g-lane"] and named[0]["rank"] == 2 and named[0]["score"] == 8
    assert unread == ["g-gone"] and not_lane == []


def test_passed_over_adds_caller_named_goals_once_and_flags_a_non_lane_one():
    verdict = {"top_5": [{"goal_id": "g-lane", "score": 8}]}
    details = {"g-lane": lt._norm_goal(goal("g-lane", "asp-10")), "g-more": lt._norm_goal(goal("g-more", "asp-10")),
               "g-off": lt._norm_goal(goal("g-off", "asp-99"))}
    named, unread, not_lane = lt.passed_over("g-pick", verdict, details, LANES, SCOPE, ["g-lane", "g-more", "g-off"])
    assert [g["id"] for g in named] == ["g-lane", "g-more"]            # g-lane is not listed twice
    assert named[1]["rank"] is None and not_lane == ["g-off"] and unread == []


def _ctx(**over):
    pick = lt._norm_goal(goal("g-pick", "asp-99"))
    ctx = {"pick": pick, "agent": AGENT, "now": NOW, "verdict": None, "verdict_path": None, "lanes": LANES,
           "outside": True, "named": [], "unread": [], "not_lane": [], "eligible": "", "verdict_text": "", "why": ""}
    ctx.update(over)
    return ctx


def trace_post(lane_id="g-lane", minutes_ago=180, rank=1, claimed_by="", author=AGENT, tags=None):
    """A trace already on the board whose one lane goal line is lane_id. compose() writes its body, so the fixture
    cannot drift from the format the flag and the repeat check read back."""
    entry = dict(lt._norm_goal(goal(lane_id, "asp-10", claimed_by=claimed_by, status="in-progress" if claimed_by else "pending")),
                 rank=rank, score=9.5)
    body, trace_tags = lt.compose(_ctx(named=[entry], agent=author, now=NOW - timedelta(minutes=minutes_ago),
                                       eligible="1", verdict_text="V", why="w"))
    return post(author=author, tags=trace_tags if tags is None else tags, text=body, minutes_ago=minutes_ago)


def test_compose_names_every_part_and_carries_the_three_tags():
    verdict = {"top_goal_id": "g-top", "top_score": 12.5, "ts": "2026-11-24T11:50:00",
               "top_5": [{"goal_id": "g-top", "score": 12.5}, {"goal_id": "g-pick", "score": 9.0}], "banners": {}}
    lane_goal = dict(lt._norm_goal(goal("g-lane", "asp-10", claimed_by="agent-b", status="in-progress")), rank=1, score=12.5)
    body, tags = lt.compose(_ctx(verdict=verdict, named=[lane_goal], eligible="2 (stated)", verdict_text="NON-COMPLIANCE",
                                 why="the lane goal is held"))
    assert tags == ["pm-first-trace", "g-pick", AGENT]
    assert body.startswith("PM-FIRST TRACE for g-pick (agent-a, 2026-11-24 12:00:00Z")
    assert "outside the boosted lanes (asp-10, asp-20)" in body
    assert "the pick is rank 2 of the verdict's top 2; the scorer's top is g-top (score 12.5)" in body
    assert "(10 min old)" in body
    assert '- g-lane "Title of g-lane" (asp-10, scorer rank 1, score 12.5, held by agent-b)' in body
    assert "ELIGIBLE LANE GOALS: 2 (stated)." in body and "VERDICT: NON-COMPLIANCE." in body
    assert "WHY: the lane goal is held" in body


def test_compose_says_which_side_of_the_claim_it_is_on():
    claimed = lt._norm_goal(goal("g-pick", "asp-99", claimed_by=AGENT, status="in-progress", claimed_at="2026-11-24T11:55:00"))
    after, _ = lt.compose(_ctx(pick=claimed))
    before, _ = lt.compose(_ctx())
    assert "ALREADY CLAIMED (claimed_by agent-a at 2026-11-24T11:55:00), so this trace comes AFTER the claim" in after
    assert "unclaimed (pending) at post time, so this trace comes BEFORE the claim" in before


def test_compose_reads_a_claim_made_without_start_as_claimed():
    """A claim made without --start leaves the goal pending with claimed_by set, and that is a live claim (a release
    or a terminal status clears claimed_by). Measured on g-374-2889, 2026-11-28: a dry run eight minutes after the
    claim printed 'unclaimed (pending) at post time, so this trace comes BEFORE the claim'."""
    claimed = lt._norm_goal(goal("g-pick", "asp-99", claimed_by=AGENT, status="pending", claimed_at="2026-11-24T11:55:00"))
    body, _ = lt.compose(_ctx(pick=claimed))
    assert "ALREADY CLAIMED (claimed_by agent-a at 2026-11-24T11:55:00), so this trace comes AFTER the claim" in body
    assert "BEFORE the claim" not in body


def test_an_outside_verdict_in_a_tag_scoped_lane_names_the_tag_the_goal_lacks():
    """asp-20 is boosted only for goals tagged core. Listing the lanes without that scope made a goal in asp-20 read
    'is outside the boosted lanes (asp-10, asp-20)', which looks false on its face (g-374-2889, 2026-11-28)."""
    line = _adv(goal("g-3", "asp-20"), [])
    assert ("g-3 is outside the boosted lanes (asp-10, asp-20), where asp-20 boosts only goals tagged core and g-3 "
            "carries none of those tags, and agent-a has no PM-first trace naming it") in line
    assert "\n" not in line
    assert "where" not in _adv(goal("g-9", "asp-99"), []).split("has no PM-first trace")[0]   # unscoped: no note
    scoped, _ = lt.compose(_ctx(pick=lt._norm_goal(goal("g-3", "asp-20")), scope=SCOPE))
    assert ("outside the boosted lanes (asp-10, asp-20), where asp-20 boosts only goals tagged core and g-3 carries "
            "none of those tags.") in scoped
    plain, _ = lt.compose(_ctx(scope=SCOPE))                                                  # g-pick is in asp-99
    assert "outside the boosted lanes (asp-10, asp-20)." in plain


def test_compose_without_a_verdict_does_not_invent_a_rank_or_a_census():
    body, _ = lt.compose(_ctx(verdict_path="/x/scorer-verdict.json"))
    assert "no scorer verdict was readable on this box (/x/scorer-verdict.json)" in body
    assert "LANE GOALS PASSED OVER: none named (no scorer verdict" in body
    assert "<required to post: --verdict>" in body and "<required to post: --eligible>" in body


def test_compose_says_the_top_five_is_not_a_census_when_no_lane_goal_shows():
    verdict = {"top_goal_id": "g-x", "top_score": 1, "ts": "2026-11-24T11:59:00", "top_5": [{"goal_id": "g-x", "score": 1}],
               "banners": {}}
    body, _ = lt.compose(_ctx(verdict=verdict))
    assert "none of the scorer's top 1 is in a boosted lane (the verdict carries five ranks only" in body


def test_newest_note_is_the_last_sentinel_marker_and_says_when_text_follows_it_or_none_has_one():
    assert lt.newest_note("first\n[appended:m-1]\n\nsecond\n[appended:m-2]") == ("m-2", False)
    assert lt.newest_note("first\n[appended:m-1]\nstray text after it") == ("m-1", True)
    assert lt.newest_note("a note written before the append helper") == ("", True)
    assert lt.newest_note("see [appended:m-3] mid-line, which is not a block end") == ("", True)
    assert lt.newest_note("") == ("", False) and lt.newest_note(None) == ("", False)
    row = dict(goal("g-1", "asp-10"), progress_note="x\n[appended:m-9]", last_modified="2026-11-24T11:00:00")
    g = lt._norm_goal(row)
    assert (g["marker"], g["note_tail"], g["modified"]) == ("m-9", False, "2026-11-24T11:00:00")


def test_compose_prints_the_newest_note_marker_and_record_time_under_each_lane_goal():
    """: the pass-over of  rested on a premise its newest note had refuted, and nothing in the trace
    showed the note. The record keeps no time per note, so the time is its last_modified, labelled as that."""
    noted = dict(goal("g-lane", "asp-10"), progress_note="a\n[appended:ruling-1124]", last_modified="2026-11-24T10:55:00")
    tail = dict(goal("g-tail", "asp-10"), progress_note="a\n[appended:m-1]\nraw text", last_modified="2026-11-24T11:30:00")
    raw = dict(goal("g-raw", "asp-10"), progress_note="written before the helper")
    named = [dict(lt._norm_goal(noted), rank=1, score=12.5), dict(lt._norm_goal(tail), rank=2, score=11.0),
             dict(lt._norm_goal(raw), rank=None, score=None), dict(lt._norm_goal(goal("g-bare", "asp-10")), rank=None, score=None)]
    body, _ = lt.compose(_ctx(named=named))
    assert ('- g-lane "Title of g-lane" (asp-10, scorer rank 1, score 12.5, unclaimed (pending))\n'
            "    newest note: [appended:ruling-1124]; record last modified 2026-11-24T10:55:00 (65 min before this trace)") in body
    assert "    newest note: [appended:m-1] then unmarked text; record last modified 2026-11-24T11:30:00 (30 min before" in body
    assert "    newest note: none (progress_note has unmarked text); record last modified unknown" in body
    assert "    newest note: none (progress_note empty); record last modified unknown" in body


def test_only_the_scorers_top_unclaimed_lane_goal_is_a_decline():
    assert lt.is_decline(1, "unclaimed (pending)") and lt.is_decline(1, "unclaimed (status unknown)")
    assert not lt.is_decline(1, "held by agent-b") and not lt.is_decline(1, "held by this agent")
    assert not lt.is_decline(2, "unclaimed (pending)") and not lt.is_decline(None, "unclaimed (pending)")


def test_parse_trace_reads_back_what_compose_prints():
    """One producer, one parser (guard-3038): the fixture is compose()'s own output, with a title that holds quotes,
    brackets and a comma, a goal a partner holds, and one the caller named."""
    top = dict(lt._norm_goal(dict(goal("g-top", "asp-10"), progress_note="n\n[appended:top-1]")), rank=1, score=9.5)
    odd = dict(lt._norm_goal(dict(goal("g-odd", "asp-10"), title='A "quoted" (bracketed) title, with a comma')), rank=2, score=8.0)
    held = dict(lt._norm_goal(goal("g-held", "asp-10", claimed_by="agent-b", status="in-progress")), rank=3, score=7.0)
    named = dict(lt._norm_goal(goal("g-named", "asp-10")), rank=None, score=None)
    body, _ = lt.compose(_ctx(named=[top, odd, held, named]))
    parsed = lt.parse_trace(body)
    assert [(e["id"], e["asp"], e["rank"], e["hold"], e["marker"]) for e in parsed["passed"]] == [
        ("g-top", "asp-10", 1, "unclaimed (pending)", "top-1"), ("g-odd", "asp-10", 2, "unclaimed (pending)", ""),
        ("g-held", "asp-10", 3, "held by agent-b", ""), ("g-named", "asp-10", None, "unclaimed (pending)", "")]
    assert parsed["passed"][1]["title"] == 'A "quoted" (bracketed) title, with a comma'
    assert parsed["unparsed"] == [] and parsed["rederived"] == ""
    assert lt.decline_of(parsed)["id"] == "g-top"
    held_top = dict(held, rank=1)
    assert lt.decline_of(lt.parse_trace(lt.compose(_ctx(named=[held_top, odd]))[0])) is None   # rank 1 is held, rank 2 is not top


def test_parse_trace_reports_a_lane_goal_line_it_cannot_read_instead_of_dropping_it():
    """A parser that skips a line it cannot match turns a format change into a clean zero (guard-2298)."""
    body, _ = lt.compose(_ctx(named=[dict(lt._norm_goal(goal("g-top", "asp-10")), rank=1, score=9.5)]))
    broken = body.replace('- g-top "Title of g-top" (asp-10, scorer rank 1, score 9.5, unclaimed (pending))',
                          "- g-top Title of g-top, scorer rank 1, nobody holds it")
    assert broken != body
    parsed = lt.parse_trace(broken)
    assert parsed["passed"] == [] and parsed["unparsed"] == ["- g-top Title of g-top, scorer rank 1, nobody holds it"]
    assert lt.parse_trace("") == {"passed": [], "unparsed": [], "rederived": ""}
    assert lt.parse_trace(None)["passed"] == []


def test_parse_trace_stops_at_the_end_of_the_lane_goal_section():
    """A line of the WHY text that happens to start with '- g-' is not a lane goal line."""
    entry = dict(lt._norm_goal(goal("g-top", "asp-10")), rank=1, score=9.5)
    body, _ = lt.compose(_ctx(named=[entry], why='first line\n- g-other "Fake" (asp-10, scorer rank 1, score 1, unclaimed (pending))'))
    assert [e["id"] for e in lt.parse_trace(body)["passed"]] == ["g-top"]


def test_prior_declines_counts_only_this_agents_tagged_declines_of_this_goal_in_the_window():
    rows = [trace_post("g-lane", 180),                                         # counts
            trace_post("g-lane", 60 * 30),                                     # older than 24 h
            trace_post("g-lane", 170, author="agent-b"),                       # another agent's trace
            trace_post("g-lane", 160, rank=2),                                 # passed over, not as the scorer's top
            trace_post("g-lane", 150, claimed_by="agent-b"),                   # held: it could not have been taken
            trace_post("g-other", 140),                                        # another goal
            trace_post("g-lane", 130, tags=["other"])]                         # the same text, without the trace tag
    assert lt.prior_declines(rows, "g-lane", AGENT, NOW) == [("msg-agent-a-180", NOW - timedelta(minutes=180))]
    assert lt.prior_declines([], "g-lane", AGENT, NOW) == []
    two = [trace_post("g-lane", 60), trace_post("g-lane", 200)]
    assert [pid for pid, _ in lt.prior_declines(two, "g-lane", AGENT, NOW)] == ["msg-agent-a-200", "msg-agent-a-60"]   # oldest first


def test_a_repeat_names_the_earlier_traces_and_carries_the_premise_line():
    entry = dict(lt._norm_goal(goal("g-lane", "asp-10")), rank=1, score=9.5)
    prior = [("msg-a-1", NOW - timedelta(minutes=300)), ("msg-a-2", NOW - timedelta(minutes=200)),
             ("msg-a-3", NOW - timedelta(minutes=100)), ("msg-a-4", NOW - timedelta(minutes=50))]
    body, _ = lt.compose(_ctx(named=[entry], declined=entry, prior=prior, rederived="the note says the work left is a read"))
    assert ("REPEAT PASS-OVER: g-lane is the scorer's top unclaimed lane goal and this is pass-over number 5 of it by agent-a "
            "in the last 24 h (earlier: msg-a-2 (11-24 08:40Z), msg-a-3 (11-24 10:20Z), msg-a-4 (11-24 11:10Z), and 1 more)") in body
    assert "split off its zero-mutation half (rb-10835) or route it with a note" in body
    parsed = lt.parse_trace(body)
    assert parsed["rederived"] == "the note says the work left is a read"
    first, _ = lt.compose(_ctx(named=[entry], declined=entry, prior=[]))
    assert "REPEAT" not in first and "PREMISE" not in first                      # a first pass-over carries neither


@pytest.mark.parametrize("row,expected", [
    (post(tags=["pm-first-trace", "g-1"]), True),
    (post(tags=["other"], text="PM-first trace for g-1: reason"), True),        # filed without the tag
    (post(type_="claim", tags=["claim", "g-1", AGENT], text="Claiming g-1: PM-first"), False),
    (post(text="status update on g-1"), False),
])
def test_is_trace_accepts_the_tag_or_the_text_and_never_a_claim_announce(row, expected):
    assert lt.is_trace(row) is expected


def _adv(goal_row, rows, lanes=LANES, scope=SCOPE):
    return lt.advisory_line(lt._norm_goal(goal_row), lanes, scope, AGENT, rows, NOW)


def test_the_advisory_is_one_line_naming_the_goal_the_lanes_and_the_command():
    line = _adv(goal("g-9", "asp-99"), [])
    assert line.startswith("[aspirations-claim] ADVISORY (g-115-12043): g-9 is outside the boosted lanes (asp-10, asp-20)")
    assert "agent-a has no PM-first trace naming it on the coordination board in the last 15 minutes" in line
    assert "bash core/scripts/lane-trace.sh --goal g-9 --verdict <V> --eligible <N>" in line
    assert "\n" not in line


def test_the_advisory_is_silent_inside_a_lane_with_no_lane_and_when_a_trace_stands():
    assert _adv(goal("g-1", "asp-10"), []) is None
    assert _adv(goal("g-1", "asp-20", tags=["core"]), []) is None
    assert _adv(goal("g-9", "asp-99"), [], lanes=set(), scope={}) is None
    assert _adv(goal("g-9", "asp-99"), [post(tags=["pm-first-trace", "g-9", AGENT], text="PM-FIRST TRACE for g-9")]) is None
    assert _adv(goal("g-9", "asp-99"), [post(tags=[], text="PM-first trace for g-9, posted late")]) is None


@pytest.mark.parametrize("row", [
    post(author="agent-b", tags=["pm-first-trace", "g-9"]),                                    # another agent's trace
    post(type_="claim", tags=["claim", "g-9", AGENT], text="Claiming g-9: PM-first work"),     # the claim announce
    post(tags=["pm-first-trace", "g-7"], text="PM-FIRST TRACE for g-7"),                       # a trace for another goal
    post(tags=["pm-first-trace", "g-9"], minutes_ago=16),                                      # older than the window
    post(text="progress on g-9 only"),                                                         # names the goal, not a trace
    post(tags=["pm-first-trace", "g-7"], text="PM-FIRST TRACE for g-7; the scorer's top is g-9"),  # another pick's trace
])
def test_the_advisory_is_not_silenced_by_what_is_not_a_trace_for_this_goal(row):
    assert _adv(goal("g-9", "asp-99"), [row]) is not None


def test_a_goal_id_that_is_a_prefix_of_another_is_not_named_by_it():
    assert _adv(goal("g-9", "asp-99"), [post(tags=[], text="PM-first trace for g-95: x")]) is not None
    assert _adv(goal("g-9", "asp-99"), [post(tags=[], text="PM-first trace for g-9: x")]) is None


# --------------------------------------------------------------------- sources

def test_read_focus_agrees_with_the_selectors_own_loader(monkeypatch):
    """One lane set for the scorer and the trace: the same directive must give the same lanes and scope."""
    saved = os.environ.get("MIND_AGENT")
    os.environ.setdefault("MIND_AGENT", "alpha")
    gs = importlib.import_module("goal-selector")
    if saved is None:
        os.environ.pop("MIND_AGENT", None)
    try:
        for primary, secondary in [(DIRECTIVE, "asp-7[tag:x]"), ("asp-5", ""), ("", ""), ("no lane named here", "asp-3")]:
            sf = {"primary": primary, "secondary": secondary}
            monkeypatch.setattr(gs, "_load_team_state_cached", lambda s=sf: {"strategic_focus": s})
            gs._STRATEGIC_FOCUS = None
            sel = gs.load_strategic_focus()
            lanes, scope = lt.read_focus(Fake(focus_out=json.dumps(sf)))
            assert (lanes, scope) == (sel["aspirations"], sel["scope"]), (primary, secondary)
    finally:
        gs._STRATEGIC_FOCUS = None
        gs._TEAM_STATE_CACHE = None


def test_read_focus_reads_secondary_and_treats_an_absent_directive_as_no_lanes():
    lanes, _ = lt.read_focus(Fake(focus_out=json.dumps({"primary": "asp-1", "secondary": "asp-2"})))
    assert lanes == {"asp-1", "asp-2"}
    assert lt.read_focus(Fake(focus=None)) == (set(), {})            # team-state prints the word null


def test_read_focus_raises_when_the_read_failed_instead_of_reading_no_lanes():
    with pytest.raises(lt.LaneTraceError):
        lt.read_focus(Fake(focus_rc=1))
    with pytest.raises(lt.LaneTraceError):
        lt.read_focus(Fake(focus_out=""))
    with pytest.raises(lt.LaneTraceError):
        lt.read_focus(Fake(focus_out="not json"))


def test_read_board_tells_an_empty_read_from_an_unreadable_one():
    since = NOW - timedelta(minutes=15)
    assert lt.read_board(Fake(board=[]), since, AGENT) == []
    assert lt.read_board(Fake(board_rc=1), since, AGENT) is None
    assert lt.read_board(Fake(board_out="garbage, not rows"), since, AGENT) is None
    rows = lt.read_board(Fake(board=[post(tags=["a"])]), since, AGENT)
    assert len(rows) == 1 and rows[0]["author"] == AGENT


def test_read_board_filters_by_tag_only_when_asked():
    fake = Fake(board=[])
    lt.read_board(fake, NOW - timedelta(hours=24), AGENT, "pm-first-trace")
    lt.read_board(fake, NOW - timedelta(minutes=15), AGENT)
    tagged, plain = fake.calls[0][1], fake.calls[1][1]
    assert tagged[tagged.index("--tag") + 1] == "pm-first-trace" and tagged[tagged.index("--since") + 1] == "2026-11-23T12:00:00"
    assert "--tag" not in plain and plain[-1] == "--json"


def test_read_goal_asks_for_the_cheap_projection_unless_told_otherwise():
    fake = Fake(goals={"g-1": goal("g-1", "asp-10", tags=["core"], claimed_by="agent-b", status="in-progress")})
    compact = lt.read_goal("g-1", fake, full=False)
    full = lt.read_goal("g-1", fake)
    assert "--full" not in fake.calls[0][1] and "--full" in fake.calls[1][1]
    assert compact["asp"] == "asp-10" and compact["tags"] == [] and compact["claimed_by"] == ""
    assert full["tags"] == ["core"] and full["claimed_by"] == "agent-b"
    assert lt.read_goal("g-none", fake) is None


def test_holds_rule_reads_the_agents_own_self_md(holder, monkeypatch):
    assert lt.holds_rule(AGENT) is True
    (holder / "agent-c").mkdir()
    (holder / "agent-c" / "self.md").write_text("# Self\nNo such rule here.\n", encoding="utf-8")
    assert lt.holds_rule("agent-c") is False
    (holder / "agent-c" / "self.md").write_text("# Self\nSee agent-a/self.md 'PM-First Gate Before Coding'.\n", encoding="utf-8")
    assert lt.holds_rule("agent-c") is False           # a pointer to a peer's section is not the rule
    assert lt.holds_rule("agent-missing") is False


# -------------------------------------------------------------------- advisory

def _args(path):
    return argparse.Namespace(goal_file=str(path))


def test_the_advisory_prints_for_a_holder_outside_the_lanes_with_no_trace(holder, tmp_path):
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")})
    line = lt.run_advisory(_args(claim_file(tmp_path, "g-9")), AGENT, fake, NOW)
    assert line and "g-9 is outside the boosted lanes" in line
    assert fake.names().count("board-read.sh") == 1
    assert all("--full" not in c[1] for c in fake.calls if c[0] == "aspirations-query.sh")     # the cheap projection


def test_the_advisory_is_silent_and_spawns_nothing_for_a_worker_body(holder, tmp_path, monkeypatch):
    monkeypatch.setenv("BODY_WM_PATH", "/x/working-memory.yaml")
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")})
    assert lt.run_advisory(_args(claim_file(tmp_path, "g-9")), AGENT, fake, NOW) is None
    assert fake.calls == []


def test_the_advisory_is_silent_and_spawns_nothing_for_an_agent_without_the_rule(holder, tmp_path):
    (holder / "agent-c").mkdir()
    (holder / "agent-c" / "self.md").write_text("# Self\nNothing about traces.\n", encoding="utf-8")
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")})
    assert lt.run_advisory(_args(claim_file(tmp_path, "g-9")), "agent-c", fake, NOW) is None
    assert fake.calls == []


def test_an_in_lane_claim_never_reads_the_board(holder, tmp_path):
    fake = Fake(goals={"g-1": goal("g-1", "asp-10")})
    assert lt.run_advisory(_args(claim_file(tmp_path, "g-1")), AGENT, fake, NOW) is None
    assert "board-read.sh" not in fake.names()


def test_with_no_directive_the_advisory_is_silent_and_never_reads_the_board(holder, tmp_path):
    fake = Fake(focus=None, goals={"g-9": goal("g-9", "asp-99")})
    assert lt.run_advisory(_args(claim_file(tmp_path, "g-9")), AGENT, fake, NOW) is None
    assert "board-read.sh" not in fake.names()


def test_a_scoped_lane_is_judged_by_the_claim_records_own_tags(holder, tmp_path):
    fake = Fake(goals={"g-s": goal("g-s", "asp-20")})                       # the compact projection carries no tags
    assert lt.run_advisory(_args(claim_file(tmp_path, "g-s", tags=["core"])), AGENT, fake, NOW) is None
    assert lt.run_advisory(_args(claim_file(tmp_path, "g-s")), AGENT, fake, NOW) is not None


def test_a_trace_already_on_the_board_silences_the_advisory(holder, tmp_path):
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")}, board=[post(tags=["pm-first-trace", "g-9", AGENT])])
    assert lt.run_advisory(_args(claim_file(tmp_path, "g-9")), AGENT, fake, NOW) is None


def test_the_advisory_tolerates_empty_input_trailing_residue_and_a_wrapped_record(holder, tmp_path):
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")})
    empty = tmp_path / "empty.json"
    empty.write_text("", encoding="utf-8")
    assert lt.run_advisory(_args(empty), AGENT, fake, NOW) is None
    trailing = tmp_path / "trailing.json"
    trailing.write_text(json.dumps({"id": "g-9"}) + "\n[note] residue after the record\n", encoding="utf-8")
    assert lt.run_advisory(_args(trailing), AGENT, fake, NOW) is not None
    wrapped = tmp_path / "wrapped.json"
    wrapped.write_text(json.dumps({"goal": {"id": "g-9"}, "ok": True}), encoding="utf-8")
    assert lt.run_advisory(_args(wrapped), AGENT, fake, NOW) is not None


def test_an_unreadable_source_surfaces_as_a_warn_and_never_as_a_failed_claim(holder, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", AGENT)
    path = claim_file(tmp_path, "g-9")
    rc = lt.main(["--advisory", "--goal-file", str(path)], run=Fake(focus_rc=1, goals={"g-9": goal("g-9", "asp-99")}))
    out = capsys.readouterr().out
    assert rc == 0 and out.startswith("[aspirations-claim] WARN: lane-trace advisory skipped (LaneTraceError")
    rc = lt.main(["--advisory", "--goal-file", str(path)], run=Fake(board_rc=1, goals={"g-9": goal("g-9", "asp-99")}))
    assert rc == 0 and "coordination board was unreadable" in capsys.readouterr().out


def test_main_advisory_prints_the_line_for_the_loop_seat(holder, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", AGENT)
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")})
    assert lt.main(["--advisory", "--goal-file", str(claim_file(tmp_path, "g-9"))], run=fake) == 0
    assert "ADVISORY (g-115-12043): g-9 is outside" in capsys.readouterr().out


# ------------------------------------------------- the pre-claim pickup hint ()

def test_the_pickup_hint_names_the_exact_call_and_says_before_the_claim(holder):
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")})
    line = lt.pickup_hint("g-9", AGENT, run=fake, now=NOW)
    assert line.startswith("[goal-pickup-coord] ADVISORY (g-115-12043): g-9 is outside the boosted lanes (asp-10, asp-20)")
    assert "post it BEFORE the claim: bash core/scripts/lane-trace.sh --goal g-9 --verdict <V> --eligible <N>" in line
    assert "\n" not in line
    assert any("--full" in c[1] for c in fake.calls if c[0] == "aspirations-query.sh")     # no tags held: a full read


def test_the_pickup_hint_judges_the_callers_tags_and_then_reads_cheaply(holder):
    fake = Fake(goals={"g-core": goal("g-core", "asp-20")})
    assert lt.pickup_hint("g-core", AGENT, tags=["core"], run=fake, now=NOW) is None       # in-lane by its tag
    assert "board-read.sh" not in fake.names()
    assert all("--full" not in c[1] for c in fake.calls if c[0] == "aspirations-query.sh")
    other = Fake(goals={"g-core": goal("g-core", "asp-20")})
    assert lt.pickup_hint("g-core", AGENT, tags=["docs"], run=other, now=NOW) is not None   # scoped lane, tag absent


def test_the_pickup_hint_is_silent_for_an_in_lane_pick_or_a_standing_trace(holder):
    assert lt.pickup_hint("g-1", AGENT, run=Fake(goals={"g-1": goal("g-1", "asp-10")}), now=NOW) is None
    board = [post(tags=["pm-first-trace", "g-9", AGENT], text="PM-FIRST TRACE for g-9")]
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")}, board=board)
    assert lt.pickup_hint("g-9", AGENT, run=fake, now=NOW) is None


@pytest.mark.parametrize("body_wm,agent", [("/x/working-memory.yaml", AGENT), (None, "agent-missing"), (None, "")])
def test_the_pickup_hint_spawns_nothing_for_a_worker_body_or_a_non_holder(holder, monkeypatch, body_wm, agent):
    if body_wm:
        monkeypatch.setenv("BODY_WM_PATH", body_wm)
    fake = Fake(goals={"g-9": goal("g-9", "asp-99")})
    assert lt.pickup_hint("g-9", agent, run=fake, now=NOW) is None
    assert fake.calls == []


def test_the_pickup_hint_raises_on_an_unreadable_source(holder):
    with pytest.raises(lt.LaneTraceError):
        lt.pickup_hint("g-9", AGENT, run=Fake(goals={"g-9": goal("g-9", "asp-99")}, board_rc=1), now=NOW)


def test_the_pickup_hint_runs_every_script_as_the_picking_agent(holder, monkeypatch):
    fake, seen = Fake(goals={"g-9": goal("g-9", "asp-99")}), []

    def spy(cmd, input_text=None, timeout=None, env=None):
        seen.append((env or {}).get("MIND_AGENT"))
        return fake(cmd, input_text=input_text, env=env)

    monkeypatch.setattr(lt, "_run", spy)
    assert lt.pickup_hint("g-9", AGENT, now=NOW)
    assert seen and set(seen) == {AGENT}


# ------------------------------------------------------- the pre-claim hold ()

SEAT = "sid-seat"


@pytest.fixture
def seat(holder, monkeypatch):
    """The caller is AGENT's loop seat: this box's running-session-id names its session."""
    (holder / AGENT / "session" / "running-session-id").write_text(SEAT + "\n", encoding="utf-8")
    monkeypatch.setenv("MIND_SID", SEAT)
    return holder


@pytest.fixture
def fired(monkeypatch):
    rows = []
    monkeypatch.setattr(lt, "_log_hold", lambda decision, goal_id, agent, **kw: rows.append((decision, goal_id, kw)))
    return rows


def _hold(fake, gid="g-9", agent=AGENT, override=None):
    out = []
    rc = lt.run_hold(argparse.Namespace(goal=gid, override_reason=override), agent, fake, NOW, out=out.append)
    return rc, "\n".join(out)


def _outside(**fake):
    return Fake(**{"goals": {"g-9": goal("g-9", "asp-99")}, **fake})


def test_the_hold_refuses_the_seats_untraced_outside_claim_and_names_the_exact_call(seat, fired):
    rc, text = _hold(_outside())
    assert rc == lt.HELD_RC == 10
    assert text.startswith("[aspirations-claim] HELD, NOT CLAIMED (g-353-13607): g-9 is outside the boosted lanes (asp-10, asp-20)")
    assert 'bash core/scripts/lane-trace.sh --goal g-9 --verdict <V> --eligible <N> --why "<reason>"' in text
    assert "Run this same claim again" in text and "do not abort or re-select" in text and "--override-lane-trace" in text
    assert fired == [("block", "g-9", {})]


@pytest.mark.parametrize("gid,row,board", [
    ("g-1", goal("g-1", "asp-10"), ()),
    ("g-s", goal("g-s", "asp-20", tags=["core"]), ()),
    ("g-9", goal("g-9", "asp-99", claimed_by=AGENT, status="in-progress"), ()),
    ("g-9", goal("g-9", "asp-99", claimed_by="agent-b", status="in-progress"), ()),
    ("g-9", goal("g-9", "asp-99"), [post(tags=["pm-first-trace", "g-9", AGENT], minutes_ago=110)]),
], ids=["in-lane", "scoped-lane-by-tag", "own-claim", "partner-claim", "traced-110-min-ago"])
def test_the_hold_lets_through_what_owes_no_trace(seat, fired, gid, row, board):
    fake = Fake(goals={gid: row}, board=board)
    assert _hold(fake, gid=gid) == (0, "")
    assert fired == [("pass", gid, {})]
    assert ("board-read.sh" in fake.names()) is bool(board)     # an in-lane or claimed goal never reads it


@pytest.mark.parametrize("row", [
    post(tags=["pm-first-trace", "g-9", AGENT], minutes_ago=130),
    post(author="agent-b", tags=["pm-first-trace", "g-9"], minutes_ago=2),
    post(type_="claim", tags=["g-9"], text="PM-first CLAIM g-9", minutes_ago=2),
    post(tags=["pm-first-trace", "g-7", AGENT], text="PM-FIRST TRACE for g-7. SCORER: the scorer's top is g-9"),
], ids=["older-than-the-window", "a-partners-trace", "a-claim-announce", "another-picks-trace"])
def test_the_hold_is_not_lifted_by_what_is_not_this_agents_standing_trace(seat, fired, row):
    assert _hold(_outside(board=[row]))[0] == lt.HELD_RC


def test_an_override_claims_and_is_recorded_and_a_blank_one_is_none(seat, fired):
    assert _hold(_outside(), override="above the lane floor: 7d 40%") == (0, "")
    assert _hold(_outside(), override="  ")[0] == lt.HELD_RC
    assert fired == [("override", "g-9", {"override_reason": "above the lane floor: 7d 40%"}), ("block", "g-9", {})]


@pytest.mark.parametrize("broken", [{"board_rc": 1}, {"focus_rc": 1}, {"goals": {}}], ids=["board", "focus", "goal"])
def test_an_unreadable_source_warns_and_lets_the_claim_through(seat, fired, broken):
    rc, text = _hold(_outside(**broken))
    assert rc == 0
    assert text.startswith("[aspirations-claim] WARN: lane-trace hold skipped, claiming without it (LaneTraceError")
    assert [(d, g) for d, g, _ in fired] == [("fail_open", "g-9")]


def test_the_hold_arms_only_for_the_loop_seat_of_a_rule_holder(holder, fired, monkeypatch):
    def stands_down(agent=AGENT):
        fake = _outside()
        assert _hold(fake, agent=agent) == (0, "") and fake.calls == []

    stands_down()                                                       # no session id
    monkeypatch.setenv("MIND_SID", SEAT)
    stands_down()                                                       # no running loop recorded on this box
    running = holder / AGENT / "session" / "running-session-id"
    running.write_text("sid-other\n", encoding="utf-8")
    stands_down()                                                       # an observer or assistant session
    running.write_text(SEAT, encoding="utf-8")
    monkeypatch.setenv("BODY_WM_PATH", "/x/working-memory.yaml")
    stands_down()                                                       # a worker Body
    monkeypatch.delenv("BODY_WM_PATH")
    (holder / "agent-c" / "session").mkdir(parents=True)
    (holder / "agent-c" / "session" / "running-session-id").write_text(SEAT, encoding="utf-8")
    (holder / "agent-c" / "self.md").write_text("# Self\nSee agent-a/self.md 'PM-First Gate Before Coding'.\n", encoding="utf-8")
    stands_down(agent="agent-c")                                        # points at the rule, does not hold it
    assert fired == []
    assert _hold(_outside())[0] == lt.HELD_RC                           # control: the same seat, armed


def test_main_hold_exits_ten_only_for_a_held_claim(seat, fired, capsys):
    argv = ["--hold", "--goal", "g-9", "--agent", AGENT]
    assert lt.main(argv + ["--override-reason="], run=_outside()) == lt.HELD_RC
    assert "HELD, NOT CLAIMED" in capsys.readouterr().out
    assert lt.main(argv + ["--override-reason=seat above the floor"], run=_outside()) == 0
    assert capsys.readouterr().out == ""


# ------------------------------------------------------------------- the trace

def _trace_args(**over):
    base = dict(goal="g-pick", verdict="", eligible="", why="", why_file=None, passed_over=None, dry_run=False,
                allow_in_lane=False, rederived=None)
    base.update(over)
    return argparse.Namespace(**base)


def _lines():
    out, err = [], []
    return out, err, out.append, err.append


def test_a_dry_run_prints_the_trace_and_its_tags_and_posts_nothing(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-99"), "g-lane": goal("g-lane", "asp-10")})
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(dry_run=True), AGENT, fake, NOW, out=o, err=e) == 0
    text = "\n".join(out)
    assert "DRY RUN: nothing posted" in text and "TAGS: pm-first-trace,g-pick,agent-a" in text
    assert '- g-lane "Title of g-lane" (asp-10, scorer rank 1, score 9.5, unclaimed (pending))' in text
    assert "a real post still needs: --verdict, --eligible, --why" in text
    assert "board-post.sh" not in fake.names()


def test_a_real_post_without_the_judgement_half_is_refused(holder):
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-99")})
    out, err, o, e = _lines()
    rc = lt.run_trace(_trace_args(verdict="NON-COMPLIANCE"), AGENT, fake, NOW, out=o, err=e)
    assert rc == 2 and "REFUSED" in err[0] and "--eligible, --why" in err[0]
    assert "board-post.sh" not in fake.names()


def test_a_real_post_sends_the_composed_body_on_stdin_with_the_three_tags(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-99"), "g-lane": goal("g-lane", "asp-10", claimed_by="agent-b",
                                                                        status="in-progress")})
    out, err, o, e = _lines()
    args = _trace_args(verdict="EXHAUSTION", eligible="1", why="the one lane goal is held by agent-b")
    assert lt.run_trace(args, AGENT, fake, NOW, out=o, err=e) == 0
    assert out == ["POSTED msg-new-1"]
    name, cmd, stdin = [c for c in fake.calls if c[0] == "board-post.sh"][0]
    assert cmd[2:] == ["--channel", "coordination", "--type", "reasoning", "--tags", "pm-first-trace,g-pick,agent-a"]
    assert "held by agent-b" in stdin and "VERDICT: EXHAUSTION." in stdin
    assert "ELIGIBLE LANE GOALS: 1 (stated by the caller; this call does not count lane goals)." in stdin
    assert "WHY: the one lane goal is held by agent-b" in stdin


def test_the_inert_banner_supplies_the_eligible_count_when_the_caller_gives_none(holder):
    banner = ("[goal-selector] ⚠ STRATEGIC-FOCUS INERT: the standing directive names 2 lane(s) (asp-10, asp-20) and ZERO of "
              "their goals reached the ranked pool, so directive_boost applies to nothing")
    write_verdict(holder, ["g-x"], banners={"strategic_focus": [banner]})
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-99"), "g-x": goal("g-x", "asp-99")})
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", why="w"), AGENT, fake, NOW, out=o, err=e) == 0
    stdin = [c for c in fake.calls if c[0] == "board-post.sh"][0][2]
    assert "ELIGIBLE LANE GOALS: 0 in this box's ranked pool (the selector's own INERT banner" in stdin


def test_a_pick_inside_a_lane_is_refused_unless_the_caller_allows_it(holder):
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-10")})
    out, err, o, e = _lines()
    args = _trace_args(verdict="V", eligible="1", why="w")
    assert lt.run_trace(args, AGENT, fake, NOW, out=o, err=e) == 3
    assert "g-pick is inside the boosted lanes, so no trace is owed" in err[0] and "board-post.sh" not in fake.names()
    args = _trace_args(verdict="V", eligible="1", why="w", allow_in_lane=True)
    assert lt.run_trace(args, AGENT, fake, NOW, out=o, err=e) == 0 and "board-post.sh" in fake.names()


def test_caller_named_lane_goals_are_read_and_listed_beside_the_scorers(holder):
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-99"), "g-named": goal("g-named", "asp-10", claimed_by="agent-b",
                                                                         status="in-progress"),
                       "g-off": goal("g-off", "asp-99")})
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(dry_run=True, passed_over="g-named, g-off"), AGENT, fake, NOW, out=o, err=e) == 0
    text = "\n".join(out)
    assert '- g-named "Title of g-named" (asp-10, named by the caller, held by agent-b)' in text
    assert "NAMED BY THE CALLER BUT NOT IN A BOOSTED LANE: g-off." in text


def test_why_can_come_from_a_file(holder, tmp_path):
    why = tmp_path / "why.txt"
    why.write_text("  reason read from a file\n", encoding="utf-8")
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-99")})
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="0", why_file=str(why)), AGENT, fake, NOW, out=o, err=e) == 0
    assert "WHY: reason read from a file" in [c for c in fake.calls if c[0] == "board-post.sh"][0][2]


def test_an_unreadable_pick_is_an_error_and_never_a_post(holder, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", AGENT)
    fake = Fake(goals={})
    rc = lt.main(["--goal", "g-nope", "--verdict", "V", "--eligible", "1", "--why", "w"], run=fake)
    assert rc == 1 and "the pick g-nope has no readable record" in capsys.readouterr().err
    assert "board-post.sh" not in fake.names()


def test_a_failed_board_post_is_reported_not_swallowed(holder):
    fake = Fake(goals={"g-pick": goal("g-pick", "asp-99")}, post_rc=1)
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, fake, NOW, out=o, err=e) == 1
    assert "board-post failed (rc=1): denied" in err[0] and out == []


def test_a_trace_needs_a_goal_and_an_agent(holder):
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(goal=None), AGENT, Fake(), NOW, out=o, err=e) == 2
    assert lt.run_trace(_trace_args(), None, Fake(), NOW, out=o, err=e) == 2


# ---------------------------------------------------------------- the repeat pass-over ()

def _repeat_fake(board, **extra):
    lane = dict(goal("g-lane", "asp-10"), progress_note="n\n[appended:ruling-1124]", last_modified="2026-11-24T10:55:00")
    return Fake(goals={"g-pick": goal("g-pick", "asp-99"), "g-lane": lane}, board=board, **extra)


def test_a_repeat_pass_over_is_named_and_a_real_post_is_refused_without_a_rederived_premise(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = _repeat_fake([trace_post("g-lane", 180)])
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(dry_run=True), AGENT, fake, NOW, out=o, err=e) == 0
    text = "\n".join(out)
    assert ("REPEAT PASS-OVER: g-lane is the scorer's top unclaimed lane goal and this is pass-over number 2 of it by agent-a "
            "in the last 24 h (earlier: msg-agent-a-180 (11-24 09:00Z))") in text
    assert "PREMISE RE-DERIVED (guard-4942): <required to post: --rederived>" in text
    assert "a real post still needs: --verdict, --eligible, --why, --rederived" in text
    out2, err2, o2, e2 = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, fake, NOW, out=o2, err=e2) == 2
    assert len(err2) == 1 and "pass-over number 2" in err2[0] and "--rederived" in err2[0]
    assert "newest note: [appended:ruling-1124]; record last modified 2026-11-24T10:55:00" in err2[0]
    assert out2 == [] and "board-post.sh" not in fake.names()


def test_a_repeat_premise_that_names_the_passed_over_goal_and_a_z_clock_posts(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = _repeat_fake([trace_post("g-lane", 180)])
    out, err, o, e = _lines()
    premise = "  g-lane's newest note says the work left is a read; re-measured at 11:52Z  "
    args = _trace_args(verdict="V", eligible="1", why="w", rederived=premise)
    assert lt.run_trace(args, AGENT, fake, NOW, out=o, err=e) == 0 and out == ["POSTED msg-new-1"]
    stdin = [c for c in fake.calls if c[0] == "board-post.sh"][0][2]
    assert "REPEAT PASS-OVER: g-lane" in stdin
    assert "PREMISE RE-DERIVED (guard-4942): g-lane's newest note says the work left is a read; re-measured at 11:52Z\n" in stdin
    assert lt.parse_trace(stdin)["rederived"] == premise.strip()


def test_a_repeat_premise_that_only_justifies_the_pick_is_refused(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = _repeat_fake([trace_post("g-lane", 180)])
    out, err, o, e = _lines()
    # Justifies the pick without naming the goal passed over and without a Z clock.
    args = _trace_args(verdict="V", eligible="1", why="w", rederived="the note says the work left is a read; re-read the deposit")
    assert lt.run_trace(args, AGENT, fake, NOW, out=o, err=e) == 2
    assert len(err) == 1 and "pass-over number 2" in err[0] and "--rederived" in err[0]
    assert "the premise is present but missing: the passed-over goal id (g-lane); a Z clock (HH:MMZ)" in err[0]
    assert "board-post.sh" not in fake.names()


def test_a_repeat_premise_with_the_goal_id_but_no_z_clock_is_refused(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = _repeat_fake([trace_post("g-lane", 180)])
    out, err, o, e = _lines()
    args = _trace_args(verdict="V", eligible="1", why="w", rederived="g-lane's note says the work left is a read")
    assert lt.run_trace(args, AGENT, fake, NOW, out=o, err=e) == 2
    assert len(err) == 1 and "pass-over number 2" in err[0] and "--rederived" in err[0]
    assert "the premise is present but missing: a Z clock (HH:MMZ)" in err[0]
    assert "board-post.sh" not in fake.names()


def test_a_repeat_premise_with_a_z_clock_but_no_goal_id_is_refused(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = _repeat_fake([trace_post("g-lane", 180)])
    out, err, o, e = _lines()
    args = _trace_args(verdict="V", eligible="1", why="w", rederived="re-measured at 11:52Z, the note says the work left is a read")
    assert lt.run_trace(args, AGENT, fake, NOW, out=o, err=e) == 2
    assert len(err) == 1 and "pass-over number 2" in err[0] and "--rederived" in err[0]
    assert "the premise is present but missing: the passed-over goal id (g-lane)" in err[0]
    assert "board-post.sh" not in fake.names()


def test_the_repeat_check_asks_the_board_for_this_agents_traces_of_the_last_24_hours(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = _repeat_fake([])
    lt.run_trace(_trace_args(dry_run=True), AGENT, fake, NOW, out=_lines()[2], err=_lines()[3])
    reads = [c[1] for c in fake.calls if c[0] == "board-read.sh"]
    assert len(reads) == 1
    cmd = reads[0]
    assert cmd[cmd.index("--tag") + 1] == "pm-first-trace" and cmd[cmd.index("--author") + 1] == AGENT
    assert cmd[cmd.index("--since") + 1] == "2026-11-23T12:00:00"


def test_a_first_pass_over_needs_no_premise_and_a_third_still_needs_one(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    first = _repeat_fake([trace_post("g-lane", 60 * 30), trace_post("g-lane", 100, author="agent-b")])  # neither counts
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, first, NOW, out=o, err=e) == 0
    stdin = [c for c in first.calls if c[0] == "board-post.sh"][0][2]
    assert "REPEAT" not in stdin and "PREMISE" not in stdin
    third = _repeat_fake([trace_post("g-lane", 200), trace_post("g-lane", 100)])
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, third, NOW, out=o, err=e) == 2
    assert "pass-over number 3" in err[0] and "board-post.sh" not in third.names()


def test_a_pass_over_that_is_not_a_decline_costs_no_board_read_and_asks_for_no_premise(holder):
    write_verdict(holder, ["g-pick", "g-lane"])                                  # the lane goal is rank 2, not the scorer's top
    fake = _repeat_fake([trace_post("g-lane", 180)])
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, fake, NOW, out=o, err=e) == 0
    assert "board-read.sh" not in fake.names() and "REPEAT" not in [c for c in fake.calls if c[0] == "board-post.sh"][0][2]
    write_verdict(holder, ["g-lane", "g-pick"])
    held = Fake(goals={"g-pick": goal("g-pick", "asp-99"), "g-lane": goal("g-lane", "asp-10", claimed_by="agent-b", status="in-progress")},
                board=[trace_post("g-lane", 180)])
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, held, NOW, out=o, err=e) == 0
    assert "board-read.sh" not in held.names()                                   # held by a partner: nothing was declined


def test_the_repeat_check_never_blocks_the_post_and_says_when_it_did_not_run(holder):
    write_verdict(holder, ["g-lane", "g-pick"])
    fake = _repeat_fake([], board_rc=1)
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, fake, NOW, out=o, err=e) == 0
    stdin = [c for c in fake.calls if c[0] == "board-post.sh"][0][2]
    assert "REPEAT CHECK: not run (the coordination board read failed), so whether this is a repeat pass-over of g-lane is not known from here." in stdin
    assert "PREMISE" not in stdin


def test_an_unexpected_error_in_the_repeat_check_never_blocks_the_post(holder, monkeypatch):
    write_verdict(holder, ["g-lane", "g-pick"])

    def boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(lt, "prior_declines", boom)
    fake = _repeat_fake([])
    out, err, o, e = _lines()
    assert lt.run_trace(_trace_args(verdict="V", eligible="1", why="w"), AGENT, fake, NOW, out=o, err=e) == 0
    assert "REPEAT CHECK: not run (RuntimeError: boom)" in [c for c in fake.calls if c[0] == "board-post.sh"][0][2]


# --------------------------------------------------------------------- wiring

def test_the_claim_wrapper_runs_the_advisory_after_the_banners_and_before_the_claimed_by_return():
    text = (SCRIPTS / "aspirations-claim.sh").read_text(encoding="utf-8")
    call = 'lane-trace.sh" --advisory --goal-file -'
    assert text.count(call) == 1, "the claim wrapper must call the advisory exactly once"
    pos = text.index(call)
    assert text.index('board-triage.sh" claim-replies') < pos < text.index(CLAIMED_BY_RETURN)
    guard = 'if [ -z "$' + '{BODY_WM_PATH:-}" ] && [ -f "$CORE_ROOT/scripts/lane-trace.sh" ]; then'
    assert 0 < pos - text.rindex(guard, 0, pos) < 400, "the worker guard must sit directly on the advisory call"
    assert ">&2 || true" in text[pos: text.index("fi\n", pos)]           # stderr, fail-open
    done = subprocess.run([BASH, "-n", (SCRIPTS / "aspirations-claim.sh").as_posix()], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_shell_wrapper_launches_the_engine():
    done = subprocess.run([BASH, (SCRIPTS / "lane-trace.sh").as_posix(), "--help"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "usage: lane-trace.sh" in done.stdout
    assert os.access(SCRIPTS / "lane-trace.sh", os.X_OK)
