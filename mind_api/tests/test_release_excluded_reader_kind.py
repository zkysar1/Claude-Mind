""": a read that excludes the releasing agent was let go as kind role, which stamped it reducer-only
and hid it from every agent's workers (g-370-12520, 2026-12-22). It is now recorded as other. The goal's own
fields stay as they are, and every other goal, kind and error path is untouched."""
import json
import urllib.parse
import urllib.request

import pytest

from mind_api.src.endpoints import aspirations_write as aw

READ = {"id": "g-1", "title": "Review: independent non-alpha read of a PR", "description": "x"}
SID = "77777777-aaaa-bbbb-cccc-777777777777"


@pytest.mark.parametrize("goal", [
    READ,
    dict(READ, title="Review: a PR", description="A non-alpha read where the diff is risk class."),
    dict(READ, title="Review: a PR", not_by=["alpha"]),                # set after the claim
    {"id": "g-2", "title": "Read a PR", "tags": ["independent-read"]},  # the older marker
])
def test_a_role_release_by_the_excluded_agent_is_other_and_changes_no_field(goal):
    before = json.dumps(goal, sort_keys=True)
    kind, note = aw._excluded_reader_kind("role", "alpha", goal)
    assert kind == "other" and "'alpha'" in note and "not_by" in note
    assert json.dumps(goal, sort_keys=True) == before
    stamped, stamp_note = aw._role_release_stamp(kind, dict(goal), "worker")
    assert "executable_by_role" not in stamped and stamp_note is None


@pytest.mark.parametrize("agent,goal", [
    ("bravo", READ),                                                      # the text excludes someone else
    ("alpha", dict(READ, not_by=[])),                                     # the filer says nobody is excluded
    ("alpha", dict(READ, not_by=["bravo"])),
    ("alpha", {"id": "g-3", "title": "Fix: wait for a non-alpha read"}),  # not a read goal
])
def test_a_role_release_by_an_agent_that_is_not_excluded_is_kept(agent, goal):
    assert aw._excluded_reader_kind("role", agent, goal) == ("role", None)


def test_other_kinds_are_never_changed():
    for k in ("locus", "capability", "not-due", "progress", "other", None):
        assert aw._excluded_reader_kind(k, "alpha", READ) == (k, None)


def test_a_gate_error_keeps_the_kind(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(aw, "_independent_read_eval", boom)
    assert aw._excluded_reader_kind("role", "alpha", READ) == ("role", None)


# --- the live endpoint ---------------------------------------------------------------

def _role_release(running_daemon, title, **more):
    """Release a claimed goal as an alpha worker with kind role; return (stored goal, response)."""
    root, port = running_daemon
    store = root / "world" / "aspirations.jsonl"
    goal = {"id": "g-001-01", "title": title, "status": "in-progress", "claimed_by": "alpha",
            "claimed_at": "2026-12-22T02:31:54", "claimed_by_sid": SID}
    store.write_text(json.dumps({
        "id": "asp-001", "title": "t", "status": "active", "priority": "LOW", "archived": False,
        "goals": [goal],
        "progress": {"completed_goals": 0, "total_goals": 1, "recurring_goals": 0}}) + "\n",
        encoding="utf-8")
    qs = urllib.parse.urlencode({"id": "g-001-01", "sid": SID, "source": "world",
                                 "reason": "alpha wrote the PR", "reason_kind": "role", **more})
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/aspirations/release?{qs}", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Body-Role", "worker")
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = json.loads(resp.read())
    return json.loads(store.read_text(encoding="utf-8").splitlines()[0])["goals"][0], body


def test_the_endpoint_keeps_the_read_open_to_other_agents_workers(running_daemon):
    goal, body = _role_release(running_daemon, READ["title"])
    entry = goal["release_negatives"][-1]
    assert (entry["kind"], entry["kind_requested"]) == ("other", "role")
    assert not goal.get("executable_by_role") and goal["status"] == "pending"
    assert any("role was recorded as other" in w for w in body["warnings"]), body["warnings"]


def test_an_act_named_by_the_excluded_agent_does_not_reserve_the_read(running_daemon):
    """The act () says what a worker leaves to the reducer, not which agent may read."""
    goal, body = _role_release(running_daemon, READ["title"], role_act="store-write")
    entry = goal["release_negatives"][-1]
    assert entry["kind"] == "other" and "act" not in entry
    assert not goal.get("executable_by_role")
    assert any("not_by" in w for w in body["warnings"]), body["warnings"]


def test_the_endpoint_still_stamps_a_plain_role_release(running_daemon):
    goal, _ = _role_release(running_daemon, "Fix: push the merge to main", role_act="push-main")
    assert goal["release_negatives"][-1]["kind"] == "role"
    assert goal["executable_by_role"] == "reducer"
