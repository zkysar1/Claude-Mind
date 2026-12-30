"""Layer 0e on the daemon's update_goal: the LIVE write path for verification.preconditions.

The wrappers are daemon-only, so every precondition a Body stores lands here. g-374-2064
stored a pr_merged wait on its OWN pull request; when the seat opened the merge turn no Body
could claim the goal (the selector withholds a goal whose structured wait is unmet) and the
turn ended unstarted. This file pins that the daemon refuses such a wait with a 400 carrying
the gate's output, leaves the record untouched, lets the one shared override through, tests
only a wait the write INTRODUCES, and leaves every other wait and every other field alone.
The gate's own logic is pinned in core/scripts/tests/test_defer_self_artifact.py.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

GID = "g-001-61"
NOTE = ("Fixes applied and committed (branch alpha/g-001-61-fix-reader, PR #1222 open, "
        "mergeable). Remaining: the merge after an independent read.")
OWN_WAIT = {"id": "pc-own-pr", "type": "pr_merged", "repo": "example-owner/example-repo", "pr": 1222}
PROBE = ('source core/scripts/_paths.sh && bash "$WORLD_PATH/tools/pr-merged-or-safety.sh" '
         "--repo example-owner/example-repo --pr 1222 --safety-after 2026-12-09T00:00:00")
OVERRIDE = {"X-Mind-Force-Defer": "the seat's batch lands PR 1222 at its turn; no Body runs the merge"}


def _post(port, path, query, body, *, headers=None, timeout=5):
    qs = urllib.parse.urlencode(query)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}?{qs}", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _update_goal(port, field, value, headers=None):
    return _post(port, "/v1/aspirations/update-goal", {"id": GID, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"), headers=headers)


def _stored(project_root) -> dict:
    live = project_root / "world" / "aspirations.jsonl"
    for line in live.read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == GID:
                    return g
    raise AssertionError("goal not in the tmp world")


def _verification(*waits):
    return {"outcomes": ["merged"], "checks": [], "preconditions": list(waits)}


def _stored_waits(project_root):
    """The stored waits as their writer sent them: the daemon adds a time limit (net_at) to a wait that has none."""
    waits = (_stored(project_root).get("verification") or {}).get("preconditions")
    return waits and [{k: v for k, v in w.items() if k != "net_at"} for w in waits]


@pytest.fixture
def goal(running_daemon):
    project_root, port = running_daemon
    code, _ = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                    json.dumps({"id": GID, "title": "Carrier", "status": "pending",
                                "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200
    code, body = _update_goal(port, "progress_note", NOTE)
    assert code == 200, body
    return project_root, port


def test_a_wait_on_the_goals_own_pr_is_refused_and_the_record_is_left_alone(goal):
    project_root, port = goal
    code, body = _update_goal(port, "verification", _verification(OWN_WAIT))
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "precondition_self_artifact" and err["gate"] == "precondition-self-artifact"
    out = err["gate_output"]
    assert out["refuse"] is True and err["refused_waits"] == ["pc-own-pr"]
    assert out["bindings"][0]["token"] == "alpha/g-001-61-fix-reader"
    assert "dev-sequencer-waits-gate.sh" in out["reason"] and "--force-defer" in out["reason"]
    assert not _stored_waits(project_root), "a refusal must not change the record"


def test_one_own_pr_wait_among_others_refuses_the_whole_write(goal):
    project_root, port = goal
    other = {"id": "pc-window", "type": "after_time", "anchor": "2026-12-09T00:00:00", "delay_seconds": 0}
    code, body = _update_goal(port, "verification", _verification(other, OWN_WAIT))
    assert code == 400 and json.loads(body)["refused_waits"] == ["pc-own-pr"], body
    assert not _stored_waits(project_root)


def test_the_shared_override_lets_it_through(goal):
    project_root, port = goal
    code, body = _update_goal(port, "verification", _verification(OWN_WAIT), headers=OVERRIDE)
    assert code == 200, body
    assert _stored_waits(project_root) == [OWN_WAIT]


@pytest.mark.parametrize("wait", [
    {"id": "pc-other-pr", "type": "pr_merged", "repo": "example-owner/example-repo", "pr": 940},
    {"id": "pc-window", "type": "after_time", "anchor": "2026-12-09T00:00:00", "delay_seconds": 0},
    {"id": "pc-seat-turn", "type": "command_succeeds", "timeout_seconds": 120,
     "command": ('source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/dev-sequencer-waits-gate.sh" '
                 f"check --goal {GID} --after 2026-12-08T08:30:00 --safety-after 2026-12-09T08:30:00")},
], ids=["another-prs-wait", "time-window", "seat-turn"])
def test_a_wait_that_is_not_on_the_goals_own_pr_is_written(goal, wait):
    project_root, port = goal
    code, body = _update_goal(port, "verification", _verification(wait))
    assert code == 200, body
    assert _stored_waits(project_root) == [wait]


def test_a_lone_merge_probe_on_the_goals_own_pr_is_refused_but_the_or_chain_is_not(goal):
    project_root, port = goal
    lone = {"id": "pc-probe", "type": "command_succeeds", "timeout_seconds": 120, "command": PROBE}
    code, body = _update_goal(port, "verification", _verification(lone))
    assert code == 400 and json.loads(body)["refused_waits"] == ["pc-probe"], body
    chain = dict(lone, id="pc-chain",
                 command=PROBE + ' || bash "$WORLD_PATH/tools/opening-probe.sh" --text-cue TURN')
    code, body = _update_goal(port, "verification", _verification(chain))
    assert code == 200, body


def test_only_a_wait_the_write_introduces_is_tested(goal):
    project_root, port = goal
    assert _update_goal(port, "verification", _verification(OWN_WAIT), headers=OVERRIDE)[0] == 200
    # an unrelated edit that carries the stored wait back is not a new wait
    again = _verification(OWN_WAIT)
    again["outcomes"].append("a second outcome")
    code, body = _update_goal(port, "verification", again)
    assert code == 200, body
    assert _stored(project_root)["verification"]["outcomes"] == ["merged", "a second outcome"]
    # a changed wait is a new wait
    code, body = _update_goal(port, "verification", _verification(dict(OWN_WAIT, repo="example-owner/example-other")))
    assert code == 400 and json.loads(body)["error"] == "precondition_self_artifact", body


def test_a_stored_wait_its_writer_marks_again_is_no_new_wait(goal):
    """goal-precondition-set.py renews its marks on a wait it is given again (): the wait is the old one."""
    project_root, port = goal
    old = dict(OWN_WAIT, stored_at="2026-12-08T00:00:00")
    assert _update_goal(port, "verification", _verification(old), headers=OVERRIDE)[0] == 200
    again = dict(OWN_WAIT, stored_at="2026-12-09T00:00:00", held_since="2026-12-08T00:00:00",
                 net_at="2999-01-01T00:00:00")
    code, body = _update_goal(port, "verification", _verification(again))
    assert code == 200, body
    assert _stored(project_root)["verification"]["preconditions"] == [again]


def test_other_verification_writes_and_other_fields_are_untouched(goal):
    project_root, port = goal
    code, body = _update_goal(port, "verification", {"outcomes": ["merged"], "checks": []})
    assert code == 200, body
    code, body = _update_goal(port, "progress_note", NOTE + " Still open.")
    assert code == 200, body
