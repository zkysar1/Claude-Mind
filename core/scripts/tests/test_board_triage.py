"""Fixture tests for board_triage.py over a PLANTED board in a tmp world.

Never touches the live board or the live world.  STORAGE_BACKEND=local
is pinned for every test run (see autouse fixture).

Verification outcomes covered:
  1. FYI post is marked HANDLED with no reply.
  2. DO NOW answer is posted with --reply-to and counts toward the budget,
     and a fourth DO NOW-eligible ask in one iteration stays unhandled and
     is handled the next iteration.
  3. A work ask from another deployment becomes a goal carrying the peer's
     deadline as resolves_by, and an ask that touches code, money,
     production or owner approval is refused as DO NOW.

Test scenarios (a)-(g):
  (a) is_peer_author: @env comparison with ENVIRONMENT_ID, unknown bare -> PEER
  (b) extract_deadline: expires:<ISO> tag parsing, missing -> None
  (c) dispose DO_NOW: io["post_reply"] called with reply_to=msg_id
  (d) dispose GOAL: io["file_goal"] called, body has origin_signal + resolves_by
  (e) budget persistence: write/read/reset with tmp_path, staleness reset
  (f) classify_disposition: deadline appears in result when tag present
  (g) scan --since, DEFAULT_ACTIONABLE_TYPES includes blocker

g-115-12248-b.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

# ---------------------------------------------------------------------------
# Path setup -- import board_triage from core/scripts/
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import board_triage  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def pin_storage_backend(monkeypatch):
    """Pin STORAGE_BACKEND=local for every test."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")


@pytest.fixture(autouse=True)
def no_live_takeover_leases(monkeypatch):
    """These tests plant their own board. An aged planted post would make scan
    and dispose read the real takeover leases (g-115-12248-d), so the read is
    stubbed to "no lease anywhere"; the takeover tests in
    test_board_ask_aging.py plant their own."""
    monkeypatch.setattr(board_triage, "_takeover_records",
                        lambda: ([], 4.0))


@pytest.fixture(autouse=True)
def no_live_agent_state(tmp_path, monkeypatch):
    """No test here writes a real agent's session dir (). _spool_path and
    _budget_path resolve under agent_state_dir(agent), the checkout's own
    agents/<agent>/session/, and every write there books a row in that agent's
    tracked changelog. MIND_AGENT_DIR would not help: agent_state_dir(name) never
    reads it (guard-2985). The spool and budget_dir
    fixtures below still override both."""
    def under_tmp(name):
        def path(agent):
            d = tmp_path / "agent-state" / agent
            d.mkdir(parents=True, exist_ok=True)
            return d / name
        return path
    monkeypatch.setattr(board_triage, "_spool_path",
                        under_tmp("board-triage-handled-spool.jsonl"))
    monkeypatch.setattr(board_triage, "_budget_path",
                        under_tmp("board-triage-budget.json"))


@pytest.fixture()
def local_roster():
    """A small local roster for testing."""
    return {"alpha", "bravo", "zeta"}


@pytest.fixture()
def budget_dir(tmp_path, monkeypatch):
    """Monkeypatch _budget_path to use a tmp directory."""
    budget_file = tmp_path / "board-triage-budget.json"

    def _patched_budget_path(agent):
        return budget_file

    monkeypatch.setattr(board_triage, "_budget_path", _patched_budget_path)
    return budget_file


def _make_post(msg_id, author, ptype="status", text="", tags=None,
               reply_to=None):
    """Build a minimal board post dict."""
    p = {
        "id": msg_id,
        "author": author,
        "type": ptype,
        "text": text,
    }
    if tags:
        p["tags"] = tags
    if reply_to:
        p["reply_to"] = reply_to
    return p


# ---------------------------------------------------------------------------
# IO stub that records side effects
# ---------------------------------------------------------------------------

class IORecorder:
    """Replaces the real IO dict for testing."""

    def __init__(self, existing_goals=None, file_goal_result="auto", goal_status="pending"):
        self.status = goal_status  # of every goal a reply names
        self.handled = []      # (channel, msg_id)
        self.replies = []      # (channel, reply_to, text)
        self.goals_filed = []  # goal_body dicts
        self.notes = []        # (goal_id, msg_id, text)
        self.events = []       # ordered log of every side effect
        self.existing = dict(existing_goals or {})  # origin_signal -> goal id
        self.file_goal_result = file_goal_result    # "auto" or None (refused)

    def mark_handled(self, channel, msg_id):
        self.events.append("handled")
        self.handled.append((channel, msg_id))

    def post_reply(self, channel, reply_to, text):
        self.events.append("reply")
        self.replies.append((channel, reply_to, text))

    def file_goal(self, body):
        self.events.append("file_goal")
        self.goals_filed.append(body)
        if self.file_goal_result is None:
            return None
        return "g-test-{}".format(len(self.goals_filed))

    def find_goal(self, origin):
        self.events.append("find_goal")
        return self.existing.get(origin)

    def goal_status(self, goal_id):
        return self.status

    def note_goal(self, goal_id, msg_id, text):
        self.events.append("note")
        self.notes.append((goal_id, msg_id, text))

    def as_dict(self):
        return {
            "mark_handled": self.mark_handled,
            "post_reply": self.post_reply,
            "file_goal": self.file_goal,
            "find_goal": self.find_goal,
            "goal_status": self.goal_status,
            "note_goal": self.note_goal,
        }


# ---------------------------------------------------------------------------
# (a) is_peer_author: @env comparison with ENVIRONMENT_ID
# ---------------------------------------------------------------------------

class TestIsPeerAuthor:
    """is_peer_author compares @env with ENVIRONMENT_ID, unknown bare -> PEER."""

    def test_qualified_same_env_is_local(self, local_roster):
        """agent@local-env where env matches ENVIRONMENT_ID -> local."""
        assert not board_triage.is_peer_author(
            "alpha@my-env", local_roster, environment_id="my-env")

    def test_qualified_different_env_is_peer(self, local_roster):
        """agent@other-env where env differs -> peer."""
        assert board_triage.is_peer_author(
            "alpha@other-env", local_roster, environment_id="my-env")

    def test_qualified_no_local_env_is_peer(self, local_roster):
        """agent@env with no local ENVIRONMENT_ID -> peer (conservative)."""
        assert board_triage.is_peer_author(
            "agent-x@some-env", local_roster, environment_id=None)

    def test_bare_name_in_roster_is_local(self, local_roster):
        """A bare name present in the local roster -> local."""
        assert not board_triage.is_peer_author("alpha", local_roster)

    def test_bare_name_not_in_roster_is_peer(self, local_roster):
        """A bare name NOT in the roster -> PEER (conservative)."""
        assert board_triage.is_peer_author("unknown-agent", local_roster)

    def test_bare_name_case_insensitive(self, local_roster):
        """Roster comparison is case-insensitive."""
        assert not board_triage.is_peer_author("Alpha", local_roster)


# ---------------------------------------------------------------------------
# (b) extract_deadline: expires:<ISO> tag parsing
# ---------------------------------------------------------------------------

class TestExtractDeadline:
    """extract_deadline parses expires:<ISO> tags."""

    def test_extracts_iso_deadline(self):
        post = _make_post("msg-1", "a", tags=["expires:2026-12-31T23:59:59"])
        assert board_triage.extract_deadline(post) == "2026-12-31T23:59:59"

    def test_no_expires_tag_returns_none(self):
        post = _make_post("msg-2", "a", tags=["requires_action_by:zeta"])
        assert board_triage.extract_deadline(post) is None

    def test_no_tags_returns_none(self):
        post = _make_post("msg-3", "a")
        assert board_triage.extract_deadline(post) is None

    def test_empty_expires_value_returns_none(self):
        post = _make_post("msg-4", "a", tags=["expires:"])
        assert board_triage.extract_deadline(post) is None

    def test_case_insensitive_prefix(self):
        post = _make_post("msg-5", "a", tags=["Expires:2026-06-15"])
        assert board_triage.extract_deadline(post) == "2026-06-15"


# ---------------------------------------------------------------------------
# (c) dispose DO_NOW: post_reply called with reply_to=msg_id
# ---------------------------------------------------------------------------

class TestDisposeDONOW:
    """dispose() for DO_NOW calls mark_handled and post_reply."""

    def test_do_now_calls_post_reply_with_reply_to(self):
        """DO_NOW with reply_text calls post_reply(channel, msg_id, text)."""
        post = _make_post("msg-10", "bravo", ptype="request")
        disp = {"disposition": "DO_NOW"}
        io = IORecorder()
        result = board_triage.dispose(
            post, disp, io.as_dict(),
            reply_text="done, see attached",
        )
        assert ("coordination", "msg-10") in io.handled
        assert len(io.replies) == 1
        assert io.replies[0] == ("coordination", "msg-10", "done, see attached")
        assert result["disposition"] == "DO_NOW"
        assert "posted reply" in result["actions"]

    def test_do_now_with_neither_reply_nor_note_is_refused(self):
        """A DO NOW that does nothing is an FYI: refused, nothing marked."""
        post = _make_post("msg-11", "bravo", ptype="request")
        io = IORecorder()
        with pytest.raises(board_triage.DisposeError):
            board_triage.dispose(post, {"disposition": "DO_NOW"}, io.as_dict())
        assert io.events == []

    def test_do_now_goal_note_then_reply_then_receipt(self):
        """A DO NOW may note a goal and reply; the receipt comes LAST."""
        post = _make_post("msg-12", "bravo", ptype="request")
        io = IORecorder()
        board_triage.dispose(post, {"disposition": "DO_NOW"}, io.as_dict(),
                             reply_text="noted on g-1", note_goal="g-1",
                             note_text="bravo asked X")
        assert io.events == ["note", "reply", "handled"]
        assert io.notes == [("g-1", "msg-12", "bravo asked X")]

    def test_failed_reply_leaves_the_post_unhandled(self):
        """If the reply step raises, no receipt is written."""
        post = _make_post("msg-13", "bravo", ptype="request")
        io = IORecorder()

        def boom(channel, reply_to, text):
            raise OSError("board-post down")
        d = io.as_dict()
        d["post_reply"] = boom
        with pytest.raises(OSError):
            board_triage.dispose(post, {"disposition": "DO_NOW"}, d,
                                 reply_text="x")
        assert io.handled == []


# ---------------------------------------------------------------------------
# (d) dispose GOAL: file_goal called with origin_signal + resolves_by
# ---------------------------------------------------------------------------

class TestDisposeGOAL:
    """dispose() for GOAL calls file_goal with the right body."""

    def test_new_goal_is_filed_then_replied_naming_it_then_receipt(self):
        """A new goal: look up by origin, file, reply naming the id, receipt."""
        post = _make_post("msg-20", "agent-x@peer-env", ptype="directive",
                          text="Run the weekly report")
        body = {"title": "Weekly report", "origin_signal": "board_post:msg-20",
                "resolves_by": "2026-12-31T00:00:00"}
        io = IORecorder()
        result = board_triage.dispose(post, {"disposition": "GOAL"},
                                      io.as_dict(), goal_body=body)
        assert io.events == ["find_goal", "file_goal", "reply", "handled"]
        assert io.goals_filed[0]["resolves_by"] == "2026-12-31T00:00:00"
        assert result["goal_id"] == "g-test-1"
        # The reply goes to the post it answers and names the goal.
        assert io.replies[0][1] == "msg-20"
        assert "g-test-1" in io.replies[0][2]

    def test_reply_placeholder_is_replaced_by_the_goal_id(self):
        post = _make_post("msg-21", "agent-x@peer-env", ptype="request")
        io = IORecorder()
        board_triage.dispose(post, {"disposition": "GOAL"}, io.as_dict(),
                             goal_body={"title": "T"},
                             reply_text="Filed as {goal}, owner assigned.")
        assert io.replies[0][2] == "Filed as g-test-1, owner assigned."

    @pytest.mark.parametrize("existing,kwargs,goal,first_line", [
        ({}, {"goal_body": {"title": "T"}}, "g-test-1", "Tracked as g-test-1."),
        ({}, {"goal_body": {"title": "T"}, "reply_text": "Filed as {goal}."}, "g-test-1", "Filed as g-test-1."),
        ({"board_post:msg-26": "g-7-7"}, {"goal_body": {"title": "T"}}, "g-7-7", "Tracked as g-7-7."),
        ({}, {"covers": "g-7-7", "reply_text": "See {goal}."}, "g-7-7", "See g-7-7."),
        ({}, {"covers": "g-7-7"}, "g-7-7", "Tracked as g-7-7.")])
    def test_the_asker_is_told_that_the_goal_is_parked(self, existing, kwargs, goal, first_line):
        """Only the asker knows that work waits for it: an ask a HIGH goal waited for lay
        parked for eight hours behind a bare "Tracked as ..." (2026-12-27). So a goal just
        filed, one a second run finds and one that covers the post all say it, with the way
        to queue it; a queued goal adds nothing, and a bare --covers stays silent."""
        def lines(status):
            io = IORecorder(existing_goals=existing, goal_status=status)
            board_triage.dispose(_make_post("msg-26", "bravo", ptype="request"),
                                 {"disposition": "GOAL"}, io.as_dict(), **kwargs)
            assert io.events[-1] == "handled"
            return io.replies[0][2].split("\n") if io.replies else []
        first, parked = lines("candidate")
        assert first == first_line and parked.startswith("{} is parked, not queued.".format(goal))
        assert "--goal {} --verdict promote --necessity blocker --cites".format(goal) in parked
        assert lines("pending") == ([] if kwargs == {"covers": "g-7-7"} else [first_line])

    def test_a_status_that_cannot_be_read_leaves_the_post_for_a_second_run(self):
        """The goal is filed and the reply is not posted; the second run finds the goal."""
        io = IORecorder()

        def unread(goal_id):
            raise board_triage.DisposeError("aspirations-query.sh failed (rc=1): ")
        with pytest.raises(board_triage.DisposeError):
            board_triage.dispose(_make_post("msg-27", "bravo", ptype="request"),
                                 {"disposition": "GOAL"}, dict(io.as_dict(), goal_status=unread),
                                 goal_body={"title": "T"})
        assert io.events == ["find_goal", "file_goal"]

    def test_existing_goal_with_same_origin_is_reused_not_refiled(self):
        """A retry after a partial failure must not file a duplicate."""
        post = _make_post("msg-22", "agent-x@peer-env", ptype="directive")
        io = IORecorder(existing_goals={"board_post:msg-22": "g-77-01"})
        result = board_triage.dispose(post, {"disposition": "GOAL"},
                                      io.as_dict(), goal_body={"title": "T"})
        assert io.goals_filed == []
        assert result["goal_id"] == "g-77-01"
        assert "g-77-01" in io.replies[0][2]
        assert io.handled == [("coordination", "msg-22")]

    def test_a_review_request_post_is_labelled_review_request(self):
        """P4 (2026-11-29): a typed review-request post is the Review Gate's ask, so its
        goal carries the exempt head review_request:; every other post keeps board_post:."""
        assert board_triage.goal_origin("msg-30", "review-request") == "review_request:msg-30"
        assert board_triage.goal_origin("msg-30", " Review-Request ") == "review_request:msg-30"
        for ptype in ("request", "status", "directive", "review", "", None):
            assert board_triage.goal_origin("msg-30", ptype) == "board_post:msg-30"
        assert board_triage.goal_origin("msg-30") == "board_post:msg-30"

    def test_a_review_ask_filed_as_board_post_before_p4_is_reused(self):
        """The label changed under posts already filed: a review ask whose goal carries
        board_post:<id> is found and reused, never filed twice."""
        post = _make_post("msg-32", "agent-x@peer-env", ptype="review-request")
        io = IORecorder(existing_goals={"board_post:msg-32": "g-77-02"})
        result = board_triage.dispose(post, {"disposition": "GOAL"}, io.as_dict(),
                                      goal_body={"title": "T",
                                                 "origin_signal": "review_request:msg-32"})
        assert io.goals_filed == []
        assert result["goal_id"] == "g-77-02"
        assert io.events[:2] == ["find_goal", "find_goal"]
        # Control: a board_post: origin is looked up once, under its own label only.
        post2 = _make_post("msg-33", "agent-x@peer-env", ptype="request")
        io2 = IORecorder(existing_goals={"review_request:msg-33": "g-77-03"})
        board_triage.dispose(post2, {"disposition": "GOAL"}, io2.as_dict(),
                             goal_body={"title": "T", "origin_signal": "board_post:msg-33"})
        assert io2.events.count("find_goal") == 1 and len(io2.goals_filed) == 1

    def test_goal_not_filed_leaves_post_unhandled(self):
        """A refused filing raises, posts no reply and writes no receipt."""
        post = _make_post("msg-23", "agent-x@peer-env", ptype="directive")
        io = IORecorder(file_goal_result=None)
        with pytest.raises(board_triage.DisposeError):
            board_triage.dispose(post, {"disposition": "GOAL"}, io.as_dict(),
                                 goal_body={"title": "T"})
        assert io.replies == [] and io.handled == []

    def test_covers_notes_the_existing_goal_and_files_nothing(self):
        post = _make_post("msg-24", "bravo", ptype="request")
        io = IORecorder()
        result = board_triage.dispose(post, {"disposition": "GOAL"},
                                      io.as_dict(), covers="g-5-5")
        assert io.goals_filed == [] and io.replies == []
        assert io.notes[0][:2] == ("g-5-5", "msg-24")
        assert io.events == ["note", "handled"]
        assert result["goal_id"] == "g-5-5"

    def test_goal_without_covers_or_body_is_refused(self):
        post = _make_post("msg-25", "bravo", ptype="request")
        io = IORecorder()
        with pytest.raises(board_triage.DisposeError):
            board_triage.dispose(post, {"disposition": "GOAL"}, io.as_dict())
        assert io.events == []


