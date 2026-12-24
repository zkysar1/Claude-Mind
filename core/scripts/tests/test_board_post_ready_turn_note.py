"""board-post.sh tells a holder how it will hear of its TURN ().

A READY starts a wait that ends at a TURN, and the sequencer's wake leaves a CLAIMED goal alone:
a holder that kept its claim watched for the merge, its TURN passed unstarted, and nothing had told
it to watch for the TURN. The note is printed at the post that starts the wait. Run against the real
board-post.sh with the stand-ins of test_board_post_fast_paths.py (the curl stand-in is the daemon);
MIND_WORLD points at an empty directory, so no world script is read.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_board_post_fast_paths import PLAIN_ID, _post, _reply  # noqa: E402  (shared harness)

READY = "READY: service PR 7 -> dev (g-100-2: a change), head abc123, open, not a draft."
NOTE = b"bash core/scripts/turn-wait.sh g-100-2"


def _run(tmp_path, monkeypatch, body, *args):
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setenv("MIND_WORLD", str(world))
    r, _ = _post(tmp_path, body.encode("utf-8"), _reply(PLAIN_ID), extra_args=args)
    assert r.returncode == 0, r.stderr[-600:]
    assert r.stdout.strip() == PLAIN_ID.encode()
    return r.stderr


@pytest.mark.parametrize("args", [("--channel", "coordination", "--type", "ready"),
                                  ("--channel", "coordination")], ids=["typed", "by-its-first-word"])
def test_a_ready_names_the_watch_for_its_goal(tmp_path, monkeypatch, args):
    assert NOTE in _run(tmp_path, monkeypatch, READY, *args)


@pytest.mark.parametrize("body,args", [
    ("status: g-100-2 is being built", ("--channel", "coordination", "--type", "status")),
    (READY, ("--channel", "general")),
], ids=["not-a-ready", "not-on-coordination"])
def test_other_posts_get_no_note(tmp_path, monkeypatch, body, args):
    assert b"turn-wait" not in _run(tmp_path, monkeypatch, body, *args)


@pytest.mark.parametrize("body,expect_note", [
    #  F2: a message-id fragment is not a goal id; the old unbounded
    # regex matched it and printed `turn-wait.sh g-20261212-185050`.
    ("READY: service PR 7 -> dev. See msg-20261212-185050-alpha-1234 for the turn.", False),
    # A lettered goal id is a REAL goal (turn_open._GID_RE admits a single letter);
    # the old regex cut it to its base .
    ("READY: service PR 7 -> dev (g-100-2-a: a change), head abc123, open, not a draft.", True),
], ids=["message-id-fragment", "lettered-goal-id"])
def test_the_note_names_only_a_whole_goal_id(tmp_path, monkeypatch, body, expect_note):
    err = _run(tmp_path, monkeypatch, body, "--channel", "coordination", "--type", "ready")
    if expect_note:
        assert b"turn-wait.sh g-100-2-a" in err
        assert b"turn-wait.sh g-100-2 " not in err
    else:
        assert b"turn-wait" not in err
