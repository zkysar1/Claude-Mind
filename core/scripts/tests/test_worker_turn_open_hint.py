"""test_worker_turn_open_hint.py -- claim-top surfaces an open merge TURN for a held goal ()
and for a goal it claims anew (g-370-12244, g-370-12268).

A held goal whose turn opened while its Body was parked or away never learned it: the
sequencer's wake of the TURN's goal (dev_sequencer_job._wake -> handoff-watch wake) leaves
a CLAIMED goal alone ("X holds it"), and no other mechanism pages the holder -- so the turn
lapsed untouched (measured 2026-12-08: TURN alpha-1155 for g-378-17621 opened 10:58Z, lapsed
11:28Z, no TURN STARTED, its holder gone). The holder learns things only on its own box, at
re-entry -- claim-top's HELD path. claim-top now prints one line per held goal whose TURN is
open (or lapsed) before the HELD line.

Pinned: an open TURN prints the TURN OPEN line naming the post and its start-by; a lapsed TURN
prints the TURN LAPSED line naming the re-post-READY remedy; a started TURN, no TURN, and a
board-read failure print nothing and never break claim-top (HELD rc 0 unchanged).

g-370-12244: the same line is printed on the CLAIMED path, before the PLAN and CLAIMED lines. A Body
that claimed a goal whose TURN was already open (measured 2026-12-10: claimed 16 minutes after the
TURN opened, 8 minutes before its start-by) got no start-by in its claim output, read for 17 minutes
and posted TURN STARTED 8 minutes late. The fix sat on a worker ref and never reached main, so the
same miss came again on 2026-12-12 (PutAyoEnvironmentDirectives PR 13, claimed 22 minutes after its
TURN, 6 minutes before the start-by; g-370-12268). Pinned on that path: the open line names the
post, the start-by and the minutes left and says the reply goes first; a lapsed TURN prints the
lapsed line; a started TURN, no TURN and a failed board read print nothing and the claim still ends
on CLAIMED; a recurring goal pays no board read; and the line is counted in the room the record is
given, so the CLAIMED line is never pushed past the harness cut.

g-370-12268: how the hint knows a TURN is started. A holder's TURN STARTED reply is a reply to the
TURN and carries no target:<goal> tag, so the board read filtered on that tag never returned it, and
the hint called a finished TURN open, or lapsed once its start-by had passed (measured over the 15
goals with a TURN in the 26 hours to 2026-12-12 06:50Z: all 15 had a TURN STARTED reply, and the old
hint printed LAPSED or OPEN for 13 of them). The canned board here answers as the board does, by tag
and by since, so a reply without the tag is found only by the second, untagged read of the replies.

g-391-168 fixed the same defect on main from another Body: its TURN RESULT counts as started too, and the
seat's own TURN RESULT carries no goal id, so the second read stays untagged (it keyed on the goal id).
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

SID = "worker-sid-turn"
AGENT = "alpha"


def _from_now(minutes):
    """A UTC stamp `minutes` from the moment of the call. Taken when the test runs:
    one taken at import ages while the chunk runs and the open TURN lapses (g-115-15513)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    return (now + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _post(pid, text, tags=None, reply_to=None, minutes_ago=10):
    return {"id": pid, "author": "alpha", "session_id": "", "channel": "coordination",
            "type": "directive", "text": text, "reply_to": reply_to,
            "timestamp": _from_now(-minutes_ago),
            "tags": tags or []}


def _open_turn():
    return _post("msg-20261208-105858-alpha-1155",
                 "TURN: Vinheim-Web-App PR 1116 -> dev (g-378-17621). The turn is open now.",
                 tags=["dev-plane-order", "turn-open", "pr-1116", "g-378-17621",
                       "target:g-378-17621", "requires_action_by:g-378-17621-holder",
                       "expires:" + _from_now(20)])


def _lapsed_turn():
    return _post("msg-20261208-105858-alpha-1155",
                 "TURN: Vinheim-Web-App PR 1116 -> dev (g-378-17621). The turn is open now.",
                 tags=["target:g-378-17621", "expires:" + _from_now(-5)])


def _held_row(gid="g-378-17621"):
    return [{"goal_id": gid, "source": "world", "verdict": "held", "recurring": False,
             "claimed_at": "2026-12-08T10:30:00", "title": "hold test", "role": "worker"}]


def _fake_board(monkeypatch, posts, rc=0, calls=None, untagged_rc=None):
    """Point _turn_open_hint's board-read at canned posts, answered the way the board answers: a read
    with --tag keeps only the posts that carry the tag, and --since drops the older ones. Each read's
    argv is appended to `calls`; `untagged_rc` is the return code of a read without a tag (it
    defaults to `rc`)."""
    def run(argv, *a, **k):
        if calls is not None:
            calls.append(list(argv))
        tag = argv[argv.index("--tag") + 1] if "--tag" in argv else None
        since = argv[argv.index("--since") + 1] if "--since" in argv else ""
        rows = [p for p in posts if (tag is None or tag in p.get("tags", [])) and p["timestamp"] >= since]
        code = rc if tag is not None or untagged_rc is None else untagged_rc

        class _P:
            returncode = code
            stdout = "\n".join(json.dumps(p) for p in rows)
            stderr = ""
        return _P()
    monkeypatch.setattr(we.subprocess, "run", run)


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run claim-top over a stand-in walk whose one kept row is a held goal.

    `go` takes the board's posts, answered by tag and by since as the board answers them; `calls`
    collects each read's argv and `untagged_rc` is the return code of a read with no tag."""
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": "g-378-17621"}), encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(_held_row()), ""))
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)

    def go(posts, rc=0, calls=None, untagged_rc=None):
        _fake_board(monkeypatch, posts, rc, calls, untagged_rc)
        out_rc = we._main(["claim-top"])
        cap = capsys.readouterr()
        return out_rc, cap.out.strip().splitlines(), cap.err

    return go


