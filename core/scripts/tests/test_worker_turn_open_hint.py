"""test_worker_turn_open_hint.py -- claim-top surfaces an open merge TURN for a held goal ()
and for a goal it claims anew (g-370-12244).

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
and posted TURN STARTED 8 minutes late. Pinned on that path: the open line names the post, the
start-by and the minutes left, and says the reply goes first; a lapsed TURN prints the lapsed line; a
started TURN, no TURN and a failed board read print nothing and the claim still ends on CLAIMED; a
recurring goal pays no board read; and the line is counted in the room the record is given, so the
CLAIMED line is never pushed past the harness cut.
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
from _frontier_world import requires_frontier_world  # noqa: E402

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


def _fake_board(monkeypatch, posts, rc=0, calls=None):
    """Point _turn_open_hint's board-read at a canned post list; each read is appended to `calls`."""
    class _P:
        returncode = rc
        stdout = "\n".join(json.dumps(p) for p in posts)
        stderr = ""
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: (calls.append(a), _P())[1]
                        if calls is not None else _P())


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run claim-top over a stand-in walk whose one kept row is a held goal.

    `go` takes board replies as one list served to every read; pass `board2` for the
    bare goal-id read separately (g-391-168: the target:-filtered read and the bare
    goal-id read return different post lists)."""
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

    def go(posts, rc=0, board2=None, rc2=0):
        if board2 is None:
            _fake_board(monkeypatch, posts, rc)
        else:
            class _P:
                def __init__(self, r, ps):
                    self.returncode = r
                    self.stdout = "\n".join(json.dumps(p) for p in ps)
                    self.stderr = ""

            def fake_run(*a, **k):
                argv = list(a[0])
                tag = None
                for i, arg in enumerate(argv):
                    if arg == "--tag" and i + 1 < len(argv):
                        tag = argv[i + 1]
                if tag == "g-378-17621":
                    return _P(rc2, board2)
                return _P(rc, posts)

            monkeypatch.setattr(we.subprocess, "run", fake_run)
        out_rc = we._main(["claim-top"])
        cap = capsys.readouterr()
        return out_rc, cap.out.strip().splitlines(), cap.err

    return go


@requires_frontier_world(
    "red in a deployment-shaped run at f6dab96c1b (no TURN OPEN line printed), green in the frontier checkout; cause not read, owner goal needed (g-378-17910)")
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

# --- : the target:-tag filter drops the holder's replies -----------------

def test_a_started_reply_without_the_target_tag_is_found_in_the_second_read(run):
    """The holder's TURN STARTED carries the goal id and pr-N tags but NOT target:<goal>,
    so the target:-filtered read drops it; the bare goal-id read finds it (g-391-168)."""
    started = _post("msg-20261208-110500-alpha-1160", "TURN STARTED: Vinheim-Web-App PR 1116",
                    tags=["g-378-17621", "pr-1116"],
                    reply_to="msg-20261208-105858-alpha-1155", minutes_ago=2)
    rc, out, err = run([_lapsed_turn()], board2=[started])
    assert rc == 0
    assert out[-1] == "HELD g-378-17621"
    assert not [l for l in out if "TURN OPEN" in l or "TURN LAPSED" in l], out


def test_a_result_reply_without_the_target_tag_is_found_in_the_second_read(run):
    """A TURN RESULT reply (the turn is done) also counts as started ()."""
    result = _post("msg-20261208-111000-alpha-1170", "TURN RESULT: Vinheim-Web-App PR 1116 merged",
                   tags=["g-378-17621", "pr-1116"],
                   reply_to="msg-20261208-105858-alpha-1155", minutes_ago=1)
    rc, out, err = run([_lapsed_turn()], board2=[result])
    assert rc == 0
    assert out[-1] == "HELD g-378-17621"
    assert not [l for l in out if "TURN OPEN" in l or "TURN LAPSED" in l], out


def test_a_second_read_failure_surfaces_nothing(run):
    """If the bare goal-id read fails, surface nothing: a false LAPSED costs a re-post-READY
    for a merged PR; a missed hint costs one cycle (g-391-168)."""
    rc, out, err = run([_lapsed_turn()], board2=[], rc2=1)
    assert rc == 0
    assert out[-1] == "HELD g-378-17621"
    assert not [l for l in out if "TURN OPEN" in l or "TURN LAPSED" in l], out


# ---- : the CLAIMED path --------------------------------------------------------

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

    def go(posts, rc=0, recurring=False, record=None):
        text = record if record is not None else json.dumps({"id": "g-378-17621", "status": "in-progress"})
        monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(_claim_row(recurring)), ""))
        monkeypatch.setattr(we, "_claim_once", lambda goal_id, agent, source, deviation: (0, text, ""))
        calls = []
        _fake_board(monkeypatch, posts, rc, calls)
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
    assert left and 18 <= int(left.group(1)) <= 20, line   # _open_turn()'s start-by is 20 minutes away
    assert "FIRST" in line, "the reply goes before any read"


def test_a_goal_claimed_anew_with_a_lapsed_turn_gets_the_lapsed_line(claim):
    rc, out, calls = claim([_lapsed_turn()])
    assert rc == 0 and out[-1] == "CLAIMED g-378-17621"
    lapsed = [l for l in out if "TURN LAPSED for g-378-17621" in l]
    assert len(lapsed) == 1 and "READY" in lapsed[0], out


def test_a_goal_claimed_anew_gets_no_line_for_a_started_turn_or_no_turn(claim):
    started = _post("msg-20261208-110500-alpha-1160", "TURN STARTED: Vinheim-Web-App PR 1116",
                    reply_to="msg-20261208-105858-alpha-1155", minutes_ago=2)
    for posts in ([_open_turn(), started], []):
        rc, out, calls = claim(posts)
        assert rc == 0 and out[-1] == "CLAIMED g-378-17621"
        assert not [l for l in out if "TURN OPEN" in l or "TURN LAPSED" in l], out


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
