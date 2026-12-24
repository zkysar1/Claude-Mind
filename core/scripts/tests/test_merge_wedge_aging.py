"""Tests for the merge-wedge escalation clock ().

The planted-post and answered-post outcomes are pinned where production reaches
them: merge_wedge_aging through the board-ask-age-check lane's real ``run()``, the
battery's real lane entry for the printed finding, and one roundtrip through the
real board and goal wrappers over an in-process daemon.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

import _paths  # noqa: E402
import board as board_mod  # noqa: E402
import board_triage  # noqa: E402
import merge_wedge_aging as mw  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lane = _load("board_ask_age_check_mw", "board-ask-age-check.py")
battery = _load("precheck_always_run_battery_mw", "precheck-always-run-battery.py")
LANE_ENTRY = next(e for e in battery.LANES if e["name"] == "board-ask-age-check")

ROSTER = ["alpha", "bravo", "zeta"]
CFG = {"unanswered_hours": 2.0, "window_hours": 168.0}
NOW = datetime(2026, 1, 10, 12, 0, 0)
TEXT = "integrate streak on box box-7, blocked on agents/a/ledger.jsonl and core/x/y.py"


@pytest.fixture(autouse=True)
def _pin(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(board_triage, "_get_local_roster", lambda: set(ROSTER))
    monkeypatch.setattr(board_triage, "_get_environment_id", lambda: "local-env")


def _post(mid, hours, *, text=TEXT, ptype="escalation", tags=("merge-wedge",),
          author="zeta", sid="sid-aaaa-1111", reply_to=None, now=NOW):
    post = {"id": mid, "author": author, "session_id": sid,
            "timestamp": (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S"),
            "type": ptype, "text": text, "tags": list(tags)}
    if reply_to:
        post["reply_to"] = reply_to
    return post


def _find(posts):
    return mw.find_wedges(posts, NOW, CFG, roster=ROSTER, environment_id="local-env")


class Store:
    """A goal store and a board poster standing in for the real wrappers."""

    def __init__(self, goals=()):
        self.goals = list(goals)
        self.filed, self.replies, self.bumped = [], [], []

    def query(self, *filters):
        if filters[0] == "--goal-field":
            return [g for g in self.goals if g.get(filters[1]) == filters[2]]
        if filters[0] == "--description-contains":
            return [g for g in self.goals if filters[1] in g.get("description", "")]
        raise AssertionError(filters)

    def file(self, wedge):
        gid = "g-900-%d" % (len(self.filed) + 1)
        body = mw.goal_body(wedge, "asp-900", ROSTER)
        self.filed.append(body)
        self.goals.append(dict(body, id=gid, status="pending", source="world"))
        return gid

    def bump(self, goal, wedge):
        self.bumped.append((goal["id"], list(wedge["pending_ids"])))

    def reply(self, mid, text):
        self.replies.append((mid, text))

    def io(self):
        return {"query": self.query, "file": self.file, "bump": self.bump,
                "reply": self.reply}


def _pass(posts, store, apply=True):
    return mw.run_pass(posts, NOW, apply, roster=ROSTER, cfg=dict(CFG), io=store.io())


class TestShapes:
    def test_what_counts_as_an_escalation(self):
        assert mw.is_escalation(_post("m1", 3))
        assert mw.is_escalation(_post("m2", 3, ptype="status", tags=("merge-wedge", "escalation")))
        assert not mw.is_escalation(_post("m3", 3, ptype="finding"))
        assert not mw.is_escalation(_post("m4", 3, tags=("other",)))
        assert mw.is_escalation(_post("m5", 3, text="MERGE-WEDGE ESCALATION (g-1-1): wedged"))

    @pytest.mark.parametrize("text", [
        "MERGE-WEDGE RESOLVED for the ledger conflict", "MERGE WEDGE RESOLVED (g-1-1)",
        "merge-wedge resolved on box-7", "MERGE-WEDGE CLEARED on this Body"])
    def test_resolution_notes(self, text):
        post = _post("m1", 3, text=text, tags=("merge-wedge", "escalation"))
        assert mw.is_resolution(post) and not mw.is_escalation(post)

    def test_box_and_paths_are_read_from_the_text(self):
        (wedge,), _ = _find([_post("m1", 3)])
        assert wedge["box"] == "box-7"
        assert wedge["paths"] == ["agents/a/ledger.jsonl", "core/x/y.py"]
        (unnamed,), _ = _find([_post("m2", 3, text="the box cannot integrate")])
        assert unnamed["box"] == "unstated"


class TestAnswered:
    def test_an_unanswered_escalation_fires_after_the_threshold(self):
        wedges, tally = _find([_post("m1", 3)])
        assert [w["oldest_id"] for w in wedges] == ["m1"] and wedges[0]["age_hours"] == 3.0
        fresh, tally = _find([_post("m1", 1)])
        assert fresh == [] and tally["fresh"] == 1

    def test_a_reply_answers_it(self):
        posts = [_post("m1", 5), _post("r1", 4, ptype="status", tags=(), author="alpha",
                                       sid="sid-other", reply_to="m1")]
        wedges, tally = _find(posts)
        assert wedges == [] and tally["answered"] == 1

    def test_a_follow_up_escalation_does_not_answer(self):
        posts = [_post("m1", 5), _post("m2", 4, reply_to="m1")]
        (wedge,), _ = _find(posts)
        assert wedge["pending_ids"] == ["m1", "m2"]
        # Another Body reporting the same wedge in reply does not answer it either.
        wedges, _ = _find([_post("m1", 5), _post("m2", 4, author="alpha", sid="sid-other",
                                                 reply_to="m1")])
        assert sorted(w["pending_ids"] for w in wedges) == [["m1"], ["m2"]]

    def test_the_posters_own_follow_up_is_not_an_answer(self):
        more = _post("f1", 4, ptype="finding", reply_to="m1")
        (wedge,), tally = _find([_post("m1", 5), more])
        assert wedge["pending_ids"] == ["m1"] and tally["answered"] == 0

    def test_a_reply_to_a_later_post_covers_the_earlier_ones(self):
        posts = [_post("m1", 9), _post("m2", 7),
                 _post("r1", 6, ptype="status", tags=(), author="alpha", sid="sid-other",
                       reply_to="m2"),
                 _post("m3", 4)]
        (wedge,), _ = _find(posts)
        assert wedge["pending_ids"] == ["m3"] and wedge["wedge_ids"] == ["m1", "m2", "m3"]

    def test_a_resolution_from_the_same_session_closes_it(self):
        note = _post("n1", 4, ptype="finding", text="merge-wedge resolved", tags=("merge-wedge",))
        assert _find([_post("m1", 5), note])[0] == []
        other = dict(note, session_id="sid-bbbb")
        assert len(_find([_post("m1", 5), other])[0]) == 1

    @pytest.mark.parametrize("text", [
        "RESOLVED: the merge-wedge above is cleared.",          # msg-20261223-093009-alpha-1314
        "WEDGE CLEARED (g-1-1): this checkout integrates again",  # msg-20261223-065058-echo-945
        "Resolved. behind=0"])
    def test_a_resolved_reply_from_the_same_session_closes_it(self, text):
        note = _post("r1", 4, ptype="status", text=text, reply_to="m1")
        assert _find([_post("m1", 5), note])[0] == []

    def test_what_a_reply_must_be_to_close_it(self):
        wedged = _post("m1", 5)
        said = "RESOLVED: the merge-wedge above is cleared."
        # Not a reply to an escalation: the bare word alone is not the resolution form.
        for note in (_post("n1", 4, ptype="status", text=said),
                     _post("n2", 4, ptype="status", text=said, reply_to="f1")):
            posts = [wedged, _post("f1", 4.5, ptype="finding", tags=()), note]
            assert [w["pending_ids"] for w in _find(posts)[0]] == [["m1"]]
        # Still an escalation, whatever it opens with: it stays pending.
        again = _post("m2", 4, text="Resolved 2 of 3 paths, still wedged", reply_to="m1")
        assert [w["pending_ids"] for w in _find([wedged, again])[0]] == [["m1", "m2"]]

    def test_window_and_peer_posts(self):
        wedges, tally = _find([_post("m1", 200), _post("m2", 5, author="zeta@other-env")])
        assert wedges == [] and tally["past_window"] == 1


class TestApply:
    def test_files_once_and_replies(self):
        posts = [_post("m1", 5), _post("m2", 3)]
        store = Store()
        out = _pass(posts, store)
        assert out["wedge_unanswered_count"] == 1 and out["wedge_filed"] == ["g-900-1"]
        assert out["failed"] == []
        body = store.filed[0]
        assert body["priority"] == "HIGH" and body["intended_agent"] == "zeta"
        assert body["origin_signal"] == "board_post:m1"
        for needle in ("box-7", "agents/a/ledger.jsonl", "m1, m2"):
            assert needle in body["description"]
        assert [mid for mid, _ in store.replies] == ["m2"] and "g-900-1" in store.replies[0][1]
        # The reply answers it on the board; even without it the goal covers it.
        answered = posts + [_post("r1", 0, ptype="status", tags=(), author="alpha",
                                  sid="sid-other", reply_to="m2")]
        assert _pass(answered, store)["wedge_unanswered_count"] == 0
        assert _pass(posts, store)["wedge_filed"] == []
        assert len(store.filed) == 1

    def test_an_unresolvable_target_still_files_the_unblock(self, monkeypatch, capsys):
        # None in sys.modules makes the resolver import raise ImportError ().
        monkeypatch.setitem(sys.modules, "_escalation_target", None)
        sent = []
        monkeypatch.setattr(board_triage, "_real_file_goal",
                            lambda body: sent.append(body) or "g-900-9")
        wedges, _ = _find([_post("m1", 5)])
        assert mw._file(wedges[0], ROSTER) == "g-900-9"
        assert sent[0]["aspiration"] == "asp-115"
        assert "escalation target not resolved" in capsys.readouterr().err

    def test_dry_run_writes_nothing(self):
        store = Store()
        out = _pass([_post("m1", 5)], store, apply=False)
        assert out["wedge_unanswered_count"] == 1
        assert store.filed == [] and store.replies == []

    def test_an_open_unblock_covers_and_is_bumped_for_new_posts(self):
        store = Store([{"id": "g-1-1", "status": "pending", "priority": "MEDIUM",
                        "origin_signal": "board_post:m1", "description": "posts m1"}])
        out = _pass([_post("m1", 5), _post("m2", 3)], store)
        assert out["wedge_unanswered_count"] == 0 and out["wedge_bumped"] == ["g-1-1"]
        assert store.bumped == [("g-1-1", ["m1", "m2"])] and store.filed == []

    def test_a_goal_that_is_no_unblock_does_not_cover(self):
        store = Store([{"id": "g-1-2", "status": "pending", "title": "Idea: tidy up",
                        "description": "evidence: m1"}])
        assert _pass([_post("m1", 5)], store)["wedge_filed"] == ["g-900-1"]

    def test_a_finished_unblock_does_not_cover_a_new_streak(self):
        done = {"id": "g-1-3", "status": "completed", "title": "Unblock: old",
                "origin_signal": "board_post:m1", "description": "posts m1"}
        store = Store([done])
        out = _pass([_post("m1", 9), _post("m2", 3)], store)
        assert out["wedge_filed"] == ["g-900-1"]
        assert store.filed[0]["origin_signal"] == "board_post:m2"
        settled = Store([done])
        assert _pass([_post("m1", 9)], settled)["wedge_filed"] == []
        assert [mid for mid, _ in settled.replies] == ["m1"]

    def test_a_failed_write_is_reported_not_raised(self):
        store = Store()
        store.reply = lambda mid, text: (_ for _ in ()).throw(RuntimeError("board down"))
        out = _pass([_post("m1", 5)], store)
        assert out["failed"] and "board down" in out["failed"][0]


def _lane_run(posts, store, apply=True, failed=None, now=NOW):
    inputs = {"posts": posts, "roster": ROSTER, "handled": {}, "claims": [],
              "lease_hours": 4.0, "failed": list(failed or [])}
    return lane.run(argparse.Namespace(apply=apply, agent="alpha"), now=now,
                    inputs=inputs, post=lambda text: (True, "posted"), wedge_io=store.io())


class TestLane:
    def test_the_lane_reports_it_to_the_battery(self):
        store = Store()
        payload = _lane_run([_post("m1", 5)], store, apply=False)
        assert "wedge_unanswered_count=1" in battery._findings_for(LANE_ENTRY, payload)
        answered = _lane_run([_post("m1", 5), _post("r1", 4, ptype="status", tags=(),
                                                    author="alpha", sid="sid-other",
                                                    reply_to="m1")], store, apply=False)
        assert battery._findings_for(LANE_ENTRY, answered) == []

    def test_a_partial_board_read_writes_nothing(self):
        store = Store()
        payload = _lane_run([_post("m1", 5)], store, failed=["receipts unreadable"])
        assert payload["wedge_unanswered_count"] == 1
        assert store.filed == [] and store.replies == []


def test_roundtrip_through_the_real_wrappers(tmp_path, monkeypatch):
    """A planted escalation in a tmp world: the real board-read, aspirations-query,
    aspirations-add-goal and board-post wrappers over an in-process daemon. The
    first run files one Unblock and replies; the second reads that reply and is
    silent."""
    from _daemon_fixture import DaemonFixture

    world = tmp_path / "world"
    (world / "board").mkdir(parents=True)
    (world / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-900", "title": "Framework upkeep", "status": "active",
        "priority": "MEDIUM", "goals": []}) + "\n", encoding="utf-8")
    now = datetime.now()
    planted = _post("msg-20260101-000000-zeta-001", 5, now=now,
                    text="MERGE-WEDGE ESCALATION: box box-7 cannot integrate, blocked on "
                         "agents/a/ledger.jsonl")
    planted["channel"] = "coordination"
    (world / "board" / "coordination.jsonl").write_text(json.dumps(planted) + "\n",
                                                         encoding="utf-8")
    # The lane reads handled receipts, and refreshes the unit-claim board cache, in this
    # process, from paths fixed at import time: the checkout's world, not the fixture's.
    # A checkout with no receipts of its own then fails both reads (), so point
    # them at the fixture world and plant one receipt there, for a post other than the
    # escalation.
    (world / "board" / "coordination-reads.jsonl").write_text(
        json.dumps({"msg_id": "msg-20251231-000000-alpha-000", "reader_agent": "alpha",
                    "kind": "handled",
                    "read_at": now.strftime("%Y-%m-%dT%H:%M:%S")}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(board_mod, "BOARD_DIR", world / "board")
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(mw, "_aspiration", lambda: "asp-900")

    with DaemonFixture(world, agent="alpha"):
        first = lane.run(argparse.Namespace(apply=True, agent="alpha"))
        second = lane.run(argparse.Namespace(apply=True, agent="alpha"))
        goals = mw._query("--goal-field", "origin_signal",
                          "board_post:msg-20260101-000000-zeta-001")
    assert first["failed"] == [] and len(first["wedge_filed"]) == 1, first
    assert second["wedge_unanswered_count"] == 0 and second["wedge_filed"] == [], second
    assert second["wedge_tally"]["answered"] == 1
    assert [g["id"] for g in goals] == first["wedge_filed"]
    assert goals[0]["priority"] == "HIGH" and goals[0]["intended_agent"] == "zeta"
