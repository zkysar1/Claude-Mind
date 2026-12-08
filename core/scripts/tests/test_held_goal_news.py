"""held_goal_news.py and its place in retrieval-pulse-hook.sh: a session hears about a post on the goal it holds."""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))

import held_goal_news as hgn  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

NOW = datetime(2026, 12, 8, 6, 0, 0)
SID = "0f0f0f0f-1111-2222-3333-444444444444"
GOAL = "g-900-01"


def at(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def post(n, minutes_ago, tags=(GOAL,), author="bravo", type_="status", text="the ruling", sid="another-session"):
    return {"id": f"msg-{n}", "timestamp": at(minutes_ago), "author": author, "type": type_, "tags": list(tags), "text": text,
            "session_id": sid}


class Board:
    """The board and the goal store, with the reads counted."""

    def __init__(self, *posts, sid=SID, claimed=180):
        self.posts, self.sid, self.claimed, self.asked, self.goals = list(posts), sid, claimed, [], []

    def read(self, agent, since):
        self.asked.append(since)
        return [p for p in self.posts if p["timestamp"] >= since.strftime("%Y-%m-%dT%H:%M:%S")]

    def goal(self, agent, goal_id):
        self.goals.append(goal_id)
        return {"id": goal_id, "claimed_by_sid": self.sid, "claimed_at": at(self.claimed)}

    def news(self, session, now=NOW, sid=SID):
        return hgn.news(session, sid, "alpha", now, self.read, self.goal)


@pytest.fixture
def session(tmp_path):
    (tmp_path / "body-claims").write_text(f"g-800-01\n{GOAL}\n")
    return tmp_path


def test_a_post_on_the_held_goal_is_shown_once(session):
    b = Board(post(1, 3, text="run it again\nwith 2500 cents"))   # inside the next look's overlap
    lines = b.news(session)
    assert len(lines) == 1
    assert GOAL in lines[0] and "msg-1" in lines[0] and "run it again with 2500 cents" in lines[0]
    assert b.news(session, NOW + timedelta(minutes=2)) == []


@pytest.mark.parametrize("p", [
    post(1, 11, author="alpha", sid=SID),              # this session's own
    post(1, 11, author="alpha", sid=SID.replace("-", "")),
    post(1, 11, type_="claim"),
    post(1, 11, type_="complete"),
    post(1, 11, tags=(GOAL, "acknowledged")),
    post(1, 11, tags=("g-900-010",)),                  # another goal whose id starts the same way
    post(1, 11, tags=("g-999-01",)),
    post(1, 11, tags=()),
])
def test_what_is_not_news(session, p):
    b = Board(p)
    assert b.news(session) == []
    assert b.goals == []


@pytest.mark.parametrize("sid", ["another-session", None, ""])
def test_another_session_of_the_same_agent_is_news(session, sid):
    """The merge job posts its TURNs in alpha's name and with no session id."""
    lines = Board(post(1, 11, author="alpha", type_="directive", sid=sid, text="TURN: PR 1260")).news(session)
    assert len(lines) == 1 and "TURN: PR 1260" in lines[0]


def test_the_target_tag_counts(session):
    assert len(Board(post(1, 11, tags=("priority_shift", f"target:{GOAL}"))).news(session)) == 1


@pytest.mark.parametrize("sid", [None, "", "99999999-1111-2222-3333-444444444444"])
def test_a_goal_this_session_no_longer_holds(session, sid):
    assert Board(post(1, 11), sid=sid).news(session) == []


def test_the_vessels_id_has_no_dashes(session):
    assert len(Board(post(1, 11), sid=SID.replace("-", "")).news(session)) == 1


def test_a_post_from_before_the_claim_is_not_news(session):
    assert Board(post(1, 11), claimed=10).news(session) == []


def test_a_session_that_claimed_nothing_reads_nothing(tmp_path):
    b = Board(post(1, 11))
    assert b.news(tmp_path) == [] and b.asked == []


def test_a_post_that_reached_this_box_late_is_still_shown(session):
    b = Board()
    assert b.news(session) == []
    b.posts.append(post(1, 4))                         # written before that look, seen only now
    assert len(b.news(session, NOW + timedelta(minutes=2))) == 1


def test_a_failed_read_moves_nothing(session):
    b = Board()

    def broken(agent, since):
        raise RuntimeError("the daemon is down")

    b.news(session, NOW - timedelta(minutes=100))      # a first look, before the post
    b.posts.append(post(1, 90))
    before = (session / hgn.STATE_NAME).read_text()
    for read, goal in ((broken, b.goal), (b.read, broken)):
        with pytest.raises(RuntimeError):
            hgn.news(session, SID, "alpha", NOW, read, goal)
        assert (session / hgn.STATE_NAME).read_text() == before
    assert len(b.news(session)) == 1


def test_a_torn_state_file_is_a_first_look(session):
    (session / hgn.STATE_NAME).write_text('{"since": "2026-')
    b = Board(post(1, 11))
    assert len(b.news(session)) == 1
    assert b.asked == [NOW - hgn.FIRST_LOOK]


def test_many_posts_show_the_newest(session):
    lines = Board(*[post(n, 60 - n) for n in range(1, 6)]).news(session)
    assert lines[0].startswith("[held-goal-news] 5 new posts")
    assert [f"msg-{n})" in ln for n, ln in zip((3, 4, 5), lines[1:])] == [True] * 3 and len(lines) == 4


def test_main_prints_nothing_and_exits_0_on_any_error(session, capsys, monkeypatch):
    monkeypatch.setenv(hgn.BOARD_ENV, "exit 1")
    assert hgn.main(["--agent", "alpha", "--sid", SID, "--session-dir", str(session)]) == 0
    assert capsys.readouterr().out == ""


def test_a_post_holding_a_line_separator_is_one_post(session, monkeypatch, tmp_path):
    f = tmp_path / "posts"
    f.write_text(json.dumps(post(1, 11, text="one two"), ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setenv(hgn.BOARD_ENV, f"cat '{f}'")
    assert [p["id"] for p in hgn.read_posts("alpha", NOW)] == ["msg-1"]


# -- the hook -------------------------------------------------------------------------------------------------------

AGENT = "held-goal-news-throwaway"


@pytest.fixture
def hook(tmp_path):
    """Run retrieval-pulse-hook.sh as a throwaway agent whose session holds GOAL; the board and the store are files."""
    root = REPO / "agents" / AGENT
    sess = root / "sessions" / SID
    sess.mkdir(parents=True)
    (root / "session").mkdir()
    (sess / "body-claims").write_text(GOAL + "\n")
    recent = datetime.now(timezone.utc) - timedelta(minutes=5)
    (tmp_path / "posts").write_text(json.dumps(dict(post(1, 0), timestamp=recent.strftime("%Y-%m-%dT%H:%M:%S"))) + "\n")
    (tmp_path / "goal").write_text(json.dumps([{"id": GOAL, "claimed_by_sid": SID, "claimed_at": "2026-01-01T00:00:00"}]))
    env = dict(os.environ, MIND_AGENT=AGENT, STORAGE_BACKEND="local", RETRIEVAL_PULSE_THRESHOLD="0")
    env[hgn.BOARD_ENV] = f"cat '{tmp_path / 'posts'}'"
    env[hgn.GOAL_ENV] = f"cat '{tmp_path / 'goal'}'"

    def run(mode="autonomous", **more):
        (root / "session" / "agent-mode").write_text(mode + "\n")
        r = subprocess.run([BASH, (SCRIPTS / "retrieval-pulse-hook.sh").as_posix()], cwd=REPO, capture_output=True, text=True,
                           input=json.dumps({"session_id": SID, "tool_name": "Bash"}), env=dict(env, **more), timeout=60)
        assert r.returncode == 0
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    run.session = sess
    yield run
    shutil.rmtree(root)


def test_the_hook_tells_a_loop_session(hook):
    out = hook()
    assert out["hookEventName"] == "PostToolUse" and "msg-1" in out["additionalContext"]


def test_the_hook_looks_at_most_once_in_two_minutes(hook):
    hook()
    (hook.session / hgn.STATE_NAME).unlink()           # with this gone a second look would show the post again
    assert hook() is None
    (hook.session / "held-goal-news.stamp").write_text("0\n")
    assert "msg-1" in hook()["additionalContext"]


def test_the_hook_tells_an_assistant_session_too(hook):
    assert "msg-1" in hook("assistant")["additionalContext"]


def test_the_news_and_the_pulse_share_one_answer(hook):
    text = hook("assistant", RETRIEVAL_PULSE_THRESHOLD="1")["additionalContext"]
    assert "msg-1" in text and "retrieval-pulse" in text


def test_the_hook_says_nothing_to_a_session_that_claimed_nothing(hook):
    (hook.session / "body-claims").unlink()
    assert hook() is None
    assert not (hook.session / "held-goal-news.stamp").exists()


@pytest.mark.parametrize("stamp", ["", "soon", "-5"])
def test_a_bad_stamp_is_no_stamp(hook, stamp):
    (hook.session / "held-goal-news.stamp").write_text(stamp + "\n")
    assert "msg-1" in hook()["additionalContext"]
