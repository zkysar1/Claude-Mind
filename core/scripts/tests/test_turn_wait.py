"""A holder's watch for its merge TURN ().

The sequencer's wake of a TURN's goal leaves a CLAIMED goal alone, and claim-top's hint reaches
only a Body that claims, so a session that keeps its goal claimed while its PR waits learned of its
TURN from nothing: it watched for the merge, the TURN passed unstarted, and the PR lost its turn.
turn_open.wait_for_turn is that holder's watch. These tests drive it with an in-memory board and a
fake clock; the CLI test swaps the board reader.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import turn_open  # noqa: E402

GOAL = "g-100-2"
OTHER = "g-100-3"
T0 = datetime(2026, 1, 5, 12, 0, 0)


def _stamp(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def _turn(pid, at, goal=GOAL, expires_min=25):
    return {"id": pid, "timestamp": _stamp(at),
            "text": "TURN: service PR 7 -> dev (%s). The turn is open now." % goal,
            "tags": ["turn-open", "target:%s" % goal,
                     "expires:" + _stamp(at + timedelta(minutes=expires_min))]}


def _reply(pid, at, to, text):
    """A reply that carries no goal tag (the shape  measured)."""
    return {"id": pid, "timestamp": _stamp(at), "reply_to": to, "text": text, "tags": []}


def _cutoff(since, now):
    """The board's `since` filter as the daemon resolves it: a <int><s|m|h|d>
    duration is a window back from now, an absolute timestamp is itself."""
    import re as _re
    m = _re.fullmatch(r"(\d+)([smhd])", since or "")
    if m:
        unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m.group(2)]
        return now - timedelta(**{unit: int(m.group(1))})
    try:
        return datetime.fromisoformat(since)
    except (ValueError, TypeError):
        return now - timedelta(days=365)


class Board:
    """Posts appear once the fake clock passes their time; a tag read returns tagged posts only;
    a `since` read drops posts older than the window (g-370-12614 F1: the watch's window must
    cover the start-bys, so the fake board must apply the same filter the daemon applies)."""

    def __init__(self, posts, broken=False):
        self.posts, self.broken, self.now, self.reads = posts, broken, T0, []

    def now_fn(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)

    def read(self, since, tag):
        self.reads.append((since, tag))
        if self.broken:
            return None
        cutoff = _cutoff(since, self.now)
        seen = [p for p in self.posts
                if p["timestamp"] <= _stamp(self.now) and p["timestamp"] >= _stamp(cutoff)]
        return [p for p in seen if tag is None or tag in p.get("tags", [])]


def _wait(board, **kw):
    return turn_open.wait_for_turn(GOAL, board.read, now_fn=board.now_fn, sleep=board.sleep, **kw)


def test_the_watch_ends_when_the_turn_opens():
    board = Board([_turn("t1", T0 + timedelta(minutes=10))])
    verdict, turn, reads, failed = _wait(board, timeout_s=3600)
    assert (verdict, turn["id"], failed) == ("open", "t1", 0)
    assert T0 + timedelta(minutes=10) <= board.now <= T0 + timedelta(minutes=11)


def test_another_goals_turn_and_a_lapsed_turn_do_not_end_it():
    board = Board([_turn("t-other", T0, goal=OTHER),
                   _turn("t-lapsed", T0 - timedelta(hours=1), expires_min=25)])
    verdict, turn, _, _ = _wait(board, timeout_s=1800)
    assert (verdict, turn) == ("timeout", None)


@pytest.mark.parametrize("text", ["TURN STARTED: service PR 7", "TURN RESULT: service PR 7 STOPS"])
def test_a_turn_already_started_or_ended_does_not_end_it(text):
    board = Board([_turn("t1", T0), _reply("r1", T0 + timedelta(minutes=1), "t1", text)])
    board.now = T0 + timedelta(minutes=2)
    verdict, turn, _, _ = _wait(board, timeout_s=600)
    assert (verdict, turn) == ("timeout", None)


def test_a_turn_posted_more_than_six_hours_before_the_watch_is_still_found():
    """ F1: long-lead TURNs carry start-bys about 24 h out, so a
    watch started more than 6 h after one must still see it. The board's `since` filter drops
    posts older than the window, so this test fails while the window is 6 h."""
    board = Board([_turn("t-old", T0 - timedelta(hours=7), expires_min=24 * 60)])
    verdict, turn, _, _ = _wait(board, timeout_s=600)
    assert (verdict, turn["id"]) == ("open", "t-old")
    assert board.reads[0][0] == turn_open._WAIT_SINCE


def test_the_next_turn_ends_it_after_an_earlier_one_was_started():
    board = Board([_turn("t1", T0), _reply("r1", T0 + timedelta(minutes=1), "t1", "TURN STARTED"),
                   _turn("t2", T0 + timedelta(minutes=40))])
    board.now = T0 + timedelta(minutes=30)
    verdict, turn, _, _ = _wait(board, timeout_s=3600)
    assert (verdict, turn["id"]) == ("open", "t2")


def test_a_board_it_cannot_read_ends_the_watch_instead_of_waiting():
    board = Board([], broken=True)
    verdict, turn, reads, failed = _wait(board, timeout_s=86400, max_failures=5)
    assert (verdict, turn, reads, failed) == ("unreadable", None, 5, 5)


def test_the_script_names_the_turn_and_its_start_by(monkeypatch, capsys):
    turn = _turn("t9", datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1))
    monkeypatch.setattr(turn_open, "_read_coordination", lambda since, tag: [turn])
    assert turn_open.main([GOAL]) == 0
    out = capsys.readouterr().out
    assert "TURN OPEN for %s: t9" % GOAL in out
    assert turn["tags"][2][len("expires:"):] in out and "TURN STARTED" in out


def test_the_script_tells_a_lane_hold_turn_to_post_hold_before_merging(monkeypatch, capsys):
    """ F3: a TURN with a dedicated lane hold needs the holder's status posted before
    the merge, so the watch says so instead of only 'post TURN STARTED, then merge'."""
    turn = _turn("t9", datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1))
    monkeypatch.setattr(turn_open, "_read_coordination", lambda since, tag: [turn])
    assert turn_open.main([GOAL]) == 0
    out = capsys.readouterr().out
    assert "dedicated lane hold" in out and "BEFORE merging" in out


def test_the_script_refuses_what_is_not_a_goal_id():
    with pytest.raises(SystemExit) as err:
        turn_open.main(["7"])
    assert err.value.code == 2


# : a READY may name another session to take the turn. The holder's watch then stays
# quiet until the TURN is close to its start-by with nobody on it.


def test_a_takeover_watch_waits_until_the_turn_is_close_to_its_start_by():
    board = Board([_turn("t1", T0 + timedelta(minutes=10), expires_min=25)])
    verdict, turn, _, _ = _wait(board, timeout_s=3600, takeover_min=5)
    assert (verdict, turn["id"]) == ("open", "t1")
    assert T0 + timedelta(minutes=30) <= board.now <= T0 + timedelta(minutes=31)


def test_a_takeover_watch_stays_quiet_once_the_turn_is_started():
    board = Board([_turn("t1", T0 + timedelta(minutes=10)),
                   _reply("r1", T0 + timedelta(minutes=15), "t1", "TURN STARTED: service PR 7")])
    verdict, turn, _, _ = _wait(board, timeout_s=3600, takeover_min=5)
    assert (verdict, turn) == ("timeout", None)


def test_a_takeover_watch_still_covers_a_later_turn_of_the_same_goal():
    board = Board([_turn("t1", T0 + timedelta(minutes=10)),
                   _reply("r1", T0 + timedelta(minutes=12), "t1", "TURN STARTED: service PR 7"),
                   _turn("t2", T0 + timedelta(minutes=40))])
    verdict, turn, _, _ = _wait(board, timeout_s=7200, takeover_min=5)
    assert (verdict, turn["id"]) == ("open", "t2")
    assert T0 + timedelta(minutes=60) <= board.now <= T0 + timedelta(minutes=61)


def test_a_takeover_watch_outlasts_its_timeout_while_a_turn_waits():
    board = Board([_turn("t1", T0 + timedelta(minutes=10), expires_min=24 * 60)])
    verdict, turn, _, _ = _wait(board, timeout_s=3600, takeover_min=5, every_s=600)
    assert (verdict, turn["id"]) == ("open", "t1")
    assert board.now >= T0 + timedelta(hours=24, minutes=5)


def test_the_script_says_the_turn_is_the_holders_again(monkeypatch, capsys):
    turn = _turn("t9", datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=22))
    monkeypatch.setattr(turn_open, "_read_coordination", lambda since, tag: [turn])
    assert turn_open.main([GOAL, "--takeover", "5"]) == 0
    out = capsys.readouterr().out
    assert "NOBODY STARTED" in out and "TURN OPEN for %s: t9" % GOAL in out


def test_the_script_refuses_a_takeover_of_less_than_a_minute(capsys):
    with pytest.raises(SystemExit) as err:
        turn_open.main([GOAL, "--takeover", "0"])
    assert err.value.code == 2
    assert "--takeover takes minutes" in capsys.readouterr().err


def test_a_pr_watch_ends_on_its_own_prs_turn_behind_an_older_open_one():
    """: a goal that carries several PRs gets a TURN for each. The watch saw only the
    oldest open one, so the holder of a later PR was never told of its own."""
    second = dict(_turn("t2", T0 + timedelta(minutes=1)), text="TURN: other PR 8 -> dev (%s)." % GOAL)
    board = Board([_turn("t1", T0), second])
    board.now = T0 + timedelta(minutes=2)
    verdict, turn, _, _ = _wait(board, timeout_s=600, pr="other#8")
    assert (verdict, turn["id"]) == ("open", "t2")


def test_a_finished_turn_does_not_close_a_later_one_of_the_same_goal():
    """: the finished TURN was taken out of the rows, so its TURN STARTED reply read
    as unthreaded and closed the later TURN of the same goal."""
    board = Board([_turn("t1", T0), _turn("t2", T0 + timedelta(minutes=5)),
                   _reply("r1", T0 + timedelta(minutes=8), "t1", "TURN STARTED: service PR 7 (%s)" % GOAL),
                   _reply("r2", T0 + timedelta(minutes=10), "t1", "TURN RESULT: service PR 7 (%s) MERGED" % GOAL)])
    board.now = T0 + timedelta(minutes=12)
    verdict, turn, _, _ = _wait(board, timeout_s=600)
    assert (verdict, turn and turn["id"]) == ("open", "t2")


def test_the_script_watches_the_pr_it_is_given(monkeypatch, capsys):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    second = dict(_turn("t2", now - timedelta(minutes=1)), text="TURN: other PR 8 -> dev (%s)." % GOAL)
    turns = [_turn("t1", now - timedelta(minutes=2)), second]
    monkeypatch.setattr(turn_open, "_read_coordination", lambda since, tag: turns)
    assert turn_open.main([GOAL, "--pr", "other#8"]) == 0
    assert "TURN OPEN for %s: t2" % GOAL in capsys.readouterr().out


def _record(pid, at, prs=(7, 8), goals=(GOAL, OTHER), repo="service"):
    """The merge job's record of one set it merged: no TURN was opened for any of them."""
    return {"id": pid, "timestamp": _stamp(at), "text": "BATCH MERGED RECORD, %s dev" % repo,
            "tags": ["merged-record", repo] + ["pr-%d" % n for n in prs] + ["target:" + g for g in goals]}