def test_an_open_turn_is_surfaced_before_the_held_line(run):
    rc, out, err = run([_open_turn()])
    assert rc == 0
    assert out[-1] == "HELD g-378-17621"
    turn_lines = [l for l in out if "TURN OPEN for g-378-17621" in l]
    assert len(turn_lines) == 1, out
    assert "msg-20261208-105858-alpha-1155" in turn_lines[0]
    assert "TURN STARTED" in turn_lines[0]


def test_a_lapsed_turn_says_re_post_ready(run):
    rc, out, err = run([_lapsed_turn()])
    assert rc == 0
    lapsed = [l for l in out if "TURN LAPSED for g-378-17621" in l]
    assert len(lapsed) == 1, out
    assert "READY" in lapsed[0]


def test_a_started_turn_surfaces_nothing(run):
    started = _post("msg-20261208-110500-alpha-1160", "TURN STARTED: Vinheim-Web-App PR 1116",
                    reply_to="msg-20261208-105858-alpha-1155", minutes_ago=2)
    rc, out, err = run([_open_turn(), started])
    assert rc == 0
    assert not [l for l in out if "TURN OPEN" in l or "TURN LAPSED" in l], out


def test_no_turn_surfaces_nothing(run):
    rc, out, err = run([])
    assert rc == 0
    assert out[-1] == "HELD g-378-17621"
    assert not [l for l in out if "TURN OPEN" in l or "TURN LAPSED" in l], out


def test_a_board_read_failure_never_breaks_claim_top(run):
    rc, out, err = run([], rc=1)
    assert rc == 0
    assert out[-1] == "HELD g-378-17621"


# ---- : a started TURN is read from the replies, not from the tag -----------------

def _started(turn_id="msg-20261208-105858-alpha-1155", minutes_ago=2):
    """A holder's TURN STARTED reply as holders post it: a reply to the TURN that carries no target: tag
    (the replies of the TURNs started 2026-12-12 05:58 and 06:16 carried none)."""
    return _post("msg-20261208-110500-alpha-1160", "TURN STARTED: Vinheim-Web-App PR 1116 -> dev (g-378-17621)",
                 tags=["g-378-17621", "pr-1116", "turn-started"], reply_to=turn_id, minutes_ago=minutes_ago)


def _says_open_or_lapsed(out):
    return [l for l in out if "TURN OPEN" in l or "TURN LAPSED" in l]


def test_a_turn_started_by_a_reply_without_the_target_tag_surfaces_nothing(run):
    calls = []
    rc, out, err = run([_open_turn(), _started()], calls=calls)
    assert rc == 0 and out[-1] == "HELD g-378-17621"
    assert not _says_open_or_lapsed(out), out
    assert len(calls) == 2, "the tagged read found the TURN; the untagged read found its start"
    assert "--tag" in calls[0] and "--tag" not in calls[1]


