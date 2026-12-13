"""test_worker_turn_open_hint.py -- claim-top surfaces an open merge TURN for a held goal ().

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
"""

from __future__ import annotations

import json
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


def _fake_board(monkeypatch, posts, rc=0):
    """Point _turn_open_hint's board-read at a canned post list."""
    class _P:
        returncode = rc
        stdout = "\n".join(json.dumps(p) for p in posts)
        stderr = ""
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: _P())


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run claim-top over a stand-in walk whose one kept row is a held goal."""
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

    def go(posts, rc=0):
        _fake_board(monkeypatch, posts, rc)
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