# ---------------------------------------------------------------------------
# (e) budget persistence: write/read/reset, staleness
# ---------------------------------------------------------------------------

class TestBudgetPersistence:
    """Budget is persisted to JSON and resets correctly."""

    def test_write_and_read(self, budget_dir):
        board_triage.write_budget("zeta", {
            "iteration_id": "iter-1",
            "do_now_used": 2,
            "updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        })
        data = board_triage.read_budget("zeta")
        assert data["do_now_used"] == 2
        assert data["iteration_id"] == "iter-1"

    def test_reset_budget(self, budget_dir):
        board_triage.write_budget("zeta", {
            "iteration_id": "old",
            "do_now_used": 3,
            "updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        })
        data = board_triage.reset_budget("zeta", "iter-new")
        assert data["do_now_used"] == 0
        assert data["iteration_id"] == "iter-new"
        # Verify persisted.
        reread = board_triage.read_budget("zeta")
        assert reread["do_now_used"] == 0

    def test_staleness_reset(self, budget_dir):
        """Budget >2h old resets to empty on read."""
        old_ts = (
            datetime.now() - timedelta(hours=3)
        ).strftime("%Y-%m-%dT%H:%M:%S")
        board_triage.write_budget("zeta", {
            "iteration_id": "old",
            "do_now_used": 3,
            "updated": old_ts,
        })
        data = board_triage.read_budget("zeta")
        assert data["do_now_used"] == 0  # safety-net reset

    def test_missing_file_returns_empty(self, budget_dir):
        data = board_triage.read_budget("zeta")
        assert data["do_now_used"] == 0

    def test_bump_and_budget_left(self, budget_dir):
        board_triage.reset_budget("zeta", "iter-1")
        assert board_triage.budget_left("zeta") == 3
        assert board_triage.bump_budget("zeta") == 1
        assert board_triage.bump_budget("zeta") == 2
        assert board_triage.budget_left("zeta") == 1
        assert board_triage.bump_budget("zeta") == 3
        assert board_triage.budget_left("zeta") == 0
        # The count survives between calls: it is read back from the file.
        assert json.loads(budget_dir.read_text())["do_now_used"] == 3


# ---------------------------------------------------------------------------
# (f) classify_disposition: deadline in result when tag present
# ---------------------------------------------------------------------------

class TestClassifyDeadline:
    """classify_disposition includes deadline from expires:<ISO> tag."""

    def test_deadline_in_result(self, local_roster):
        post = _make_post("msg-30", "bravo", ptype="request",
                          tags=["requires_action_by:zeta",
                                "expires:2026-12-25T10:00:00"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert disp["deadline"] == "2026-12-25T10:00:00"

    def test_no_deadline_no_key(self, local_roster):
        post = _make_post("msg-31", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert "deadline" not in disp

    def test_peer_goal_with_deadline(self, local_roster):
        """Peer work ask -> GOAL, deadline carried through."""
        post = _make_post("msg-32", "agent-x@peer-env", ptype="directive",
                          tags=["expires:2026-07-01T00:00:00"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            local_roster=local_roster, environment_id="my-env",
        )
        assert disp["disposition"] == "GOAL"
        assert disp["deadline"] == "2026-07-01T00:00:00"


# ---------------------------------------------------------------------------
# (g) scan --since, DEFAULT_ACTIONABLE_TYPES includes blocker
# ---------------------------------------------------------------------------

class TestActionableTypes:
    """ACTIONABLE_TYPES reuses DEFAULT_ACTIONABLE_TYPES and includes blocker."""

    def test_blocker_is_actionable(self):
        """The 'blocker' type is in ACTIONABLE_TYPES."""
        assert "blocker" in board_triage.ACTIONABLE_TYPES

    def test_all_default_types_present(self):
        """All types from DEFAULT_ACTIONABLE_TYPES are in ACTIONABLE_TYPES."""
        from generation_phase_gate import DEFAULT_ACTIONABLE_TYPES as canonical
        for t in canonical:
            assert t in board_triage.ACTIONABLE_TYPES

    def test_blocker_post_classified_as_actionable(self, local_roster):
        """A blocker post addressed to this agent -> DO_NOW (not FYI)."""
        post = _make_post("msg-40", "bravo", ptype="blocker",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert disp["disposition"] == "DO_NOW"


# ---------------------------------------------------------------------------
# Test: FYI post becomes HANDLED with no reply (verification outcome 1)
# ---------------------------------------------------------------------------

class TestFYIPost:
    """An FYI post is marked HANDLED with no reply."""

    def test_fyi_non_actionable_type_handled_no_reply(self, local_roster):
        """A status post addressed to this agent -> FYI, marked handled,
        no reply posted."""
        post = _make_post("msg-100", "bravo", ptype="status",
                          text="all good here", tags=["zeta"])
        posts = [post]
        results = board_triage.scan(posts, "zeta", set())
        assert len(results) == 1

        disp = board_triage.classify_disposition(
            post, "bare-agent-tag", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert disp["disposition"] == "FYI"

        io = IORecorder()
        result = board_triage.dispose(post, disp, io.as_dict())
        assert ("coordination", "msg-100") in io.handled
        assert len(io.replies) == 0
        assert len(io.goals_filed) == 0
        assert result["disposition"] == "FYI"
        assert io.events == ["handled"]

    def test_status_post_with_a_demand_tag_is_an_ask_not_an_fyi(
            self, local_roster):
        """A status-shaped post carrying requires_action_by is an explicit
        ask, so it is DO NOW eligible rather than silently FYI."""
        post = _make_post("msg-101", "bravo", ptype="status",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            local_roster=local_roster)
        assert disp["disposition"] == "DO_NOW"


# ---------------------------------------------------------------------------
# Test: DO NOW budget (verification outcome 2)
# ---------------------------------------------------------------------------

class TestDONOWBudget:
    """DO NOW counts toward the budget; a fourth ask stays unhandled."""

    def test_do_now_decrements_budget(self, local_roster):
        post = _make_post("msg-110", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert disp["disposition"] == "DO_NOW"
        assert disp["do_now_remaining"] == 2

    def test_fourth_do_now_stays_unhandled(self, local_roster):
        posts = [
            _make_post("msg-{}".format(i), "bravo", ptype="request",
                       tags=["requires_action_by:zeta"])
            for i in range(120, 124)
        ]
        remaining = 3
        handled_count = 0
        over_budget_ids = []

        for p in posts:
            disp = board_triage.classify_disposition(
                p, "requires_action_by", do_now_remaining=remaining,
                local_roster=local_roster,
            )
            remaining = disp["do_now_remaining"]
            if disp["disposition"] == "DO_NOW":
                handled_count += 1
            elif disp["disposition"] == "OVER_BUDGET":
                over_budget_ids.append(p["id"])

        assert handled_count == 3
        assert over_budget_ids == ["msg-123"]

    def test_over_budget_not_marked_handled(self, local_roster):
        post = _make_post("msg-130", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=0,
            local_roster=local_roster,
        )
        assert disp["disposition"] == "OVER_BUDGET"

        io = IORecorder()
        result = board_triage.dispose(post, disp, io.as_dict())
        assert len(io.handled) == 0
        assert "left unhandled" in result["actions"][0]

    def test_over_budget_handled_next_iteration(self, local_roster):
        """Fourth ask stays unhandled in iteration 1,
        handled in iteration 2 with a fresh budget."""
        posts = [
            _make_post("msg-14{}".format(i), "bravo", ptype="request",
                       tags=["requires_action_by:zeta"])
            for i in range(4)
        ]

        remaining = 3
        it1_over = []
        for p in posts:
            disp = board_triage.classify_disposition(
                p, "requires_action_by", do_now_remaining=remaining,
                local_roster=local_roster,
            )
            remaining = disp["do_now_remaining"]
            if disp["disposition"] == "OVER_BUDGET":
                it1_over.append(p)

        assert len(it1_over) == 1

        # Iteration 2: fresh budget.
        disp2 = board_triage.classify_disposition(
            it1_over[0], "requires_action_by", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert disp2["disposition"] == "DO_NOW"


# ---------------------------------------------------------------------------
# Test: Peer work ask -> GOAL (verification outcome 3)
# ---------------------------------------------------------------------------

class TestPeerWorkAsk:
    """A work ask from another deployment becomes a GOAL."""

    def test_peer_directive_becomes_goal(self, local_roster):
        post = _make_post("msg-150", "service-a@peer-deployment",
                          ptype="directive",
                          text="Please run the weekly report")
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert disp["disposition"] == "GOAL"
        assert disp["is_peer"] is True

    def test_peer_request_becomes_goal(self, local_roster):
        post = _make_post("msg-151", "agent-b@peer-env",
                          ptype="request",
                          text="Can you check the pipeline?")
        disp = board_triage.classify_disposition(
            post, "first-line-address", do_now_remaining=3,
            local_roster=local_roster,
        )
        assert disp["disposition"] == "GOAL"
        assert disp["is_peer"] is True


# ---------------------------------------------------------------------------
# Test: code/money/production/owner-approval refused as DO NOW (outcome 3)
# ---------------------------------------------------------------------------

class TestNeverDONOW:
    """An ask that touches code, money, production or owner approval is
    refused as DO NOW."""

    def test_code_touch_becomes_goal(self, local_roster):
        post = _make_post("msg-160", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            touches={"code"}, local_roster=local_roster,
        )
        assert disp["disposition"] == "GOAL"
        assert "code" in disp["note"]
        assert disp["do_now_remaining"] == 3  # budget not consumed

    def test_money_touch_becomes_goal(self, local_roster):
        post = _make_post("msg-161", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            touches={"money"}, local_roster=local_roster,
        )
        assert disp["disposition"] == "GOAL"

    def test_production_touch_becomes_goal(self, local_roster):
        post = _make_post("msg-162", "bravo", ptype="directive",
                          tags=["requires_action_by:zeta"])
        disp = board_triage.classify_disposition(
            post, "requires_action_by", do_now_remaining=3,
            touches={"production"}, local_roster=local_roster,
        )
        assert disp["disposition"] == "GOAL"


# ---------------------------------------------------------------------------
# Test: scan addressing logic
# ---------------------------------------------------------------------------

class TestScan:
    """Scan picks up the right posts."""

    def test_scan_requires_action_by(self):
        posts = [
            _make_post("msg-170", "alpha", ptype="request",
                       tags=["requires_action_by:zeta"]),
            _make_post("msg-171", "alpha", ptype="request",
                       tags=["requires_action_by:bravo"]),
        ]
        results = board_triage.scan(posts, "zeta")
        assert len(results) == 1
        assert results[0][0]["id"] == "msg-170"

    def test_scan_everyone_no_routing_tag(self):
        post = _make_post("msg-172", "alpha", ptype="request",
                          text="all agents please note")
        results = board_triage.scan([post], "zeta")
        assert len(results) == 1
        assert results[0][1] == "everyone-no-tag"

    def test_scan_skips_own_posts(self):
        post = _make_post("msg-173", "zeta", ptype="request",
                          tags=["requires_action_by:zeta"])
        results = board_triage.scan([post], "zeta")
        assert len(results) == 0


# ---------------------------------------------------------------------------
# Test: an ask tagged only with its goal id or a topic has a reader ()
# ---------------------------------------------------------------------------

class TestScanTopicTags:
    """An ask's goal-id and topic tags are not addresses: it reaches every agent
    but its author unless a tag names another agent. A directive is the one
    exception, because Phase 2.07 reads directives by type."""

    def _reach(self, posts, roster):
        return {me: [(p["id"], why) for p, why in
                     board_triage.scan(posts, me, roster=roster)]
                for me in sorted(roster | {"echo"})}

    @pytest.mark.parametrize("ptype", sorted(
        board_triage.ACTIONABLE_TYPES - {"directive"}))
    def test_goal_and_topic_tags_reach_every_agent_but_the_author(
            self, ptype, local_roster):
        post = _make_post("msg-180", "alpha", ptype=ptype,
                          text="Independent read of use-transcript-build.py",
                          tags=["g-391-247", "use-proof", "pr-1512"])
        reach = self._reach([post], local_roster)
        assert reach["alpha"] == []
        for me in ("bravo", "zeta", "echo"):
            assert reach[me] == [("msg-180", "everyone-no-tag")], me

    @pytest.mark.parametrize("ptype", sorted(board_triage.ACTIONABLE_TYPES))
    def test_a_tag_naming_another_agent_still_narrows(
            self, ptype, local_roster):
        post = _make_post("msg-181", "alpha", ptype=ptype,
                          tags=["g-391-247", "zeta"])
        reach = self._reach([post], local_roster)
        assert reach["zeta"] == [("msg-181", "bare-agent-tag")]
        assert reach["bravo"] == [] and reach["echo"] == []

    @pytest.mark.parametrize("first_line,reached", [
        ("@zeta -- please read this head", {"zeta"}),
        ("zeta, bravo: whoever is free reads this head", {"zeta", "bravo"}),
        ("Read of msg-20261226-101010-zeta-12 is wanted", {"zeta", "bravo", "echo"}),
        ("alpha: a note from my own seat, please read", {"zeta", "bravo", "echo"}),
        ("zeta, or bravo if zeta is full: a short read", {"zeta", "bravo", "echo"}),
        ("@zeta: one read, please; anyone else is welcome", {"zeta", "bravo", "echo"}),
        ("Read wanted, routed to zeta; another seat may take it", {"zeta", "bravo", "echo"}),
        ("Review request: zeta-server timeout fix", {"zeta", "bravo", "echo"}),
    ])
    def test_a_first_line_that_addresses_an_agent_narrows_a_tagged_ask(
            self, first_line, reached, local_roster):
        post = _make_post("msg-191", "alpha", ptype="review-request",
                          text=first_line + "\nThe rest names bravo: once more.",
                          tags=["g-391-247"])
        reach = self._reach([post], local_roster)
        assert {me for me, got in reach.items() if got} == reached

    def test_the_authors_own_name_tag_does_not_narrow(self, local_roster):
        post = _make_post("msg-182", "alpha", ptype="review-request",
                          tags=["alpha", "g-391-247"])
        reach = self._reach([post], local_roster)
        assert reach["bravo"] == [("msg-182", "everyone-no-tag")]
        assert reach["zeta"] == [("msg-182", "everyone-no-tag")]

    def test_an_author_on_the_board_counts_as_an_agent_with_no_roster(self):
        seen = _make_post("msg-183", "omni@peer-env", ptype="status")
        to_omni = _make_post("msg-184", "alpha", ptype="review-request",
                             tags=["omni"])
        topic = _make_post("msg-185", "alpha", ptype="review-request",
                           tags=["g-1-1"])
        got = board_triage.scan([seen, to_omni, topic], "bravo", roster=set())
        assert [(p["id"], why) for p, why in got] == [
            ("msg-185", "everyone-no-tag")]

    def test_a_name_known_nowhere_reads_as_a_topic(self):
        """The safe direction: an ask nobody can be shown to own goes to all."""
        post = _make_post("msg-186", "alpha", ptype="review-request",
                          tags=["zeta"])
        got = board_triage.scan([post], "bravo", roster=set())
        assert [(p["id"], why) for p, why in got] == [
            ("msg-186", "everyone-no-tag")]

    def test_a_directive_with_a_topic_tag_is_left_to_its_own_lane(
            self, local_roster):
        """Phase 2.07 acks every directive by type, so listing it here too would
        be a second receipt for the same post."""
        post = _make_post("msg-187", "alpha", ptype="directive",
                          tags=["g-391-247"])
        assert board_triage.scan([post], "bravo", roster=local_roster) == []

    @pytest.mark.parametrize("ptype", ["status", "finding", "ready", "claim"])
    def test_a_post_that_asks_nothing_still_reaches_nobody(
            self, ptype, local_roster):
        post = _make_post("msg-187", "alpha", ptype=ptype, tags=["g-391-247"])
        assert board_triage.scan([post], "bravo", roster=local_roster) == []

    def test_the_default_roster_is_read_once_and_only_when_needed(
            self, monkeypatch):
        calls = []

        def roster():
            calls.append(1)
            return {"alpha", "bravo", "zeta"}

        monkeypatch.setattr(board_triage, "_get_local_roster", roster)
        untagged = _make_post("msg-188", "alpha", ptype="review-request")
        assert board_triage.scan([untagged], "bravo") != []
        assert calls == []
        posts = [_make_post("msg-189", "alpha", ptype="review-request",
                            tags=["zeta"]),
                 _make_post("msg-190", "alpha", ptype="review-request",
                            tags=["g-1-1"])]
        got = board_triage.scan(posts, "bravo")
        assert [p["id"] for p, _ in got] == ["msg-190"]
        assert calls == [1]


# ---------------------------------------------------------------------------
# Test: a reply to a post this agent authored ()
# ---------------------------------------------------------------------------

ASK = "msg-20261102-110244-alpha-464"          # an ask alpha posted
OTHER_ASK = "msg-20261102-110244-bravo-464"    # the same sequence number, another agent
CARRIED = "msg-20261102-125955-omni-522"       # a reply the goal record already names
GOAL_NOTE = ("U1 posted the ask {} (batch b1) and waits on the peer. The first "
             "reply, {}, is noted below. See also {}.".format(ASK, CARRIED, OTHER_ASK))


def _peer_reply(reply_to=ASK, msg_id="msg-20261102-151842-omni-624",
                author="omni"):
    """The reply the filing quotes: a peer's finding whose only tag is a from: tag
    (no requires_action_by, no bare agent tag) and whose first line addresses
    nobody, so reply_to is the ONLY thing that can route it."""
    return _make_post(msg_id, author, ptype="finding",
                      text="The per-batch ruling follows.",
                      tags=["from:omni@peer-env"], reply_to=reply_to)


class TestIdAuthor:
    @pytest.mark.parametrize("msg_id,agent", [
        ("msg-20261102-110244-alpha-464", "alpha"),
        ("msg-20261102-110244-Fleet-Mgr-12", "fleet-mgr"),
        ("msg-170", ""),
        ("", ""),
        (None, ""),
        ("msg-20261102-110244-alpha-464 trailing words", ""),
    ])
    def test_reads_the_minted_agent(self, msg_id, agent):
        assert board_triage.id_author(msg_id) == agent


class TestReplyToMine:
    """scan lists a reply to a post the agent authored, whether or not that post
    is still unhandled or inside the window.  The set it used to match against
    was the agent's own posts left in the unhandled window, and an author's
    follow-up --reply-to receipts the post it answers (g-115-14046)."""

    @staticmethod
    def _scan(monkeypatch, capsys, posts, agent="alpha"):
        monkeypatch.setattr(board_triage, "_board_read",
                            lambda channel, since, unhandled_only=False: posts)
        monkeypatch.setattr(board_triage, "_get_local_roster",
                            lambda: {"alpha", "bravo", "zeta"})
        monkeypatch.setattr(board_triage, "_get_environment_id",
                            lambda: "local-env")
        board_triage._cmd_scan(
            board_triage._build_parser().parse_args(["scan", "--json"]), agent)
        return [(p["id"], p["addressed_reason"])
                for p in json.loads(capsys.readouterr().out)]

    def test_a_reply_to_my_receipted_post_is_listed(self, monkeypatch, capsys):
        # The ask is NOT in the read: --unhandled-only dropped it because its
        # author receipted it.  The window holds the reply alone.
        assert self._scan(monkeypatch, capsys, [_peer_reply()]) == [
            ("msg-20261102-151842-omni-624", "reply-to-mine")]

    def test_a_reply_to_another_agents_post_is_not_listed(
            self, monkeypatch, capsys):
        # Negative control on the same fixture shape ...
        reply = _peer_reply(reply_to=OTHER_ASK)
        assert self._scan(monkeypatch, capsys, [reply]) == []
        # ... and the positive control: the predicate is live, it lists the same
        # reply for the agent whose post it answers.
        assert self._scan(monkeypatch, capsys, [reply], agent="bravo") == [
            ("msg-20261102-151842-omni-624", "reply-to-mine")]

    def test_a_parent_older_than_the_window_still_counts(
            self, monkeypatch, capsys):
        old = "msg-20260901-090000-alpha-12"  # months before the 72 h window
        assert self._scan(monkeypatch, capsys,
                          [_peer_reply(reply_to=old)]) == [
            ("msg-20261102-151842-omni-624", "reply-to-mine")]

    def test_ids_the_grammar_cannot_read_keep_the_old_derivation(
            self, monkeypatch, capsys):
        # A parent whose id is not minted ('msg-90') is matched the old way: it
        # is alpha's own post in the window.
        parent = _make_post("msg-90", "alpha", ptype="status", text="the ask")
        reply = _peer_reply(reply_to="msg-90")
        assert self._scan(monkeypatch, capsys, [parent, reply]) == [
            ("msg-20261102-151842-omni-624", "reply-to-mine")]

    def test_nothing_is_guessed_for_an_unreadable_parent(
            self, monkeypatch, capsys):
        assert self._scan(monkeypatch, capsys,
                          [_peer_reply(reply_to="no-such-post")]) == []

    def test_a_reply_by_another_seat_of_my_name_is_not_listed(
            self, monkeypatch, capsys):
        assert self._scan(monkeypatch, capsys,
                          [_peer_reply(author="alpha")]) == []


class TestClaimReplies:
    """The claim-time half: the unhandled replies to the asks the claimed goal's
    own record names (g-115-14046)."""

    def test_goal_asks_are_the_agents_own_ids_only(self):
        assert board_triage.goal_asks(GOAL_NOTE, "alpha") == {ASK}
        assert board_triage.goal_asks(GOAL_NOTE, "bravo") == {OTHER_ASK}
        assert board_triage.goal_asks("", "alpha") == set()
        assert board_triage.goal_asks(GOAL_NOTE, "") == set()

    def test_a_reply_to_a_named_ask_is_listed(self):
        reply = _peer_reply()
        assert board_triage.claim_replies([reply], "alpha", GOAL_NOTE) == [reply]

    def test_what_is_not_a_reply_to_a_named_ask_of_mine_is_left_out(self):
        not_named = _peer_reply(reply_to="msg-20261101-090000-alpha-7")
        not_mine = _peer_reply(reply_to=OTHER_ASK)
        my_own_seat = _peer_reply(author="alpha")
        already_carried = _peer_reply(msg_id=CARRIED)
        no_reply_to = _make_post("msg-20261102-160000-omni-700", "omni",
                                 ptype="finding", text="unrelated")
        assert board_triage.claim_replies(
            [not_named, not_mine, my_own_seat, already_carried, no_reply_to],
            "alpha", GOAL_NOTE) == []

    def test_a_goal_that_names_no_ask_of_mine_lists_nothing(self):
        assert board_triage.claim_replies(
            [_peer_reply()], "alpha", "A note that names {} only.".format(
                OTHER_ASK)) == []

    def test_hits_come_oldest_first(self):
        late = dict(_peer_reply(msg_id="msg-late"), timestamp="2026-11-02T15:00:00")
        early = dict(_peer_reply(msg_id="msg-early"), timestamp="2026-11-02T14:00:00")
        got = board_triage.claim_replies([late, early], "alpha", GOAL_NOTE)
        assert [p["id"] for p in got] == ["msg-early", "msg-late"]


# ---------------------------------------------------------------------------
# Test: short-form author-sequence resolution ()
# ---------------------------------------------------------------------------

SHORT_FORM_NOTE = "See alpha-287 for the ruling and bravo-522 for the counter."


class TestShortFormSeqs:
    def test_extracts_own_agent_sequences(self):
        assert board_triage.short_form_seqs(SHORT_FORM_NOTE, "alpha") == {"287"}

    def test_extracts_peer_sequences_too(self):
        assert board_triage.short_form_seqs(SHORT_FORM_NOTE, "bravo") == {"522"}

    def test_does_not_match_inside_a_full_msg_id(self):
        # The full id contains "alpha-464" as a substring but must not be
        # extracted as a short-form seq (guard-7651: full-id match).
        note = "See msg-20261215-093000-alpha-464 for details."
        assert board_triage.short_form_seqs(note, "alpha") == set()

    def test_empty_text_yields_empty_set(self):
        assert board_triage.short_form_seqs("", "alpha") == set()

    def test_no_agent_yields_empty_set(self):
        assert board_triage.short_form_seqs(SHORT_FORM_NOTE, "") == set()


class TestResolveShortForm:
    def test_resolves_unique_sequence_to_full_id(self):
        posts = [_make_post(ASK, "alpha", ptype="directive", text="the ask")]
        assert board_triage.resolve_short_form({"464"}, "alpha", posts) == {ASK}

    def test_refuses_ambiguous_sequence(self):
        # Two posts with the same sequence number but different full ids:
        # guard-7651 ambiguity refusal — resolve nothing.
        dup = "msg-20261210-110244-alpha-464"
        posts = [
            _make_post(ASK, "alpha", ptype="directive", text="ask v1"),
            _make_post(dup, "alpha", ptype="directive", text="ask v2"),
        ]
        assert board_triage.resolve_short_form({"464"}, "alpha", posts) == set()

    def test_ignores_other_agents_posts(self):
        # A bravo post with seq 464 must not resolve alpha-464.
        posts = [_make_post(OTHER_ASK, "bravo", ptype="directive", text="bravo ask")]
        assert board_triage.resolve_short_form({"464"}, "alpha", posts) == set()

    def test_empty_seqs_yields_empty_set(self):
        posts = [_make_post(ASK, "alpha", ptype="directive", text="ask")]
        assert board_triage.resolve_short_form(set(), "alpha", posts) == set()


class TestClaimRepliesShortForm:
    """End-to-end: a goal note citing alpha-287 in short form still finds
    unhandled replies to that post."""

    def test_short_form_citation_finds_reply(self):
        ask = _make_post("msg-20261215-093000-alpha-287", "alpha",
                         ptype="directive", text="the ask")
        reply = _peer_reply(reply_to="msg-20261215-093000-alpha-287",
                            msg_id="msg-20261216-100000-omni-700", author="omni")
        goal_text = "Address alpha-287 feedback before merging."
        hits = board_triage.claim_replies([ask, reply], "alpha", goal_text)
        assert len(hits) == 1
        assert hits[0]["id"] == "msg-20261216-100000-omni-700"

    def test_ambiguous_short_form_finds_nothing(self):
        # Two alpha posts with seq 287 — resolution refuses, no replies listed.
        ask1 = _make_post("msg-20261215-093000-alpha-287", "alpha",
                          ptype="directive", text="ask v1")
        ask2 = _make_post("msg-20261210-093000-alpha-287", "alpha",
                          ptype="directive", text="ask v2")
        reply = _peer_reply(reply_to="msg-20261215-093000-alpha-287",
                            msg_id="msg-20261216-100000-omni-700", author="omni")
        goal_text = "Address alpha-287 feedback."
        hits = board_triage.claim_replies([ask1, ask2, reply], "alpha", goal_text)
        assert hits == []

    def test_full_id_still_works_alongside_short_form(self):
        # Mixed note: one full-id ask, one short-form ask. Both resolve.
        full_ask = _make_post(ASK, "alpha", ptype="directive", text="full ask")
        short_ask = _make_post("msg-20261215-093000-alpha-287", "alpha",
                               ptype="directive", text="short ask")
        reply_full = _peer_reply(reply_to=ASK,
                                 msg_id="msg-20261216-110000-omni-800", author="omni")
        reply_short = _peer_reply(reply_to="msg-20261215-093000-alpha-287",
                                  msg_id="msg-20261216-120000-omni-900", author="omni")
        goal_text = "See {} and alpha-287.".format(ASK)
        hits = board_triage.claim_replies(
            [full_ask, short_ask, reply_full, reply_short], "alpha", goal_text)
        assert len(hits) == 2
        ids = {h["id"] for h in hits}
        assert ids == {"msg-20261216-110000-omni-800", "msg-20261216-120000-omni-900"}

    def test_resolution_posts_defaults_to_posts(self):
        # When resolution_posts is None, claim_replies uses posts for resolution.
        ask = _make_post("msg-20261215-093000-alpha-287", "alpha",
                         ptype="directive", text="the ask")
        reply = _peer_reply(reply_to="msg-20261215-093000-alpha-287",
                            msg_id="msg-20261216-100000-omni-700", author="omni")
        goal_text = "Address alpha-287."
        hits = board_triage.claim_replies([ask, reply], "alpha", goal_text)
        assert len(hits) == 1


class TestClaimRepliesCommandShortForm:
    """CLI-level: _cmd_claim_replies does a wider read when short-form cites exist."""

    @staticmethod
    def _run(monkeypatch, capsys, stdin, posts=None, wide_posts=None):
        calls = []

        def fake_read(channel, since, unhandled_only=False):
            calls.append((channel, since, unhandled_only))
            if not unhandled_only and wide_posts is not None:
                return wide_posts
            return posts or []

        monkeypatch.setattr(board_triage, "_board_read", fake_read)
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        board_triage._cmd_claim_replies(
            board_triage._build_parser().parse_args(
                ["claim-replies", "--goal-file", "-"]), "alpha")
        cap = capsys.readouterr()
        return cap.out, cap.err, calls

    @staticmethod
    def _record(note=SHORT_FORM_NOTE):
        goal = {"id": "g-9-9", "progress_note": note}
        return json.dumps({"goal": goal})

    def test_wider_read_when_short_form_and_no_full_asks(self, monkeypatch, capsys):
        # No full-id asks in the note, only short-form: the command should do
        # a second wider read (unhandled_only=False) to resolve.
        ask = _make_post("msg-20261215-093000-alpha-287", "alpha",
                         ptype="directive", text="the ask")
        reply = _peer_reply(reply_to="msg-20261215-093000-alpha-287",
                            msg_id="msg-20261216-100000-omni-700", author="omni")
        out, err, calls = self._run(
            monkeypatch, capsys, self._record(),
            posts=[reply], wide_posts=[ask, reply])
        # Should have done at least 2 reads: one unhandled, one wide
        assert len(calls) >= 2
        assert any(not u for _, _, u in calls)  # at least one wide read
        assert "msg-20261216-100000-omni-700" in out

    def test_no_wide_read_when_full_asks_exist(self, monkeypatch, capsys):
        # Note has a full-id ask: no need for the wider resolution read.
        note_with_full = "See {} for the ruling.".format(ASK)
        reply = _peer_reply()
        out, err, calls = self._run(
            monkeypatch, capsys, self._record(note=note_with_full),
            posts=[reply])
        # Only one read (the normal unhandled read), no wide read
        assert all(u for _, _, u in calls)  # all reads are unhandled_only=True
        assert "msg-20261102-151842-omni-624" in out


class TestClaimRepliesCommand:
    @staticmethod
    def _run(monkeypatch, capsys, stdin, posts=None, read_error=None):
        calls = []

        def fake_read(channel, since, unhandled_only=False):
            calls.append((channel, since, unhandled_only))
            if read_error is not None:
                raise read_error
            return posts or []

        monkeypatch.setattr(board_triage, "_board_read", fake_read)
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        board_triage._cmd_claim_replies(
            board_triage._build_parser().parse_args(
                ["claim-replies", "--goal-file", "-"]), "alpha")
        cap = capsys.readouterr()
        return cap.out, cap.err, calls

    @staticmethod
    def _record(note=GOAL_NOTE, wrapped=True):
        goal = {"id": "g-9-9", "progress_note": note}
        return json.dumps({"goal": goal} if wrapped else goal)

    def test_the_reply_to_a_named_ask_prints_the_banner(
            self, monkeypatch, capsys):
        reply = dict(_peer_reply(), timestamp="2026-11-02T15:18:42")
        out, err, calls = self._run(monkeypatch, capsys, self._record(), [reply])
        assert "BOARD REPLIES TO THIS GOAL'S ASKS" in out
        assert "g-9-9" in out
        assert "msg-20261102-151842-omni-624" in out and ASK in out
        # the read command is narrowed to the reply's author: a bare --since
        # would hand back every post on the board since that time
        assert ("board-read.sh --channel coordination --since 2026-11-02T15:18:42"
                " --author omni --json") in out
        assert err == ""
        # the unhandled read, over the same 72 h window scan uses
        assert calls == [("coordination", 72, True)]

    def test_a_bare_record_without_the_goal_wrapper_reads_the_same(
            self, monkeypatch, capsys):
        out, _err, _calls = self._run(
            monkeypatch, capsys, self._record(wrapped=False), [_peer_reply()])
        assert "msg-20261102-151842-omni-624" in out

    def test_a_goal_naming_no_ask_of_mine_reads_no_board_and_prints_nothing(
            self, monkeypatch, capsys):
        # Both kinds of cite, full id and short form (), are read off
        # the record itself, so with neither there is no ask a post could answer
        # and the read would be a wasted daemon call on every such claim.
        out, err, calls = self._run(
            monkeypatch, capsys, self._record(note="names {} only".format(OTHER_ASK)))
        assert (out, err) == ("", "")
        assert calls == []

    def test_no_reply_prints_nothing(self, monkeypatch, capsys):
        out, err, calls = self._run(monkeypatch, capsys, self._record(), [])
        assert (out, err) == ("", "")
        assert len(calls) == 1  # it did read: the silence is a measurement

    def test_a_failed_read_is_said_and_never_raises(self, monkeypatch, capsys):
        out, err, _calls = self._run(
            monkeypatch, capsys, self._record(),
            read_error=board_triage.DisposeError("board-read.sh failed (rc=1)"))
        assert out == ""
        assert "were not checked" in err and "rc=1" in err

    def test_an_unreadable_record_is_said_and_never_raises(
            self, monkeypatch, capsys):
        out, err, calls = self._run(monkeypatch, capsys, "not json")
        assert out == "" and calls == []
        assert "could not be read" in err

    def test_more_than_the_limit_keeps_the_newest_and_says_so(
            self, monkeypatch, capsys):
        replies = [dict(_peer_reply(msg_id="msg-r%02d" % i),
                        timestamp="2026-11-02T15:%02d:00" % i) for i in range(10)]
        out, _err, _calls = self._run(monkeypatch, capsys, self._record(), replies)
        assert "10 unhandled post(s)" in out
        assert "msg-r09" in out and "msg-r02" in out
        assert "msg-r01" not in out and "msg-r00" not in out
        assert "(2 older not shown)" in out

    def test_one_read_command_per_reply_author_from_its_earliest_reply(
            self, monkeypatch, capsys):
        replies = [
            dict(_peer_reply(msg_id="msg-x1", author="omni"), timestamp="2026-11-02T15:00:00"),
            dict(_peer_reply(msg_id="msg-x2", author="bravo"), timestamp="2026-11-02T15:05:00"),
            dict(_peer_reply(msg_id="msg-x3", author="omni"), timestamp="2026-11-02T15:10:00"),
        ]
        out, _err, _calls = self._run(monkeypatch, capsys, self._record(), replies)
        reads = [line.strip() for line in out.splitlines() if "Full text:" in line]
        assert reads == [
            "Full text: bash core/scripts/board-read.sh --channel coordination "
            "--since 2026-11-02T15:00:00 --author omni --json",
            "Full text: bash core/scripts/board-read.sh --channel coordination "
            "--since 2026-11-02T15:05:00 --author bravo --json",
        ]

    def test_the_subcommand_requires_a_goal_file(self, capsys):
        with pytest.raises(SystemExit):
            board_triage._build_parser().parse_args(["claim-replies"])
        assert "--goal-file" in capsys.readouterr().err


class TestClaimScriptWiring:
    """aspirations-claim.sh runs the banner after every landed claim, on stderr,
    and a failure of it cannot fail the claim."""

    def test_the_claim_script_calls_it_failopen_before_the_announce(self):
        text = (CORE_SCRIPTS / "aspirations-claim.sh").read_text(encoding="utf-8")
        fn = text.index("_post_claim_effects() {")
        call = text.index('board-triage.sh" claim-replies --goal-file -', fn)
        announce_guard = text.index('[ -z "${claimed_by:-}" ] && return 0', fn)
        assert fn < call < announce_guard
        assert re.search(r"claim-replies --goal-file - \\\n\s+>&2 \|\| true", text)


# ---------------------------------------------------------------------------
# Test: dispose side effects
# ---------------------------------------------------------------------------

class TestDispose:
    """Dispose records the right side effects."""

    def test_fyi_dispose_marks_handled(self):
        post = _make_post("msg-180", "alpha", ptype="status")
        disp = {"disposition": "FYI"}
        io = IORecorder()
        result = board_triage.dispose(post, disp, io.as_dict())
        assert ("coordination", "msg-180") in io.handled
        assert result["disposition"] == "FYI"

    def test_over_budget_does_not_mark_handled(self):
        post = _make_post("msg-181", "alpha", ptype="request")
        disp = {"disposition": "OVER_BUDGET"}
        io = IORecorder()
        board_triage.dispose(post, disp, io.as_dict())
        assert len(io.handled) == 0

    def test_noted_not_filing_marks_handled(self):
        post = _make_post("msg-182", "alpha", ptype="request")
        disp = {"disposition": "NOTED_NOT_FILING"}
        io = IORecorder()
        board_triage.dispose(post, disp, io.as_dict(),
                             reason="someday: not this quarter")
        assert ("coordination", "msg-182") in io.handled

    def test_noted_not_filing_needs_a_reason(self):
        post = _make_post("msg-183", "alpha", ptype="request")
        io = IORecorder()
        with pytest.raises(board_triage.DisposeError):
            board_triage.dispose(post, {"disposition": "NOTED_NOT_FILING"},
                                 io.as_dict(), reason="  ")
        assert io.events == []


# ---------------------------------------------------------------------------
# (h) A PLANTED board in a tmp world: real HANDLED receipts, never the live one
# ---------------------------------------------------------------------------

@pytest.fixture()
def planted_board(tmp_path, monkeypatch):
    """board.BOARD_DIR pointed at a tmp dir; exposes the REAL receipt writer."""
    import board
    board_dir = tmp_path / "board"
    board_dir.mkdir()
    monkeypatch.setattr(board, "BOARD_DIR", board_dir)

    class Planted:
        channel = "coordination"

        def mark_handled(self, channel, msg_id):
            board._append_receipts(channel, "zeta", "sid-test", [msg_id],
                                   "handled")

        def handled_ids(self):
            return board._load_read_msg_ids(self.channel, "zeta", "handled")

        def rows(self):
            path = board.reads_sidecar_path(self.channel)
            if not path.exists():
                return []
            return [json.loads(ln) for ln in path.read_text().splitlines()
                    if ln.strip()]

    return Planted()


def _run_dispose(monkeypatch, planted, rec, post, flags, diaries=None):
    """Drive the real dispose CLI path; the goal/reply/note seams are the
    recorder's, the HANDLED receipt is the planted board's real writer."""
    io = rec.as_dict()
    io["mark_handled"] = planted.mark_handled
    monkeypatch.setattr(board_triage, "_read_post_by_id",
                        lambda channel, msg_id, since: post)
    monkeypatch.setattr(board_triage, "_real_io", lambda agent=None: io)
    monkeypatch.setattr(board_triage, "_get_local_roster",
                        lambda: {"alpha", "bravo", "zeta"})
    monkeypatch.setattr(board_triage, "_get_environment_id",
                        lambda: "local-env")
    log = [] if diaries is None else diaries
    monkeypatch.setattr(board_triage, "_append_diary",
                        lambda *a, **k: log.append(a) or True)
    args = board_triage._build_parser().parse_args(
        ["dispose", "--msg-id", post["id"]] + flags)
    try:
        board_triage._cmd_dispose(args, "zeta")
    except SystemExit as exc:
        return exc.code
    return 0


class TestPlantedBoard:
    """End to end over a planted tmp board: the receipts are real rows."""

    def test_fyi_writes_one_handled_receipt_and_no_reply(
            self, planted_board, monkeypatch):
        post = _make_post("msg-p1", "bravo", ptype="status", tags=["zeta"])
        rec = IORecorder()
        assert _run_dispose(monkeypatch, planted_board, rec, post,
                            ["--disposition", "FYI"]) == 0
        rows = planted_board.rows()
        assert [(r["msg_id"], r["reader_agent"], r.get("kind"))
                for r in rows] == [("msg-p1", "zeta", "handled")]
        assert rec.replies == []

    def test_fourth_do_now_waits_and_is_handled_next_iteration(
            self, planted_board, budget_dir, tmp_path, monkeypatch):
        reply = tmp_path / "r.txt"
        reply.write_text("answered from the records")
        flags = ["--disposition", "DO_NOW", "--touches", "records",
                 "--reply-file", str(reply)]
        board_triage.reset_budget("zeta", "it-1")
        posts = [_make_post("msg-q{}".format(i), "bravo", ptype="request",
                            tags=["requires_action_by:zeta"])
                 for i in range(4)]
        codes, recs, diaries = [], [], []
        for p in posts:
            rec = IORecorder()
            recs.append(rec)
            codes.append(_run_dispose(monkeypatch, planted_board, rec, p,
                                      flags, diaries))
        assert codes == [0, 0, 0, 3]
        # The answer went out with --reply-to the post; the fourth did nothing.
        assert recs[0].replies[0][:2] == ("coordination", "msg-q0")
        assert recs[3].replies == []
        assert planted_board.handled_ids() == {"msg-q0", "msg-q1", "msg-q2"}
        assert len(diaries) == 3          # one diary line per DO NOW
        assert board_triage.budget_left("zeta") == 0
        # The next iteration (scan --begin-iteration) refills the budget.
        board_triage.reset_budget("zeta", "it-2")
        assert _run_dispose(monkeypatch, planted_board, IORecorder(),
                            posts[3], flags, diaries) == 0
        assert "msg-q3" in planted_board.handled_ids()

    def test_peer_work_ask_becomes_goal_with_deadline_and_named_reply(
            self, planted_board, tmp_path, monkeypatch):
        desc = tmp_path / "d.txt"
        desc.write_text("Do the thing the peer asked for.")
        post = _make_post("msg-peer1", "agent-x@other-env", ptype="directive",
                          tags=["requires_action_by:zeta",
                                "expires:2026-11-01T00:00:00"])
        rec = IORecorder()
        assert _run_dispose(
            monkeypatch, planted_board, rec, post,
            ["--disposition", "GOAL", "--title", "Peer ask",
             "--description-file", str(desc), "--aspiration", "asp-1"]) == 0
        body = rec.goals_filed[0]
        assert body["origin_signal"] == "board_post:msg-peer1"
        assert body["resolves_by"] == "2026-11-01T00:00:00"
        assert body["aspiration"] == "asp-1" and body["description"]
        assert rec.replies[0][1] == "msg-peer1"
        assert "g-test-1" in rec.replies[0][2]
        assert planted_board.handled_ids() == {"msg-peer1"}

    def test_a_review_request_post_files_its_goal_under_review_request(
            self, planted_board, tmp_path, monkeypatch):
        """P4: the CLI path (_new_goal_body) stamps the review ask's exempt head."""
        desc = tmp_path / "d.txt"
        desc.write_text("Review the close of g-1-1.")
        post = _make_post("msg-rr1", "agent-x@other-env", ptype="review-request",
                          tags=["requires_action_by:zeta"])
        rec = IORecorder()
        assert _run_dispose(
            monkeypatch, planted_board, rec, post,
            ["--disposition", "GOAL", "--title", "Review g-1-1",
             "--description-file", str(desc), "--aspiration", "asp-1"]) == 0
        assert rec.goals_filed[0]["origin_signal"] == "review_request:msg-rr1"

    def test_a_review_ask_goal_names_its_asker_in_not_by(
            self, planted_board, tmp_path, monkeypatch):
        """: the asker asked the others, so the claim gate keeps it off."""
        desc = tmp_path / "d.txt"
        desc.write_text("Review the close of g-1-1.")
        post = _make_post("msg-rr2", "alpha", ptype="review-request",
                          tags=["g-1-1"])
        rec = IORecorder()
        assert _run_dispose(
            monkeypatch, planted_board, rec, post,
            ["--disposition", "GOAL", "--title", "Review g-1-1",
             "--description-file", str(desc), "--aspiration", "asp-1"]) == 0
        assert rec.goals_filed[0]["not_by"] == ["alpha"]

    def test_a_peer_deployments_review_ask_bars_no_local_agent(
            self, planted_board, tmp_path, monkeypatch):
        """alpha@acme-mind is not this world's alpha: its review ask must not
        put 'alpha' in not_by, or the claim gate refuses the local alpha."""
        from gates.independent_read import evaluate
        desc = tmp_path / "d.txt"
        desc.write_text("Review the close of g-1-1.")
        post = _make_post("msg-rr7", "alpha@acme-mind", ptype="review-request",
                          tags=["g-1-1"])
        rec = IORecorder()
        assert _run_dispose(
            monkeypatch, planted_board, rec, post,
            ["--disposition", "GOAL", "--title", "Review g-1-1",
             "--description-file", str(desc), "--aspiration", "asp-1"]) == 0
        body = rec.goals_filed[0]
        assert "alpha" not in (body.get("not_by") or [])
        assert evaluate("alpha", body, telemetry=False)["would_block"] is False

    def test_a_peer_review_ask_keeps_a_not_by_given_in_the_body(
            self, planted_board, tmp_path, monkeypatch):
        goal = tmp_path / "g.json"
        goal.write_text(json.dumps({
            "title": "Review g-1-1", "description": "Read it.",
            "aspiration": "asp-1", "not_by": ["echo"]}))
        post = _make_post("msg-rr8", "alpha@acme-mind", ptype="review-request")
        rec = IORecorder()
        assert _run_dispose(monkeypatch, planted_board, rec, post,
                            ["--disposition", "GOAL", "--file-goal",
                             str(goal)]) == 0
        assert rec.goals_filed[0]["not_by"] == ["echo"]

    def test_a_local_asker_qualified_with_this_worlds_env_is_still_barred(
            self, planted_board, tmp_path, monkeypatch):
        desc = tmp_path / "d.txt"
        desc.write_text("Review the close of g-1-1.")
        post = _make_post("msg-rr9", "alpha@local-env", ptype="review-request",
                          tags=["g-1-1"])
        rec = IORecorder()
        assert _run_dispose(
            monkeypatch, planted_board, rec, post,
            ["--disposition", "GOAL", "--title", "Review g-1-1",
             "--description-file", str(desc), "--aspiration", "asp-1"]) == 0
        assert rec.goals_filed[0]["not_by"] == ["alpha"]

    def test_a_not_by_in_the_body_is_widened_not_replaced(
            self, planted_board, tmp_path, monkeypatch):
        goal = tmp_path / "g.json"
        goal.write_text(json.dumps({
            "title": "Review g-1-1", "description": "Read it.",
            "aspiration": "asp-1", "not_by": ["Echo"]}))
        post = _make_post("msg-rr3", "alpha", ptype="review-request")
        rec = IORecorder()
        assert _run_dispose(monkeypatch, planted_board, rec, post,
                            ["--disposition", "GOAL", "--file-goal",
                             str(goal)]) == 0
        assert rec.goals_filed[0]["not_by"] == ["alpha", "echo"]

    def test_a_not_by_that_is_not_a_list_is_left_for_the_add_path_to_refuse(
            self, planted_board, tmp_path, monkeypatch):
        # Widening a string would spell it into one-letter names; the add path
        # refuses a non-list not_by with its own message.
        goal = tmp_path / "g.json"
        goal.write_text(json.dumps({
            "title": "Review g-1-1", "description": "Read it.",
            "aspiration": "asp-1", "not_by": "echo"}))
        post = _make_post("msg-rr5", "alpha", ptype="review-request")
        rec = IORecorder()
        assert _run_dispose(monkeypatch, planted_board, rec, post,
                            ["--disposition", "GOAL", "--file-goal",
                             str(goal)]) == 0
        assert rec.goals_filed[0]["not_by"] == "echo"

    def test_a_review_goal_routed_to_its_asker_is_filed_as_given_with_a_warning(
            self, planted_board, tmp_path, monkeypatch, capsys):
        # not_by [alpha] beside intended_agent alpha would be refused at the add
        # path, and the post left unhandled: keep the body, say why.
        goal = tmp_path / "g.json"
        goal.write_text(json.dumps({
            "title": "Review g-1-1", "description": "Read it.",
            "aspiration": "asp-1", "intended_agent": "alpha"}))
        post = _make_post("msg-rr4", "alpha", ptype="review-request")
        rec = IORecorder()
        assert _run_dispose(monkeypatch, planted_board, rec, post,
                            ["--disposition", "GOAL", "--file-goal",
                             str(goal)]) == 0
        assert "not_by" not in rec.goals_filed[0]
        assert "filed without its asker in not_by" in capsys.readouterr().err

    def test_a_widened_not_by_naming_every_agent_is_filed_as_given_with_a_warning(
            self, planted_board, tmp_path, monkeypatch, capsys):
        # bravo and zeta plus the asker is the whole roster (alpha, bravo, zeta
        # here), a list the add path refuses: keep the body, say why.
        goal = tmp_path / "g.json"
        goal.write_text(json.dumps({
            "title": "Review g-1-1", "description": "Read it.",
            "aspiration": "asp-1", "not_by": ["bravo", "zeta"]}))
        post = _make_post("msg-rr6", "alpha", ptype="review-request")
        rec = IORecorder()
        assert _run_dispose(monkeypatch, planted_board, rec, post,
                            ["--disposition", "GOAL", "--file-goal",
                             str(goal)]) == 0
        assert rec.goals_filed[0]["not_by"] == ["bravo", "zeta"]
        assert "filed without its asker in not_by" in capsys.readouterr().err

    def test_a_goal_from_any_other_post_type_gets_no_not_by(
            self, planted_board, tmp_path, monkeypatch):
        desc = tmp_path / "d.txt"
        desc.write_text("Do it.")
        for n, ptype in enumerate(("request", "directive", "status")):
            post = _make_post("msg-nb%d" % n, "alpha", ptype=ptype,
                              tags=["requires_action_by:zeta"])
            rec = IORecorder()
            assert _run_dispose(
                monkeypatch, planted_board, rec, post,
                ["--disposition", "GOAL", "--title", "T",
                 "--description-file", str(desc), "--aspiration", "asp-1"]) == 0
            assert "not_by" not in rec.goals_filed[0], ptype

    def test_peer_work_ask_is_never_do_now_fyi_or_noted(
            self, planted_board, budget_dir, monkeypatch):
        post = _make_post("msg-peer2", "agent-x@other-env", ptype="request")
        for flags in (["--disposition", "DO_NOW", "--touches", "records"],
                      ["--disposition", "FYI"],
                      ["--disposition", "NOTED_NOT_FILING", "--reason", "x"]):
            assert _run_dispose(monkeypatch, planted_board, IORecorder(),
                                post, flags) == 2
        assert planted_board.handled_ids() == set()

    def test_a_cc_only_agent_may_close_a_peer_work_ask_without_filing(
            self, planted_board, budget_dir, monkeypatch):
        # Decision (4), -a -> -d: the post names alpha and
        # only cc's zeta, so zeta closing it files nothing (the pair  and
        #  was two goals for one ask, 51 s apart), while DO_NOW stays out.
        for n, flags in enumerate((
                ["--disposition", "FYI"],
                ["--disposition", "NOTED_NOT_FILING", "--reason", "alpha owns it"])):
            post = _make_post("msg-cc%d" % n, "agent-x@other-env",
                              ptype="request", text="@alpha (cc @zeta) go",
                              tags=["requires_action_by:alpha"])
            rec = IORecorder()
            assert _run_dispose(monkeypatch, planted_board, rec, post,
                                flags) == 0
            assert rec.goals_filed == [] and rec.replies == []
        assert planted_board.handled_ids() == {"msg-cc0", "msg-cc1"}
        post = _make_post("msg-cc2", "agent-x@other-env", ptype="request",
                          tags=["requires_action_by:alpha"])
        assert _run_dispose(monkeypatch, planted_board, IORecorder(), post,
                            ["--disposition", "DO_NOW", "--touches",
                             "records"]) == 2

    def test_the_named_addressee_still_needs_a_goal_for_a_peer_work_ask(
            self, planted_board, budget_dir, monkeypatch):
        # The control that makes the cc-only relaxation a distinction: with the
        # tag naming zeta itself, FYI and NOTED_NOT_FILING stay refused.
        post = _make_post("msg-nm1", "agent-x@other-env", ptype="request",
                          tags=["requires_action_by:alpha",
                                "requires_action_by:zeta"])
        for flags in (["--disposition", "FYI"],
                      ["--disposition", "NOTED_NOT_FILING", "--reason", "x"]):
            assert _run_dispose(monkeypatch, planted_board, IORecorder(),
                                post, flags) == 2
        assert planted_board.handled_ids() == set()

    def test_is_cc_only_reads_the_routing_tags(self):
        mk = lambda tags: _make_post("msg-x", "agent-x@other-env",  # noqa: E731
                                     ptype="request", tags=tags)
        assert board_triage.is_cc_only(
            mk(["requires_action_by:alpha"]), "zeta") is True
        assert board_triage.is_cc_only(
            mk(["requires_action_by:alpha", "zeta"]), "zeta") is True
        assert board_triage.is_cc_only(
            mk(["requires_action_by:zeta"]), "zeta") is False
        assert board_triage.is_cc_only(
            mk(["requires_action_by:alpha", "requires_action_by:zeta"]),
            "zeta") is False
        assert board_triage.is_cc_only(mk([]), "zeta") is False
        assert board_triage.is_cc_only(mk(["zeta"]), "zeta") is False

    @pytest.mark.parametrize("touch", ["code", "money", "production",
                                       "owner-approval"])
    def test_touching_code_money_production_approval_refuses_do_now(
            self, touch, planted_board, budget_dir, tmp_path, monkeypatch):
        reply = tmp_path / "r.txt"
        reply.write_text("x")
        board_triage.reset_budget("zeta", "it-1")
        post = _make_post("msg-t1", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        assert _run_dispose(monkeypatch, planted_board, IORecorder(), post,
                            ["--disposition", "DO_NOW", "--touches", touch,
                             "--reply-file", str(reply)]) == 2
        assert planted_board.handled_ids() == set()
        assert board_triage.budget_left("zeta") == 3   # budget not consumed

    def test_flag_validation_exit_codes(self, planted_board, budget_dir,
                                        tmp_path, monkeypatch):
        post = _make_post("msg-v1", "bravo", ptype="request")
        run = lambda flags: _run_dispose(  # noqa: E731
            monkeypatch, planted_board, IORecorder(), post, flags)
        assert run(["--disposition", "DO_NOW"]) == 2                  # no --touches
        assert run(["--disposition", "DO_NOW", "--touches", "typo"]) == 2
        assert run(["--disposition", "GOAL"]) == 2                    # no target
        assert run(["--disposition", "GOAL", "--covers", "g-1-1",
                    "--title", "T"]) == 2                              # two targets
        assert run(["--disposition", "NOTED_NOT_FILING"]) == 2        # no reason
        assert planted_board.handled_ids() == set()


# ---------------------------------------------------------------------------
# (i) The REAL wrappers: argv and parsing, with subprocess.run recorded
# ---------------------------------------------------------------------------

class TestRealWrappers:
    @staticmethod
    def _fake_run(monkeypatch, stdout="", returncode=0, stderr=""):
        calls = []

        class Done:
            pass

        def fake(cmd, **kw):
            calls.append((cmd, kw))
            done = Done()
            done.stdout, done.stderr, done.returncode = stdout, stderr, returncode
            return done
        monkeypatch.setattr("subprocess.run", fake)
        return calls

    def test_file_goal_reads_the_id_and_strips_aspiration(self, monkeypatch):
        calls = self._fake_run(monkeypatch, stdout='{"id": "g-9-9"}')
        assert board_triage._real_file_goal(
            {"title": "T", "aspiration": "asp-1"}) == "g-9-9"
        cmd, kw = calls[0]
        assert "aspirations-add-goal.sh" in cmd[1]
        assert cmd[-2:] == ["--aspiration", "asp-1"]
        assert "aspiration" not in json.loads(kw["input"])

    def test_file_goal_passes_the_wrappers_warnings_on(self, monkeypatch, capsys):
        self._fake_run(monkeypatch, stdout='{"id": "g-9-9"}', stderr="WARN: parked as a candidate\n")
        assert board_triage._real_file_goal({"title": "T"}) == "g-9-9"
        assert capsys.readouterr().err == "WARN: parked as a candidate\n"

    def test_file_goal_refusal_returns_none(self, monkeypatch):
        self._fake_run(monkeypatch, stdout='{"error": "goal_duplication_blocked"}',
                       returncode=1)
        assert board_triage._real_file_goal({"title": "T"}) is None

    def test_post_reply_is_a_reply_to_with_the_text_on_stdin(self, monkeypatch):
        calls = self._fake_run(monkeypatch)
        board_triage._real_post_reply("coordination", "msg-1", "hello")
        cmd, kw = calls[0]
        assert "board-post.sh" in cmd[1]
        assert cmd[cmd.index("--reply-to") + 1] == "msg-1"
        assert kw["input"] == "hello"

    def test_note_goal_marker_comes_from_the_message_id(self, monkeypatch):
        calls = self._fake_run(monkeypatch)
        board_triage._real_note_goal("g-1-1", "msg-2026/10", "a note")
        cmd, kw = calls[0]
        assert "goal-field-append.sh" in cmd[1]
        assert cmd[-6:] == ["--source", "world", "g-1-1", "progress_note",
                            "board-msg-2026-10", "--value-stdin"]
        assert kw["input"] == "a note"

    def test_note_marker_names_the_agent_so_two_agents_both_land(self, monkeypatch):
        """: one post addressed to several agents gets one note per
        agent; the same agent's retry keeps the same marker (idempotent)."""
        calls = self._fake_run(monkeypatch, stdout='{"ok": true, "changed": true}')
        board_triage._real_note_goal("g-1-1", "msg-7", "a", agent="alpha")
        board_triage._real_note_goal("g-1-1", "msg-7", "b", agent="bravo")
        board_triage._real_note_goal("g-1-1", "msg-7", "a again", agent="alpha")
        markers = [c[0][-2] for c in calls]
        assert markers == ["board-msg-7-alpha", "board-msg-7-bravo",
                           "board-msg-7-alpha"]

    def test_note_goal_reports_changed_false_as_not_landed(self, monkeypatch):
        """: goal-field-append answers rc 0 with changed false when the
        marker is already present; the caller must be told nothing was written."""
        self._fake_run(monkeypatch, stdout='{"ok": true, "changed": false, '
                       '"reason": "idempotent: marker already present"}')
        assert board_triage._real_note_goal("g-1-1", "msg-7", "t", agent="a") is False
        self._fake_run(monkeypatch, stdout='{"ok": true, "changed": true}')
        assert board_triage._real_note_goal("g-1-1", "msg-7", "t", agent="a") is True
        self._fake_run(monkeypatch, stdout="not json")
        assert board_triage._real_note_goal("g-1-1", "msg-7", "t", agent="a") is True

    def test_dispose_says_nothing_written_when_the_note_did_not_land(self):
        """: no 'noted <goal>' line behind a changed-false answer; the
        line names the marker. A landed note (or a seam that says nothing) still
        reads 'noted'."""
        post = _make_post("msg-21", "bravo", ptype="request")
        io = IORecorder()
        io.note_goal = lambda goal_id, msg_id, text: False
        res = board_triage.dispose(post, {"disposition": "DO_NOW"}, io.as_dict(),
                                   note_goal="g-1", note_text="x", agent="alpha")
        assert not any(a.startswith("noted") for a in res["actions"])
        assert ("note already present on g-1 (marker board-msg-21-alpha), "
                "nothing written") in res["actions"]
        io2 = IORecorder()
        res2 = board_triage.dispose(post, {"disposition": "DO_NOW"}, io2.as_dict(),
                                    note_goal="g-1", note_text="x", agent="alpha")
        assert "noted g-1" in res2["actions"]

    def test_covers_branch_also_reports_a_dropped_note(self):
        post = _make_post("msg-22", "bravo", ptype="request")
        io = IORecorder()
        io.note_goal = lambda goal_id, msg_id, text: False
        res = board_triage.dispose(post, {"disposition": "GOAL"}, io.as_dict(),
                                   covers="g-2", agent="alpha")
        assert not any(a.startswith("noted") for a in res["actions"])
        assert any("nothing written" in a for a in res["actions"])

    def test_find_goal_matches_on_origin_signal_in_every_status(self, monkeypatch):
        """2026-12-27: the status list it passed had no `candidate`, so a second run on a
        post did not see the goal that was parked for it."""
        calls = self._fake_run(monkeypatch, stdout=json.dumps([
            {"id": "g-3-3", "origin_signal": "board_post:msg-9", "status": "candidate"}]))
        assert board_triage._real_find_goal("board_post:msg-9") == "g-3-3"
        assert calls[0][0][2:] == ["--goal-field", "origin_signal", "board_post:msg-9", "--full"]
        self._fake_run(monkeypatch, stdout="[]")
        assert board_triage._real_find_goal("board_post:msg-9") is None

    def test_goal_status_is_the_live_world_copys(self, monkeypatch):
        rows = [{"id": "g-3-3", "source": "world", "status": "superseded"},   # the stub a move leaves
                {"id": "g-3-3", "source": "agent", "status": "pending"},      # another goal, same id
                {"id": "g-3-3", "source": "world", "status": "candidate"}]
        calls = self._fake_run(monkeypatch, stdout=json.dumps(rows))
        assert board_triage._real_goal_status("g-3-3") == "candidate"
        assert calls[0][0][2:] == ["--goal-field", "id", "g-3-3", "--full"]
        self._fake_run(monkeypatch, stdout=json.dumps(rows[:2]))
        assert board_triage._real_goal_status("g-3-3") is None
        self._fake_run(monkeypatch, returncode=1)
        with pytest.raises(board_triage.DisposeError):
            board_triage._real_goal_status("g-3-3")

    def test_the_real_seam_has_every_callable_the_stub_has(self):
        assert set(board_triage._real_io()) == set(IORecorder().as_dict())


# ---------------------------------------------------------------------------
# (j) Gaps a fresh-eyes mutation pass found (-b): each test below
# fails against the named mutation of board_triage.py.
# ---------------------------------------------------------------------------

class FailingReplyRecorder(IORecorder):
    """Records the reply attempt, then fails it like a refused board post."""

    def post_reply(self, channel, reply_to, text):
        super().post_reply(channel, reply_to, text)
        raise board_triage.DisposeError("reply refused")


class TestPlantedBoardFailures:
    def test_failed_do_now_leaves_post_unhandled_and_budget_untouched(
            self, planted_board, budget_dir, tmp_path, monkeypatch):
        # Mutation: the failure path stops giving the claimed slot back.
        reply = tmp_path / "r.txt"
        reply.write_text("answered from the records")
        flags = ["--disposition", "DO_NOW", "--touches", "records",
                 "--reply-file", str(reply)]
        board_triage.reset_budget("zeta", "it-1")
        post = _make_post("msg-f1", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        diaries = []
        assert _run_dispose(monkeypatch, planted_board, FailingReplyRecorder(),
                            post, flags, diaries) == 1
        assert planted_board.handled_ids() == set()
        assert board_triage.budget_left("zeta") == 3   # nothing consumed
        assert diaries == []                           # no diary line either
        # The retry that succeeds consumes exactly one.
        assert _run_dispose(monkeypatch, planted_board, IORecorder(), post,
                            flags, diaries) == 0
        assert board_triage.budget_left("zeta") == 2
        assert len(diaries) == 1

    def test_peer_question_is_answered_do_now_not_forced_to_goal(
            self, planted_board, budget_dir, tmp_path, monkeypatch):
        # Mutation: every question counts as a work ask.
        reply = tmp_path / "r.txt"
        reply.write_text("answered from the records")
        board_triage.reset_budget("zeta", "it-1")
        post = _make_post("msg-pq", "agent-x@other-env", ptype="question",
                          tags=["requires_action_by:zeta"])
        rec = IORecorder()
        assert _run_dispose(
            monkeypatch, planted_board, rec, post,
            ["--disposition", "DO_NOW", "--touches", "records",
             "--reply-file", str(reply)]) == 0
        assert rec.replies[0][1] == "msg-pq"
        assert planted_board.handled_ids() == {"msg-pq"}


class TestIsWorkAsk:
    @pytest.mark.parametrize("ptype", [
        "request", "directive", "blocker", "decision-needed", "escalation",
        "review-request"])
    def test_work_ask_types_are_work_asks(self, ptype):
        assert board_triage.is_work_ask(_make_post("m", "a", ptype=ptype))

    def test_a_question_is_not_a_work_ask_even_with_a_demand_tag(self):
        post = _make_post("m", "a", ptype="question",
                          tags=["requires_action_by:zeta"])
        assert board_triage.is_work_ask(post) is False

    def test_a_status_post_is_a_work_ask_only_with_a_demand_tag(self):
        demand = _make_post("m", "a", ptype="status",
                            tags=["requires_action_by:zeta"])
        assert board_triage.is_work_ask(demand) is True
        assert board_triage.is_work_ask(_make_post("m", "a", ptype="status")) \
            is False


class TestAppendDiary:
    def test_entry_is_one_decision_line_with_the_goal_id(self, monkeypatch):
        # Mutation: the real function raises (every other test stubs it).
        calls = TestRealWrappers._fake_run(monkeypatch)
        assert board_triage._append_diary(
            "msg-9", "DO_NOW", "replied; noted", "g-1-1") is True
        cmd, kw = calls[0]
        assert "execution-diary.sh" in cmd[1] and cmd[-1] == "append"
        assert json.loads(kw["input"]) == {
            "entry_type": "decision", "goal_id": "g-1-1",
            "content": "board-disposition DO_NOW msg-9: replied; noted"}

    def test_goal_id_is_omitted_and_the_text_is_ascii(self, monkeypatch):
        calls = TestRealWrappers._fake_run(monkeypatch)
        board_triage._append_diary(
            "msg-9", "NOTED_NOT_FILING", "café  spaced\nout")
        entry = json.loads(calls[0][1]["input"])
        assert "goal_id" not in entry
        assert entry["content"] == \
            "board-disposition NOTED_NOT_FILING msg-9: caf? spaced out"

    def test_a_failing_append_warns_on_stderr_and_returns_false(
            self, monkeypatch, capsys):
        TestRealWrappers._fake_run(monkeypatch, returncode=1)
        assert board_triage._append_diary("msg-9", "DO_NOW") is False
        assert "execution-diary append failed (rc=1)" in capsys.readouterr().err

    @pytest.mark.parametrize("exc", [
        subprocess.TimeoutExpired("diary append", 30), FileNotFoundError("sh")],
        ids=["timeout", "spawn-error"])
    def test_a_timeout_or_spawn_error_warns_and_returns_false(
            self, monkeypatch, capsys, exc):
        # Mutation: the handler stops catching them.  The disposition has landed
        # by now, so a raise would report a finished DO NOW as failed.
        def boom(cmd, **kw):
            raise exc
        monkeypatch.setattr("subprocess.run", boom)
        assert board_triage._append_diary("msg-9", "DO_NOW") is False
        err = capsys.readouterr().err
        assert "execution-diary append failed ({})".format(
            type(exc).__name__) in err
        assert "already landed" in err

    def test_the_append_is_bounded_by_a_timeout(self, monkeypatch):
        # Mutation: no timeout, so a hung diary daemon hangs the disposition.
        calls = TestRealWrappers._fake_run(monkeypatch)
        board_triage._append_diary("msg-9", "DO_NOW")
        assert calls[0][1]["timeout"] > 0


# ---------------------------------------------------------------------------
# (k) Defects the same fresh-eyes pass found in the engine itself
# ---------------------------------------------------------------------------

class TestBudgetBump:
    def test_concurrent_bumps_are_all_counted(self, budget_dir):
        # Mutation: bump_budget reads outside the lock (a lost update).
        import threading
        board_triage.reset_budget("zeta", "it-1")
        workers, each = 6, 4
        gate = threading.Barrier(workers)
        errors = []

        def work():
            try:
                gate.wait()
                for _ in range(each):
                    board_triage.bump_budget("zeta")
            except Exception as exc:  # reported by the assert below
                errors.append(repr(exc))

        threads = [threading.Thread(target=work) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        assert board_triage.read_budget("zeta")["do_now_used"] == workers * each

    def test_a_stale_budget_restarts_at_one(self, budget_dir):
        old = (datetime.now() - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
        board_triage.write_budget(
            "zeta", {"iteration_id": "old", "do_now_used": 3, "updated": old})
        assert board_triage.bump_budget("zeta") == 1

    def test_a_corrupt_budget_file_fails_open(self, budget_dir):
        budget_dir.write_text("{not json")
        assert board_triage.bump_budget("zeta") == 1
        assert json.loads(budget_dir.read_text())["do_now_used"] == 1

    def test_concurrent_claims_admit_exactly_the_limit(self, budget_dir):
        # Mutation: the limit check leaves the lock, or the claim has no limit.
        import threading
        board_triage.reset_budget("zeta", "it-1")
        workers, limit = 6, 3
        gate = threading.Barrier(workers)
        got, errors = [], []

        def work():
            try:
                gate.wait()
                got.append(board_triage.bump_budget("zeta", limit=limit))
            except Exception as exc:  # reported by the assert below
                errors.append(repr(exc))

        threads = [threading.Thread(target=work) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        assert sorted(g for g in got if g is not None) == [1, 2, 3]
        assert got.count(None) == workers - limit
        assert board_triage.read_budget("zeta")["do_now_used"] == limit

    def test_a_claim_at_the_limit_is_refused_and_changes_nothing(
            self, budget_dir):
        # Mutation: the refused claim still increments before it checks.
        board_triage.reset_budget("zeta", "it-1")
        for _ in range(3):
            board_triage.bump_budget("zeta", limit=3)
        before = budget_dir.read_text()
        assert board_triage.bump_budget("zeta", limit=3) is None
        assert budget_dir.read_text() == before

    def test_release_gives_a_slot_back_and_stops_at_zero(self, budget_dir):
        # Mutation: the floor is removed, so a spare release goes negative.
        board_triage.reset_budget("zeta", "it-1")
        board_triage.bump_budget("zeta")
        board_triage.bump_budget("zeta")
        board_triage.release_budget("zeta")
        assert board_triage.read_budget("zeta")["do_now_used"] == 1
        board_triage.release_budget("zeta")
        board_triage.release_budget("zeta")
        assert board_triage.read_budget("zeta")["do_now_used"] == 0

    def test_release_on_a_corrupt_file_does_not_raise(self, budget_dir):
        budget_dir.write_text("{not json")
        board_triage.release_budget("zeta")    # it already reads as an empty budget
        assert board_triage.budget_left("zeta") == board_triage.DO_NOW_BUDGET


class TestDisposeRefusesUnreadableInput:
    """A bad file flag is a refusal (exit 2) before any effect, not a traceback."""

    @pytest.mark.parametrize("flags", [
        ["--disposition", "DO_NOW", "--touches", "records",
         "--reply-file", "MISSING"],
        ["--disposition", "DO_NOW", "--touches", "records",
         "--note-goal", "g-9-9", "--note-file", "MISSING"],
        ["--disposition", "GOAL", "--covers", "g-9-9",
         "--reply-file", "MISSING"],
        ["--disposition", "GOAL", "--covers", "g-9-9",
         "--note-file", "MISSING"],
        ["--disposition", "GOAL", "--file-goal", "MISSING"],
        ["--disposition", "GOAL", "--file-goal", "BADJSON"],
        ["--disposition", "GOAL", "--title", "t", "--aspiration", "asp-1",
         "--description-file", "MISSING"],
    ])
    def test_unreadable_file_flag_is_refused_with_no_effect(
            self, planted_board, budget_dir, tmp_path, monkeypatch, capsys,
            flags):
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        subst = {"MISSING": str(tmp_path / "missing.txt"), "BADJSON": str(bad)}
        flags = [subst.get(f, f) for f in flags]
        board_triage.reset_budget("zeta", "it-1")
        post = _make_post("msg-bf", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        rec = IORecorder()
        assert _run_dispose(monkeypatch, planted_board, rec, post, flags) == 2
        assert "cannot read" in capsys.readouterr().err
        assert rec.events == []
        assert planted_board.handled_ids() == set()
        assert board_triage.budget_left("zeta") == 3


class TestSkillMirror:
    """The Phase 2.07 BOARD TRIAGE block in aspirations-select copies the
    engine's dispositions, touches words and budget.  A copy drifts silently
    (guard-426), so pin it here; and pin the claim that only the main loop
    reaches the block (guard-387).  g-115-12248-c."""

    ROOT = CORE_SCRIPTS.parent.parent

    @classmethod
    def _block(cls):
        text = (cls.ROOT / ".claude/skills/aspirations-select/SKILL.md"
                ).read_text(encoding="utf-8")
        start = text.index("# ── BOARD TRIAGE")
        return text[start:text.index("# Insight trigger scan", start)]

    def test_block_lists_exactly_the_engine_dispositions(self, capsys):
        with pytest.raises(SystemExit):
            board_triage._build_parser().parse_args(["dispose", "--help"])
        engine = set(re.search(r"\{([A-Z_,]+)\}",
                               capsys.readouterr().out).group(1).split(","))
        assert "FYI" in engine, "positive control: --help parse found nothing"
        listed = set(re.findall(r"^\s*#\s+([A-Z][A-Z_]+)\s{2,}",
                                self._block(), re.M))
        assert listed == engine

    def test_touches_words_match_the_engine(self):
        listed = re.search(r"--touches <([a-z,\-]+)>",
                           self._block()).group(1).split(",")
        assert set(listed) == (set(board_triage.NEVER_DO_NOW_TOUCHES)
                               | {board_triage.TOUCHES_RECORDS})

    def test_budget_matches_the_engine(self):
        said = int(re.search(r"At most (\d+) per iteration",
                             self._block()).group(1))
        assert said == board_triage.DO_NOW_BUDGET

    def test_the_aging_lane_row_names_commands_the_engine_has(self, capsys):
        # -d: a finding sends a model to the lane's tier-table row, and the
        # row names the command to run. It must name a subcommand that parses, or the
        # row sends a model to a dead command.
        with pytest.raises(SystemExit):
            board_triage._build_parser().parse_args(["take", "--help"])
        assert "--msg-id" in capsys.readouterr().out
        text = (self.ROOT / ".claude/skills/aspirations-precheck/SKILL.md"
                ).read_text(encoding="utf-8")
        row = next(line for line in text.splitlines()
                   if line.startswith("| 0.5b.2c |"))
        assert "board-triage.sh scan" in row
        assert "board-triage.sh take --msg-id" in row

    def test_a_worker_body_never_reaches_the_block(self):
        worker = (self.ROOT / ".claude/skills/worker-loop/SKILL.md"
                  ).read_text(encoding="utf-8")
        assert "aspirations-select" not in worker
        assert "board-triage" not in worker


class TestScanLimit:
    """scan lists at most --limit posts, urgent ones first and then oldest
    first, and says how many wait: the first scan on a box meets the whole
    backlog window, and the skill text disposes every post listed with one bash
    call each.  g-115-12248-c."""

    @staticmethod
    def _scan(monkeypatch, capsys, n_posts, flags, as_json=True, posts=None):
        if posts is None:
            posts = [_make_post("msg-s%02d" % i, "bravo", ptype="request",
                                tags=["requires_action_by:zeta"])
                     for i in range(n_posts)]
        monkeypatch.setattr(board_triage, "_board_read",
                            lambda channel, since, unhandled_only=False: posts)
        monkeypatch.setattr(board_triage, "_get_local_roster",
                            lambda: {"alpha", "bravo", "zeta"})
        monkeypatch.setattr(board_triage, "_get_environment_id",
                            lambda: "local-env")
        argv = ["scan"] + (["--json"] if as_json else []) + flags
        board_triage._cmd_scan(board_triage._build_parser().parse_args(argv),
                               "zeta")
        cap = capsys.readouterr()
        return (json.loads(cap.out) if as_json else cap.out), cap.err

    def test_default_lists_the_oldest_ten_and_says_how_many_wait(
            self, monkeypatch, capsys):
        out, err = self._scan(monkeypatch, capsys, 25, [])
        assert [p["id"] for p in out] == ["msg-s%02d" % i for i in range(10)]
        assert "10 of 25" in err

    def test_an_explicit_limit_is_honored(self, monkeypatch, capsys):
        out, err = self._scan(monkeypatch, capsys, 25, ["--limit", "3"])
        assert [p["id"] for p in out] == ["msg-s00", "msg-s01", "msg-s02"]
        assert "3 of 25" in err

    def test_limit_zero_lists_everything_silently(self, monkeypatch, capsys):
        out, err = self._scan(monkeypatch, capsys, 25, ["--limit", "0"])
        assert len(out) == 25
        assert err == ""

    def test_a_scan_under_the_cap_prints_no_note(self, monkeypatch, capsys):
        out, err = self._scan(monkeypatch, capsys, 4, [])
        assert len(out) == 4
        assert err == ""

    def test_the_text_header_reports_the_total_not_the_page(
            self, monkeypatch, capsys, budget_dir):
        out, err = self._scan(monkeypatch, capsys, 25, [], as_json=False)
        assert out.startswith("25 unhandled addressed post(s)")
        assert out.count("  msg-s") == 10

    @staticmethod
    def _post(msg_id, ts, tags=None, text="@zeta hello"):
        p = _make_post(msg_id, "omni", text=text, tags=tags)
        p["timestamp"] = ts
        return p

    @staticmethod
    def _stamp(days, suffix=""):
        """An ISO time *days* from now (negative: past) for an expires tag.  A
        fixed date would turn from open to lapsed on its own one day."""
        return (datetime.now() + timedelta(days=days)).strftime(
            "%Y-%m-%dT%H:%M:%S") + suffix

    def test_the_newest_urgent_post_is_listed_before_older_acknowledgements(
            self, monkeypatch, capsys):
        # The live shape (79 posts, 2026-10-16): oldest-first listing put the
        # newest urgent post at position 76, on the eighth scan.
        posts = [self._post("msg-ack%02d" % i, "2026-10-13T%02d:00:00" % i)
                 for i in range(24)]
        posts.append(self._post("msg-demand", "2026-10-15T21:06:00",
                                tags=["requires_action_by:zeta"]))
        everything, _ = self._scan(monkeypatch, capsys, 0, ["--limit", "0"],
                                   posts=posts)
        assert len(everything) == 25          # the fixture posts are addressed
        out, err = self._scan(monkeypatch, capsys, 0, [], posts=posts)
        assert [p["id"] for p in out] == (
            ["msg-demand"] + ["msg-ack%02d" % i for i in range(9)])
        assert "are urgent" not in err        # the only urgent post is listed

    def test_urgency_comes_first_then_the_timestamp_not_the_board_order(
            self, monkeypatch, capsys):
        urgent = ["requires_action_by:zeta"]
        posts = [self._post("msg-ack-new", "2026-10-15T22:00:00"),
                 self._post("msg-demand-new", "2026-10-15T21:00:00", urgent),
                 self._post("msg-ack-old", "2026-10-13T01:00:00"),
                 self._post("msg-expiring", "2026-10-14T01:00:00",
                            ["expires:" + self._stamp(30)]),
                 # names ANOTHER agent and only cc's zeta: not urgent for zeta
                 self._post("msg-cc-only", "2026-10-12T00:00:00",
                            ["requires_action_by:alpha"],
                            text="@alpha (cc @zeta) please go"),
                 self._post("msg-demand-old", "2026-10-13T05:00:00", urgent)]
        out, _ = self._scan(monkeypatch, capsys, 0, ["--limit", "0"],
                            posts=posts)
        assert [p["id"] for p in out] == [
            "msg-demand-old", "msg-expiring", "msg-demand-new",
            "msg-cc-only", "msg-ack-old", "msg-ack-new"]

    def test_the_note_counts_the_urgent_posts_that_still_wait(
            self, monkeypatch, capsys):
        out, err = self._scan(monkeypatch, capsys, 12, [])
        assert len(out) == 10
        assert "2 of them are urgent" in err

    def test_the_note_is_silent_on_urgency_when_every_urgent_post_is_listed(
            self, monkeypatch, capsys):
        posts = [self._post("msg-d%d" % i, "2026-10-15T0%d:00:00" % i,
                            ["requires_action_by:zeta"]) for i in range(3)]
        posts += [self._post("msg-ack%02d" % i, "2026-10-13T%02d:00:00" % i)
                  for i in range(22)]
        out, err = self._scan(monkeypatch, capsys, 0, [], posts=posts)
        assert [p["id"] for p in out[:3]] == ["msg-d0", "msg-d1", "msg-d2"]
        assert "10 of 25" in err
        assert "are urgent" not in err

    def test_a_lapsed_expires_tag_does_not_outrank_a_live_ask(
            self, monkeypatch, capsys):
        # Mutation: _is_urgent stops asking whether the deadline has passed.
        lapsed = ["expires:" + self._stamp(-2)]
        posts = [self._post("msg-lapsed%d" % i, "2026-10-13T0%d:00:00" % i,
                            lapsed) for i in range(6)]
        posts += [self._post("msg-live%d" % i, "2026-10-15T1%d:00:00" % i,
                             ["requires_action_by:zeta"]) for i in range(6)]
        out, err = self._scan(monkeypatch, capsys, 0, ["--limit", "10"],
                              posts=posts)
        assert [p["id"] for p in out] == (
            ["msg-live%d" % i for i in range(6)]
            + ["msg-lapsed%d" % i for i in range(4)])
        assert "are urgent" not in err        # only lapsed posts were left out

    def test_an_open_or_unreadable_expires_tag_stays_urgent(
            self, monkeypatch, capsys):
        # Mutation: _deadline_open answers False for what it cannot prove open.
        posts = [self._post("msg-ack", "2026-10-13T00:00:00"),
                 self._post("msg-open", "2026-10-14T00:00:00",
                            ["expires:" + self._stamp(30)]),
                 self._post("msg-open-z", "2026-10-14T01:00:00",
                            ["expires:" + self._stamp(30, "Z")]),
                 self._post("msg-garbled", "2026-10-14T02:00:00",
                            ["expires:soon"])]
        out, err = self._scan(monkeypatch, capsys, 0, ["--limit", "3"],
                              posts=posts)
        assert [p["id"] for p in out] == [
            "msg-open", "msg-open-z", "msg-garbled"]
        assert "are urgent" not in err        # the ack is the one left waiting

    def test_a_lapsed_zone_suffixed_expires_tag_is_not_urgent(
            self, monkeypatch, capsys):
        # Mutation: the tz-aware branch of _deadline_open compares nothing.
        posts = [self._post("msg-lapsed-z", "2026-10-13T00:00:00",
                            ["expires:" + self._stamp(-2, "Z")]),
                 self._post("msg-ack", "2026-10-14T00:00:00"),
                 self._post("msg-live", "2026-10-15T00:00:00",
                            ["requires_action_by:zeta"])]
        out, _ = self._scan(monkeypatch, capsys, 0, ["--limit", "0"],
                            posts=posts)
        assert [p["id"] for p in out] == [
            "msg-live", "msg-lapsed-z", "msg-ack"]


# ---------------------------------------------------------------------------
# (l) Defects the -c fresh-eyes pass found in the engine
# ---------------------------------------------------------------------------

class TestDoNowClaim:
    """DO_NOW claims its budget slot before the action and gives it back when the
    action fails, so overlapping calls cannot overspend the iteration."""

    @staticmethod
    def _flags(tmp_path):
        reply = tmp_path / "r.txt"
        reply.write_text("answered from the records")
        return ["--disposition", "DO_NOW", "--touches", "records",
                "--reply-file", str(reply)]

    def test_two_calls_that_both_saw_one_slot_left_spend_it_once(
            self, planted_board, budget_dir, tmp_path, monkeypatch):
        # Mutation: the claim carries no limit (or moves after the action), so
        # both calls spend the one slot the verdict showed them.
        import threading
        flags = self._flags(tmp_path)
        board_triage.write_budget("zeta", {
            "iteration_id": "it-1", "do_now_used": 2,
            "updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")})
        posts = {m: _make_post(m, "bravo", ptype="request",
                               tags=["requires_action_by:zeta"])
                 for m in ("msg-r1", "msg-r2")}
        rec, diaries = IORecorder(), []
        io = rec.as_dict()
        io["mark_handled"] = planted_board.mark_handled
        monkeypatch.setattr(board_triage, "_read_post_by_id",
                            lambda channel, msg_id, since: posts[msg_id])
        monkeypatch.setattr(board_triage, "_real_io", lambda agent=None: io)
        monkeypatch.setattr(board_triage, "_get_local_roster",
                            lambda: {"alpha", "bravo", "zeta"})
        monkeypatch.setattr(board_triage, "_get_environment_id",
                            lambda: "local-env")
        monkeypatch.setattr(board_triage, "_append_diary",
                            lambda *a, **k: diaries.append(a) or True)
        # Hold each call at the verdict until BOTH have read "one slot left".
        both_read = threading.Barrier(2, timeout=20)
        real_left = board_triage.budget_left

        def left_once_both_have_read(agent):
            seen = real_left(agent)
            both_read.wait()
            return seen
        monkeypatch.setattr(board_triage, "budget_left",
                            left_once_both_have_read)
        codes, errors = {}, []

        def call(msg_id):
            args = board_triage._build_parser().parse_args(
                ["dispose", "--msg-id", msg_id] + flags)
            try:
                board_triage._cmd_dispose(args, "zeta")
                codes[msg_id] = 0
            except SystemExit as exc:
                codes[msg_id] = exc.code
            except BaseException as exc:  # reported by the assert below
                errors.append(repr(exc))

        threads = [threading.Thread(target=call, args=(m,)) for m in posts]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        assert sorted(codes.values()) == [0, 3]       # one admitted, one refused
        assert len(rec.replies) == 1                  # the loser did nothing
        assert len(planted_board.handled_ids()) == 1
        assert len(diaries) == 1
        assert board_triage.read_budget("zeta")["do_now_used"] == 3

    def test_an_unexpected_error_in_the_action_gives_the_slot_back(
            self, planted_board, budget_dir, tmp_path, monkeypatch):
        # Mutation: only the listed failure types give the slot back.
        class ExplodingReplyRecorder(IORecorder):
            def post_reply(self, channel, reply_to, text):
                raise RuntimeError("boom")

        board_triage.reset_budget("zeta", "it-1")
        post = _make_post("msg-x1", "bravo", ptype="request",
                          tags=["requires_action_by:zeta"])
        diaries = []
        with pytest.raises(RuntimeError, match="boom"):
            _run_dispose(monkeypatch, planted_board, ExplodingReplyRecorder(),
                         post, self._flags(tmp_path), diaries)
        assert board_triage.budget_left("zeta") == 3
        assert planted_board.handled_ids() == set()
        assert diaries == []


class TestBoardRead:
    """_board_read turns board-read.sh --json output (one JSON post per line)
    into posts, and refuses a shape it cannot read instead of returning an
    empty board."""

    @staticmethod
    def _read(monkeypatch, stdout, returncode=0):
        TestRealWrappers._fake_run(monkeypatch, stdout=stdout,
                                   returncode=returncode)
        return board_triage._board_read("coordination", 72, True)

    def test_one_json_post_per_line_is_read(self, monkeypatch, capsys):
        posts = self._read(monkeypatch, '{"id": "a"}\n\n{"id": "b"}\n')
        assert [p["id"] for p in posts] == ["a", "b"]
        assert capsys.readouterr().err == ""

    def test_an_empty_window_is_an_empty_list(self, monkeypatch, capsys):
        assert self._read(monkeypatch, "") == []
        assert capsys.readouterr().err == ""

    def test_a_failed_read_raises_with_the_exit_code(self, monkeypatch):
        with pytest.raises(board_triage.DisposeError, match=r"rc=2"):
            self._read(monkeypatch, "", returncode=2)

    def test_stray_lines_beside_posts_are_skipped_and_counted(
            self, monkeypatch, capsys):
        # Mutation: the skipped lines are never reported.
        posts = self._read(
            monkeypatch, 'NOTE: daemon restarted\n{"id": "a"}\n[1]\n')
        assert [p["id"] for p in posts] == ["a"]
        assert "printed 2 line(s) that are not one JSON post each" \
            in capsys.readouterr().err

    @pytest.mark.parametrize("stdout", [
        json.dumps([{"id": "a"}, {"id": "b"}], indent=2),
        json.dumps([{"id": "a"}, {"id": "b"}]),
    ], ids=["pretty-array", "one-line-array"])
    def test_a_shape_that_yields_no_post_is_refused_not_read_as_empty(
            self, monkeypatch, stdout):
        # Mutation: zero posts beside non-empty output returns [] (a silent zero).
        with pytest.raises(board_triage.DisposeError, match="shape"):
            self._read(monkeypatch, stdout)


# ---------------------------------------------------------------------------
#  -- HANDLED receipts are queued by dispose and written once by flush
# ---------------------------------------------------------------------------

class TestHandledReceiptQueue:

    @pytest.fixture
    def spool(self, tmp_path, monkeypatch):
        path = tmp_path / "state" / "board-triage-handled-spool.jsonl"
        monkeypatch.setattr(board_triage, "_spool_path", lambda agent: path)
        return path

    @staticmethod
    def _queue(ids, channel="coordination"):
        mark = board_triage._spool_mark_handled("zeta")
        for i in ids:
            mark(channel, i)

    def test_dispose_queues_and_does_not_write(self, spool, monkeypatch):
        writes = []
        monkeypatch.setattr(board_triage, "_real_mark_handled",
                            lambda *a: writes.append(a))
        io_ = board_triage._real_io("zeta")
        io_["mark_handled"]("coordination", "msg-1")
        assert writes == []
        assert [json.loads(l)["msg_id"] for l in spool.read_text().splitlines()] == ["msg-1"]

    def test_flush_is_one_call_per_channel_and_empties_the_queue(self, spool):
        self._queue(["msg-1", "msg-2", "msg-1"])
        self._queue(["msg-9"], channel="findings")
        calls = []
        out = board_triage.flush_handled("zeta", mark=lambda ch, ids: calls.append((ch, ids)))
        assert calls == [("coordination", ["msg-1", "msg-2"]), ("findings", ["msg-9"])]
        assert out["failed"] == [] and sum(len(v) for v in out["flushed"].values()) == 3
        assert spool.read_text().strip() == ""

    def test_a_failed_channel_stays_queued_and_a_retry_writes_it(self, spool):
        self._queue(["msg-1"])
        self._queue(["msg-9"], channel="findings")

        def boom(ch, ids):
            if ch == "findings":
                raise OSError("store unreachable")
        out = board_triage.flush_handled("zeta", mark=boom)
        assert list(out["flushed"]) == ["coordination"] and len(out["failed"]) == 1
        assert [json.loads(l)["msg_id"] for l in spool.read_text().splitlines()] == ["msg-9"]
        calls = []
        board_triage.flush_handled("zeta", mark=lambda ch, ids: calls.append((ch, ids)))
        assert calls == [("findings", ["msg-9"])] and spool.read_text().strip() == ""

    def test_flush_with_no_queue_is_a_noop(self, spool):
        assert board_triage.flush_handled("zeta", mark=lambda *a: 1 / 0) == {
            "flushed": {}, "failed": []}

    def test_scan_flushes_before_it_reads(self, monkeypatch):
        order = []
        monkeypatch.setattr(board_triage, "flush_handled",
                            lambda agent: order.append("flush") or {"flushed": {}, "failed": []})
        monkeypatch.setattr(board_triage, "_board_read",
                            lambda *a, **k: order.append("read") or [])
        args = board_triage._build_parser().parse_args(["scan", "--json"])
        monkeypatch.setattr(board_triage, "_get_local_roster", lambda: set())
        monkeypatch.setattr(board_triage, "_get_environment_id", lambda: "local-env")
        board_triage._cmd_scan(args, "zeta")
        assert order[:2] == ["flush", "read"]

    def test_select_skips_the_flush_only_when_the_scan_left_nothing(self, spool, monkeypatch,
                                                                    capsys):
        # select Phase 2.07 flushes after a dispose, or when the scan exited non-zero, went
        # unread or printed the quoted words. Pin the words to scan's own lines (both of
        # them), and show that a scan that printed neither left nothing for flush to write.
        line = next(ln for ln in (TestSkillMirror.ROOT / ".claude/skills/aspirations-select"
                                  / "SKILL.md").read_text(encoding="utf-8").splitlines()
                    if "board-triage.sh flush" in ln)
        assert line.startswith("IF a dispose ran") and "exited ≠ 0" in line and "unread" in line
        said = re.search(r'printed "([^"]+)"', line).group(1)
        monkeypatch.setattr(board_triage, "_board_read", lambda *a, **k: [])
        monkeypatch.setattr(board_triage, "_get_local_roster", lambda: set())
        monkeypatch.setattr(board_triage, "_get_environment_id", lambda: "local-env")
        args = board_triage._build_parser().parse_args(["scan", "--json"])
        written = []
        monkeypatch.setattr(board_triage, "_real_mark_handled", lambda *a: written.append(a))
        self._queue(["msg-1"])
        board_triage._cmd_scan(args, "zeta")
        assert written == [("coordination", "msg-1")] and said not in capsys.readouterr().err
        assert board_triage.flush_handled("zeta", mark=lambda *a: 1 / 0) == {
            "flushed": {}, "failed": []}
        # The scan's flush could not write a row (a failed channel, then a raise): it says so.
        self._queue(["msg-2"])
        monkeypatch.setattr(board_triage, "_real_mark_handled", lambda *a: 1 / 0)
        board_triage._cmd_scan(args, "zeta")
        assert said in capsys.readouterr().err
        monkeypatch.setattr(board_triage, "flush_handled", lambda agent: 1 / 0)
        board_triage._cmd_scan(args, "zeta")
        assert said in capsys.readouterr().err
        assert [json.loads(r)["msg_id"] for r in spool.read_text().splitlines()] == ["msg-2"]

    def test_mark_read_cli_writes_a_batch_as_one_append(self, tmp_path, monkeypatch):
        import board
        import _fileops
        monkeypatch.setattr(board, "reads_sidecar_path",
                            lambda ch: tmp_path / (ch + "-reads.jsonl"))
        real = _fileops.locked_append_jsonl_many
        seen = []
        monkeypatch.setattr(_fileops, "locked_append_jsonl_many",
                            lambda path, items: seen.append(len(list(items))) or real(path, items))
        monkeypatch.setattr(_fileops, "locked_append_jsonl",
                            lambda *a: pytest.fail("a per-row append was used"))
        assert board._append_receipts("coordination", "zeta", "sid-1",
                                      ["msg-1", "msg-2", "msg-3"], "handled") == 3
        assert seen == [3]
        rows = [json.loads(l) for l in (tmp_path / "coordination-reads.jsonl").read_text().splitlines()]
        assert [r["msg_id"] for r in rows] == ["msg-1", "msg-2", "msg-3"]
        assert all(r["kind"] == "handled" for r in rows)


# ---------------------------------------------------------------------------
#  outcome 2 -- receipt-after-action across the queue
# ---------------------------------------------------------------------------

class TestReceiptAfterActionAcrossTheQueue:
    """dispose does the action first and queues the HANDLED receipt last, and scan
    writes the queue before it reads, so a crash re-presents the post or leaves its
    receipt queued, and never drops the post or stacks a second receipt.

    Driven through the real receipt writer and reader (board._append_receipts,
    board._load_read_msg_ids) over one tmp ledger and through scan itself, with the
    unhandled read emulated as the daemon does it: every post the reader holds no
    HANDLED receipt for. A crash is an exception raised at the seam, which leaves the
    files as a killed process would.
    """

    POST = "msg-20261127-080000-bravo-1"

    @pytest.fixture
    def triage_pass(self, tmp_path, monkeypatch, capsys):
        import board
        from types import SimpleNamespace

        ledger = tmp_path / "coordination-reads.jsonl"
        spool = tmp_path / "state" / "board-triage-handled-spool.jsonl"
        post = _make_post(self.POST, "bravo", text="please look",
                          tags=["requires_action_by:zeta"])
        monkeypatch.setattr(board, "reads_sidecar_path", lambda ch: ledger)
        monkeypatch.setattr(board_triage, "_spool_path", lambda agent: spool)
        # flush's default writer is the mark-read CLI: call the writer the CLI calls
        monkeypatch.setattr(
            board_triage, "_real_mark_handled",
            lambda ch, ids: board._append_receipts(
                ch, "zeta", "sid-1", ids.split(","), "handled"))
        monkeypatch.setattr(
            board_triage, "_board_read",
            lambda ch, since, unhandled_only=False: [
                p for p in [post]
                if p["id"] not in board._load_read_msg_ids(ch, "zeta", "handled")])
        monkeypatch.setattr(board_triage, "_get_local_roster",
                            lambda: {"alpha", "bravo", "zeta"})
        monkeypatch.setattr(board_triage, "_get_environment_id", lambda: "local-env")
        acted = []

        def scan():
            board_triage._cmd_scan(
                board_triage._build_parser().parse_args(["scan", "--json"]), "zeta")
            return [p["id"] for p in json.loads(capsys.readouterr().out)]

        def dispose(**seams):
            io_ = {"post_reply": lambda ch, mid, text: acted.append(mid),
                   "mark_handled": board_triage._spool_mark_handled("zeta")}
            io_.update(seams)
            return board_triage.dispose(post, {"disposition": "DO_NOW"}, io_,
                                        reply_text="done")

        def queued():
            if not spool.exists():
                return []
            return [json.loads(l)["msg_id"] for l in spool.read_text().splitlines()
                    if l.strip()]

        return SimpleNamespace(
            acted=acted, scan=scan, dispose=dispose, queued=queued,
            receipts=lambda: sorted(
                board._load_read_msg_ids("coordination", "zeta", "handled")),
            rows=lambda: len(ledger.read_text().splitlines()) if ledger.exists() else 0)

    def test_a_failed_action_queues_no_receipt_and_the_post_stays_unhandled(
            self, triage_pass):
        t = triage_pass

        def refused(*a):
            raise OSError("board unreachable")
        with pytest.raises(OSError):
            t.dispose(post_reply=refused)
        assert t.queued() == [] and t.receipts() == []
        assert t.scan() == [self.POST]

    def test_a_crash_between_the_action_and_the_queue_write_re_presents_the_post(
            self, triage_pass, monkeypatch):
        import _fileops
        t = triage_pass

        def killed(*a, **k):
            raise OSError("process killed before the receipt was queued")
        with monkeypatch.context() as m:
            m.setattr(_fileops, "locked_append_jsonl", killed)
            with pytest.raises(OSError):
                t.dispose()
        assert t.acted == [self.POST]                    # the action had landed
        assert t.queued() == [] and t.receipts() == []   # no receipt exists anywhere
        assert t.scan() == [self.POST]                   # so the post is presented again

    def test_a_crash_between_the_queue_write_and_the_flush_loses_no_receipt(
            self, triage_pass):
        t = triage_pass
        t.dispose()          # the process dies here: the receipt is queued, not written
        assert t.queued() == [self.POST] and t.receipts() == []
        assert t.scan() == []    # scan flushes before it reads: the post is not listed again
        assert t.receipts() == [self.POST] and t.queued() == []
        assert t.scan() == [] and t.rows() == 1
        assert t.acted == [self.POST]    # and the action ran once

    def test_a_failed_flush_keeps_the_receipt_queued_and_the_next_scan_writes_it_once(
            self, triage_pass, monkeypatch):
        t = triage_pass
        t.dispose()

        def unreachable(ch, ids):
            raise OSError("store unreachable")
        with monkeypatch.context() as m:
            m.setattr(board_triage, "_real_mark_handled", unreachable)
            assert t.scan() == [self.POST]      # presented again: no receipt was written
            assert t.queued() == [self.POST]    # and the receipt is not lost
        assert t.scan() == []
        assert t.receipts() == [self.POST] and t.rows() == 1 and t.queued() == []

    def test_a_crash_after_the_ledger_write_and_before_the_queue_is_cleared_writes_one_receipt(
            self, triage_pass, monkeypatch):
        import _fileops
        t = triage_pass
        t.dispose()
        real, calls = _fileops.locked_modify_jsonl, []

        def dies_clearing_the_queue(path, fn):
            calls.append(path)
            if len(calls) == 2:    # call 1 reads the queue, call 2 clears what was written
                raise OSError("process killed after the receipt reached the ledger")
            return real(path, fn)
        with monkeypatch.context() as m:
            m.setattr(_fileops, "locked_modify_jsonl", dies_clearing_the_queue)
            with pytest.raises(OSError):
                board_triage.flush_handled("zeta")
        assert t.receipts() == [self.POST] and t.queued() == [self.POST]
        board_triage.flush_handled("zeta")    # the leftover is re-sent; the writer dedupes by id
        assert t.rows() == 1 and t.queued() == []


def test_no_test_here_reaches_a_real_agent_session_dir(tmp_path):
    """: the autouse no_live_agent_state fixture keeps this file's tests
    out of the checkout's agents/<agent>/session/; this pins it."""
    from _paths import agent_state_dir
    for agent in ("alpha", "zeta"):
        for path in (board_triage._spool_path(agent), board_triage._budget_path(agent)):
            assert tmp_path in path.parents
            assert Path(agent_state_dir(agent)) not in path.parents