def test_a_started_turn_past_its_start_by_is_not_called_lapsed(run):
    rc, out, err = run([_lapsed_turn(), _started()])
    assert rc == 0 and out[-1] == "HELD g-378-17621"
    assert not _says_open_or_lapsed(out), out
    rc, out, err = run([_lapsed_turn()])    # control: the same TURN with no start is lapsed
    assert [l for l in out if "TURN LAPSED for g-378-17621" in l], out


def _result(tags, turn_id="msg-20261208-105858-alpha-1155"):
    """A TURN RESULT reply (the turn ran and is done), carrying the tags it is given."""
    return _post("msg-20261208-111000-alpha-1170", "TURN RESULT: Vinheim-Web-App PR 1116 merged",
                 tags=tags, reply_to=turn_id, minutes_ago=1)


def test_a_turn_result_reply_counts_as_started_whatever_its_tags(run):
    """A TURN RESULT is posted after the turn ran, so it is a start too (). Its tags vary, and
    only reply_to ties it to its TURN (2026-12-13, first 13.5 hours: 27 TURN STARTED / TURN RESULT
    replies, 11 with target:<goal> and the goal id, 2 with target: only, 9 with the goal id only, 5 with
    neither, among them no tags and one slash-joined tag). A read keyed on the goal id misses the last
    shape; the second read is untagged, so it finds all of them."""
    for tags in (["g-378-17621", "pr-1116", "turn-result"],
                 ["dev-plane-order", "turn-result", "vinheim-web-app", "pr-1116"],
                 ["dev-plane-order/pr-1116/g-378-17621"],
                 []):
        rc, out, err = run([_lapsed_turn(), _result(tags)])
        assert rc == 0 and out[-1] == "HELD g-378-17621"
        assert not _says_open_or_lapsed(out), (tags, out)
    # control: a result that replies to ANOTHER turn starts nothing here
    rc, out, err = run([_lapsed_turn(), _result(["g-378-17621", "pr-1116"], turn_id="msg-20261208-090000-alpha-1000")])
    assert [l for l in out if "TURN LAPSED for g-378-17621" in l], out


def test_the_start_of_another_turn_does_not_start_this_one(run):
    rc, out, err = run([_open_turn(), _started(turn_id="msg-20261208-090000-alpha-1000")])
    assert [l for l in out if "TURN OPEN for g-378-17621" in l], out


def test_the_second_read_starts_at_the_turn_and_is_skipped_when_the_first_shows_the_start(run):
    turn = _open_turn()
    calls = []
    run([turn], calls=calls)
    assert len(calls) == 2
    assert calls[1][calls[1].index("--since") + 1] == turn["timestamp"][:19], "from the TURN, not 26 hours back"
    tagged_start = {**_started(), "tags": ["target:g-378-17621"]}
    calls = []
    run([turn, tagged_start], calls=calls)
    assert len(calls) == 1, "a start the first read shows costs no second read"


def test_a_failed_second_read_keeps_the_line(run):
    rc, out, err = run([_open_turn(), _started()], untagged_rc=1)
    assert rc == 0 and out[-1] == "HELD g-378-17621"
    assert [l for l in out if "TURN OPEN for g-378-17621" in l], out


def test_a_failed_second_read_never_calls_a_turn_lapsed(run):
    """With the replies unread, a started and merged TURN cannot be told from an unstarted one, so the
    LAPSED line (re-post READY) is dropped: a false LAPSED costs a re-post-READY for a merged PR, a
    missed hint costs one cycle (g-391-168). The OPEN line stays (test above): its start-by is ahead."""
    rc, out, err = run([_lapsed_turn()], untagged_rc=1)
    assert rc == 0 and out[-1] == "HELD g-378-17621"
    assert not _says_open_or_lapsed(out), out
    rc, out, err = run([_lapsed_turn()])    # control: the same TURN with the second read answering is lapsed
    assert [l for l in out if "TURN LAPSED for g-378-17621" in l], out


def test_a_goal_with_no_turn_pays_one_read(run):
    calls = []
    rc, out, err = run([], calls=calls)
    assert rc == 0 and len(calls) == 1 and not _says_open_or_lapsed(out), out


# ---- : the CLAIMED path ----------------------------------------------------------

def _claim_row(recurring=False):
    return [{"goal_id": "g-378-17621", "source": "world", "verdict": "undetermined",
             "recurring": recurring, "title": "claim test", "role": "worker"}]