@pytest.mark.parametrize("pr", ["Service#7", "7", None])
def test_the_watch_ends_when_the_change_was_merged_in_a_set(pr):
    """2026-12-28: the merge job landed a PR with 15 others at 11:13Z, and its holder's watch waited on
    for a TURN that could not come any more (g-370-12719)."""
    board = Board([_record("m1", T0 + timedelta(minutes=10))])
    verdict, post, _, failed = _wait(board, timeout_s=3600, pr=pr)
    assert (verdict, post["id"], failed) == ("merged", "m1", 0)
    assert T0 + timedelta(minutes=10) <= board.now <= T0 + timedelta(minutes=11)


def test_a_record_from_before_the_watch_counts_only_for_the_pr_it_names():
    board = Board([_record("m0", T0 - timedelta(hours=2))])
    assert _wait(board, timeout_s=120, pr="service#8")[0] == "merged"
    # nor does the record have to name the holder's goal: a READY can name another one
    assert _wait(Board([_record("m0", T0, goals=(OTHER,))]), timeout_s=120, pr="service#8")[0] == "merged"
    # without --pr it says nothing: the goal's earlier PR went in with it, and the holder waits for the next one
    board = Board([_record("m0", T0 - timedelta(hours=2))])
    assert _wait(board, timeout_s=120)[0] == "timeout"


