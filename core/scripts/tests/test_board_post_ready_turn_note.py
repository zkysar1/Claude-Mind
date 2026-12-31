"""board-post.sh tells a holder how it will hear of its TURN ().

A READY starts a wait that ends at a TURN, and the sequencer's wake leaves a CLAIMED goal alone:
a holder that kept its claim watched for the merge, its TURN passed unstarted, and nothing had told
it to watch for the TURN. The note is printed at the post that starts the wait. Run against the real
board-post.sh with the stand-ins of test_board_post_fast_paths.py (the curl stand-in is the daemon);
MIND_WORLD points at an empty directory, so no world script is read.
"""
from __future__ import annotations

import json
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


def test_a_ready_tells_a_holder_that_hands_its_turn_on_to_keep_the_watch(tmp_path, monkeypatch):
    # : the named session may be busy or cut off, and nothing else watched.
    err = _run(tmp_path, monkeypatch, READY, "--channel", "coordination", "--type", "ready")
    assert NOTE + b" --takeover 5" in err


def test_a_ready_names_its_pr_in_the_watch(tmp_path, monkeypatch):
    # : a goal carries many PRs; a watch on the goal alone ends on another PR's TURN.
    err = _run(tmp_path, monkeypatch, READY, "--channel", "coordination", "--type", "ready")
    assert NOTE + b" --pr service#7" in err
    assert NOTE + b" --takeover 5 --pr service#7" in err
    assert b"one merged in a set gets no TURN" in err  # : the watch ends on its merge record too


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


# -- : the pre-send sequencer check, with a stand-in for the world's order script --------------------------

# Writes each call's argv beside itself, then answers as dev-sequencer-order.py ready-check does: rc 3 for a post read as
# nothing, rc 4 for a READY that keeps a place but is not read in full, rc 0 otherwise.
STUB = '''import json, sys
with open(sys.argv[0] + ".calls", "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + chr(10))
text = open(sys.argv[sys.argv.index("--draft-text") + 1], encoding="utf-8").read()
if "STUB-UNREAD" in text:
    print("the sequencer reads nothing from this post")
    sys.exit(3)
if "STUB-NO-DEV" in text:
    print("this READY states no dev tip the sequencer reads")
    sys.exit(4)
'''


def _checked(tmp_path, monkeypatch, body, *args):
    """(stderr, the argv of each call of the stand-in) for a post of `body` with board-post.sh flags `args`."""
    scripts = tmp_path / "world" / "scripts"
    scripts.mkdir(parents=True)
    stub = scripts / "dev-sequencer-order.py"
    stub.write_text(STUB, encoding="utf-8", newline="\n")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path / "world"))
    r, _ = _post(tmp_path, body.encode("utf-8"), _reply(PLAIN_ID), extra_args=args)
    assert r.returncode == 0, r.stderr[-600:]
    assert r.stdout.strip() == PLAIN_ID.encode()
    calls = scripts / "dev-sequencer-order.py.calls"
    return r.stderr, [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()] if calls.exists() else []


COORD = ("--channel", "coordination")


@pytest.mark.parametrize("body", [
    "READY: service PR 7 -> dev, reads dev abc123def456.",
    "TURN STARTED: service PR 7 -> dev.",
    "  TURN RESULT: service PR 7 -> dev: merged.",
    "@peer, from another seat. READY: service PR 7 -> dev, please order it.",
    "The stop of the turn follows. TURN RESULT: service PR 7 -> dev: not merged.",
], ids=["ready-first", "turn-started-first", "turn-result-first", "ready-label-mid-text", "result-label-mid-text"])
def test_a_step_post_is_checked_before_it_goes(tmp_path, monkeypatch, body):
    _, calls = _checked(tmp_path, monkeypatch, body, *COORD, "--type", "status", "--reply-to", "msg-20260101-000000-peer-1")
    assert len(calls) == 1
    argv = calls[0]
    assert argv[0] == "ready-check"
    assert argv[argv.index("--post-type") + 1] == "status"
    assert argv[argv.index("--reply-to") + 1] == "msg-20260101-000000-peer-1"


@pytest.mark.parametrize("body,args", [
    ("status: g-100-2 is being built", COORD),
    ("PASSED OVER: service PR 7 (g-100-2): no turn for its READY peer-4: a reason.", COORD),
    ("The turn result is in, and nothing is ready yet.", COORD),
    ("TURN RESULT: service PR 7 -> dev: merged.", ("--channel", "general")),
], ids=["plain-status", "a-sequencer-notice", "lower-case-words", "not-on-coordination"])
def test_other_posts_are_not_checked(tmp_path, monkeypatch, body, args):
    _, calls = _checked(tmp_path, monkeypatch, body, *args)
    assert calls == []


@pytest.mark.parametrize("body,warn", [
    ("READY: service PR 7 STUB-UNREAD", b"WARN (READY not placeable): the sequencer reads nothing"),
    ("TURN RESULT: STUB-UNREAD", b"WARN (not read as a step): the sequencer reads nothing"),
    ("READY: service PR 7 -> dev STUB-NO-DEV", b"WARN (READY not read in full): this READY states no dev tip the sequencer reads"),
], ids=["unplaced-ready", "unread-result", "no-dev-tip"])
def test_the_check_answer_is_printed_as_a_warning(tmp_path, monkeypatch, body, warn):
    err, _ = _checked(tmp_path, monkeypatch, body, *COORD)
    assert warn in err, err


def test_the_check_is_given_the_post_tags(tmp_path, monkeypatch):
    # A target:g- tag gives a READY its goal, so the check must see the tags the post goes out with.
    _, calls = _checked(tmp_path, monkeypatch, "READY: service PR 7 -> dev.", *COORD, "--tags", "ready,target:g-100-2")
    assert calls[0][calls[0].index("--tags") + 1] == "ready,target:g-100-2"


def test_a_post_with_no_tags_passes_none(tmp_path, monkeypatch):
    _, calls = _checked(tmp_path, monkeypatch, "READY: service PR 7 -> dev.", *COORD)
    assert calls and "--tags" not in calls[0]


def test_a_turn_result_gets_no_wait_note(tmp_path, monkeypatch):
    # The note is for a holder that starts a wait; a result ends one.
    err, _ = _checked(tmp_path, monkeypatch, "TURN RESULT: service PR 7 -> dev (g-100-2): merged.", *COORD)
    assert b"turn-wait" not in err


def test_a_ready_with_no_dev_tip_still_names_its_watch(tmp_path, monkeypatch):
    err, _ = _checked(tmp_path, monkeypatch, "READY: service PR 7 -> dev (g-100-2) STUB-NO-DEV", *COORD)
    assert NOTE in err
