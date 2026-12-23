""": a worker's `role` release names the act it rests on, or it is recorded as `other`.

A role release hides a goal from every worker for 24 h and then reserves it for the reducer. Over
2026-12-08..22 53 of 146 rested on no act a worker leaves to the reducer, and one of the goals locked
that way was an hourly alert sweep. The act is a token (reducer_selection_policy.ROLE_RELEASE_ACTS); a
release that names none is never refused, it is stored as an ordinary release that holds no other box.
"""
from __future__ import annotations

import datetime
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

import reducer_selection_policy as rsp  # noqa: E402
from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402

SID = "77777777-aaaa-bbbb-cccc-777777777777"
PLAIN = {"id": "g-001-01", "title": "Fix: the hourly sweep"}


# --- the retype ----------------------------------------------------------------------

@pytest.mark.parametrize("releaser", ["worker", "unknown", "", None])
def test_a_role_release_that_names_no_act_is_other_and_lists_the_acts(releaser):
    kind, note = aw._unnamed_role_release_kind("role", dict(PLAIN), None, releaser)
    assert kind == "other"
    assert "--role-act" in note
    for act in rsp.ROLE_RELEASE_ACTS:
        assert act in note, f"{act!r} is missing from the note: {note}"


@pytest.mark.parametrize("act", sorted(rsp.ROLE_RELEASE_ACTS))
def test_a_named_act_keeps_the_role_hold(act):
    assert aw._unnamed_role_release_kind("role", dict(PLAIN), act, "worker") == ("role", None)


@pytest.mark.parametrize("goal,releaser", [
    (PLAIN, "reducer"),                                          # its decline holds no worker
    (dict(PLAIN, executable_by_role="reducer"), "worker"),       # the record already reserves it
])
def test_a_release_that_adds_no_new_hold_keeps_role_without_an_act(goal, releaser):
    assert aw._unnamed_role_release_kind("role", dict(goal), None, releaser) == ("role", None)


def test_other_kinds_are_left_alone():
    for kind in ("locus", "capability", "not-due", "progress", "other", None):
        assert aw._unnamed_role_release_kind(kind, dict(PLAIN), None, "worker") == (kind, None)


def test_a_goal_only_its_skill_reserves_reads_other_without_asking_the_bridge():
    """The skill keeps workers off it whatever the release says; the bridge would load worker_execute and
    seven modules behind it into the daemon (test_daemon_import_surface)."""
    kind, _ = aw._unnamed_role_release_kind("role", dict(PLAIN, skill="/replay --sharp-wave"), None, "worker")
    assert kind == "other"


# --- the live endpoint ---------------------------------------------------------------

def _release(running_daemon, *, body_role="worker", act=None, **extra):
    """Release a claimed goal with kind role; return (stored goal, its newest entry, response)."""
    root, port = running_daemon
    store = root / "world" / "aspirations.jsonl"
    goal = dict(PLAIN, status="in-progress", claimed_by="alpha", claimed_at="2026-12-22T02:31:54",
                claimed_by_sid=SID, **extra)
    store.write_text(json.dumps({
        "id": "asp-001", "title": "t", "status": "active", "priority": "LOW", "archived": False,
        "goals": [goal],
        "progress": {"completed_goals": 0, "total_goals": 1, "recurring_goals": 0}}) + "\n",
        encoding="utf-8")
    query = {"id": "g-001-01", "sid": SID, "source": "world", "reason": "needs another box",
             "reason_kind": "role"}
    if act is not None:
        query["role_act"] = act
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/release?{urllib.parse.urlencode(query)}", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    if body_role is not None:
        req.add_header("X-Mind-Body-Role", body_role)
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = json.loads(resp.read())
    stored = json.loads(store.read_text(encoding="utf-8").splitlines()[0])["goals"][0]
    assert stored["status"] == "pending" and "claimed_by" not in stored, "the release itself always lands"
    return stored, stored["release_negatives"][-1], body


def _hides_it_from_every_worker(goal) -> bool:
    """The reader's own question: does this goal carry a live role hold?"""
    return bool(goal.get("executable_by_role")) or rsp.latest_role_release_at(
        goal["release_negatives"], datetime.datetime.now()) is not None


@pytest.mark.parametrize("body_role,act", [
    ("worker", None),
    (None, None),                  # no role header: read as a worker, as the hold reads it
    ("worker", "review-my-own"),   # a token outside the vocabulary is no act
])
def test_without_an_act_the_release_is_ordinary_and_the_goal_stays_open(running_daemon, body_role, act):
    goal, entry, body = _release(running_daemon, body_role=body_role, act=act)
    assert (entry["kind"], entry["kind_requested"]) == ("other", "role")
    assert "act" not in entry
    assert not _hides_it_from_every_worker(goal)
    assert any("--role-act" in w for w in body["warnings"]), body["warnings"]


def test_with_an_act_the_release_is_a_role_hold_and_keeps_the_act(running_daemon):
    goal, entry, _ = _release(running_daemon, act="store-write")
    assert (entry["kind"], entry["act"]) == ("role", "store-write")
    assert "kind_requested" not in entry
    assert goal["executable_by_role"] == "reducer" and _hides_it_from_every_worker(goal)


def test_a_goal_reserved_on_its_own_record_is_handed_back_without_an_act(running_daemon):
    """worker_execute.hand_back_reducer_only releases such goals with kind role and no act."""
    goal, entry, body = _release(running_daemon, executable_by_role="reducer")
    assert entry["kind"] == "role" and "kind_requested" not in entry
    assert goal["executable_by_role"] == "reducer"
    assert not any("--role-act" in w for w in body.get("warnings") or [])


def test_a_reducers_own_role_release_is_kept_and_reserves_nothing(running_daemon):
    goal, entry, _ = _release(running_daemon, body_role="reducer")
    assert entry["kind"] == "role" and not _hides_it_from_every_worker(goal)