@pytest.mark.parametrize("post, pr", [
    (_record("m1", T0, prs=(77, 70)), "service#7"),                                    # another number
    (_record("m1", T0, repo="other"), "service#7"),                                    # the same number in another repo
    (_record("m1", T0, goals=(OTHER,)), None),                                         # another goal
    (_record("m1", T0, goals=(OTHER,), repo="other"), "7"),                            # a bare number, in another repo's record
    (dict(_record("m1", T0), tags=["service", "pr-7", "target:" + GOAL]), "service#7"),   # no merge record
])
def test_a_record_of_something_else_does_not_end_the_watch(post, pr):
    assert _wait(Board([post]), timeout_s=120, pr=pr)[0] == "timeout"


def test_an_open_turn_comes_before_a_merge_record():
    """With --takeover the open TURN is not due yet, and an earlier record of the PR must not end the watch over it."""
    posts = [_turn("t1", T0), _record("m1", T0)]
    assert _wait(Board(posts), timeout_s=120)[:2] == ("open", posts[0])
    board = Board(posts)
    assert _wait(board, timeout_s=120, takeover_min=5, pr="service#7")[:2] == ("open", posts[0])
    assert board.now >= T0 + timedelta(minutes=20)


def test_a_reader_that_ignores_the_tag_does_not_make_a_turn_a_merge():
    """The TURN names the goal as a record does, and it has lapsed."""
    lapsed = _turn("t1", T0 - timedelta(hours=1))
    lapsed["tags"] += ["service", "pr-7"]
    board = Board([lapsed])
    got = turn_open.wait_for_turn(GOAL, lambda since, tag: board.read(since, None), now_fn=board.now_fn, sleep=board.sleep, timeout_s=120, pr="service#7")
    assert got[0] == "timeout"