@pytest.fixture
def claim(tmp_path, monkeypatch, capsys):
    """Run claim-top over a stand-in walk whose one kept row is claimed anew."""
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": "g-378-17621"}), encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)

    def go(posts, rc=0, recurring=False, record=None, untagged_rc=None):
        text = record if record is not None else json.dumps({"id": "g-378-17621", "status": "in-progress"})
        monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(_claim_row(recurring)), ""))
        monkeypatch.setattr(we, "_claim_once", lambda goal_id, agent, source, deviation: (0, text, ""))
        calls = []
        _fake_board(monkeypatch, posts, rc, calls, untagged_rc)
        out_rc = we._main(["claim-top"])
        return out_rc, capsys.readouterr().out.strip().splitlines(), calls

    return go


def test_a_goal_claimed_anew_gets_the_open_turn_line_before_its_claimed_line(claim):
    rc, out, calls = claim([_open_turn()])
    assert rc == 0
    assert out[-1] == "CLAIMED g-378-17621"
    turn = [i for i, l in enumerate(out) if "TURN OPEN for g-378-17621" in l]
    assert len(turn) == 1, out
    plan = [i for i, l in enumerate(out) if l.startswith("PLAN: ")]
    assert plan and turn[0] < plan[0] < len(out) - 1, "the TURN line comes before the PLAN and CLAIMED lines"
    line = out[turn[0]]
    assert "msg-20261208-105858-alpha-1155" in line and "TURN STARTED" in line
    left = re.search(r"\((\d+) min left", line)
    assert left and 18 <= int(left.group(1)) <= 20, line   # the open TURN's start-by is 20 minutes away
    assert "FIRST" in line, "the reply goes before any read"


def test_a_goal_claimed_anew_with_a_lapsed_turn_gets_the_lapsed_line(claim):
    rc, out, calls = claim([_lapsed_turn()])
    assert rc == 0 and out[-1] == "CLAIMED g-378-17621"
    lapsed = [l for l in out if "TURN LAPSED for g-378-17621" in l]
    assert len(lapsed) == 1 and "READY" in lapsed[0], out


def test_a_goal_claimed_anew_gets_no_line_for_a_started_turn_or_no_turn(claim):
    for posts in ([_open_turn(), _started()], [_lapsed_turn(), _started()], []):
        rc, out, calls = claim(posts)
        assert rc == 0 and out[-1] == "CLAIMED g-378-17621"
        assert not _says_open_or_lapsed(out), out


def test_a_board_read_failure_never_breaks_a_claim(claim):
    rc, out, calls = claim([], rc=1)
    assert rc == 0 and out[-1] == "CLAIMED g-378-17621"
    assert calls, "control: the board was asked"


def test_a_recurring_goal_claimed_anew_pays_no_board_read(claim):
    rc, out, calls = claim([_open_turn()], recurring=True)
    assert rc == 0 and out[-1] == "CLAIMED g-378-17621"
    assert not calls and not [l for l in out if "TURN OPEN" in l], out
    rc, out, calls = claim([_open_turn()], recurring=False)   # control: a one-off goal reads the board
    assert calls and [l for l in out if "TURN OPEN" in l], out


def test_the_turn_line_comes_off_the_records_room_so_the_claimed_line_is_never_cut(claim):
    """The claim's lines share ENTRY_BRIEF_TARGET. A record that fits only because the TURN line was
    left out of the sum is printed whole and pushes the CLAIMED line past the harness cut."""
    plan_line = we.NEW_UNIT_PLAN_LINE.format(gid="g-378-17621")
    room_without_turn = we.ENTRY_BRIEF_TARGET - (len(plan_line) + 1)
    shell = {"id": "g-378-17621", "status": "in-progress", "progress_note": ""}
    record = json.dumps({**shell, "progress_note": "n" * (room_without_turn - 10 - len(json.dumps(shell)))})
    assert len(record) == room_without_turn - 10, "setup: it fits when the TURN line is not counted"
    rc, out, calls = claim([], record=record)   # control: no TURN line, so the record prints whole
    assert out[-1] == "CLAIMED g-378-17621" and record in out
    rc, out, calls = claim([_open_turn()], record=record)
    assert out[-1] == "CLAIMED g-378-17621"
    assert [l for l in out if "TURN OPEN" in l], out
    assert record not in out, "the record gave up room to the TURN line and came as its entry brief"