def test_a_takeover_watch_ends_on_the_merge_of_the_pr_it_names_and_else_goes_on():
    """Without --pr it is still there for a later TURN of the same goal ()."""
    assert _wait(Board([_record("m1", T0)]), timeout_s=120, takeover_min=5, pr="service#7")[0] == "merged"
    assert _wait(Board([_record("m1", T0)]), timeout_s=120, takeover_min=5)[0] == "timeout"


def test_a_failed_read_of_the_records_does_not_end_the_watch():
    board = Board([_record("m1", T0)])
    seen = []

    def read(since, tag):
        seen.append(tag)
        return None if tag == "merged-record" and seen.count(tag) == 1 else board.read(since, tag)
    got = turn_open.wait_for_turn(GOAL, read, now_fn=board.now_fn, sleep=board.sleep, timeout_s=600, pr="7")
    assert got[0] == "merged" and seen.count("merged-record") == 2


def test_the_script_says_that_the_change_is_merged(monkeypatch, capsys):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr(turn_open, "_read_coordination", lambda since, tag: [_record("m1", now)] if tag == "merged-record" else [])
    assert turn_open.main([GOAL, "--pr", "service#7"]) == 5
    out = capsys.readouterr().out
    assert "MERGED ALREADY for %s: m1" % GOAL in out and "PR 7, 8)" in out and "no TURN comes" in out
