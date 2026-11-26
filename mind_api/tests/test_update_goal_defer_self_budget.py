"""Layer 0c on the daemon's update_goal: the LIVE write path for defer_reason.

The wrappers are daemon-only, so every defer a Body writes lands here. This file
pins that the daemon refuses a defer resting on the writer's own context budget
with a 400 carrying the gate's output, leaves the record untouched, lets the one
shared override through, and leaves real preconditions and clears alone. The
gate's own logic is pinned in core/scripts/tests/test_defer_self_budget.py.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

GID = "g-001-51"
CANON = ("precondition_unmet: released unstarted for context budget; a fresh-window "
         "Body re-derives; gated to 19:40Z")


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


@pytest.fixture
def goal(running_daemon):
    project_root, port = running_daemon
    code, _ = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                    json.dumps({"id": GID, "title": "Carrier", "status": "pending",
                                "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200
    return project_root, port


def test_a_budget_defer_is_refused_and_the_record_is_left_alone(goal):
    project_root, port = goal
    code, body = _update_goal(port, "defer_reason", CANON)
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "defer_self_budget" and err["gate"] == "defer-self-budget"
    out = err["gate_output"]
    assert out["refuse"] is True and out["phrases"] == ["context budget", "fresh-window body"]
    assert "--reason-kind other" in out["reason"]
    assert not _stored(project_root).get("defer_reason"), "a refusal must not change the record"


def test_the_shared_override_lets_it_through(goal):
    project_root, port = goal
    code, body = _update_goal(port, "defer_reason", CANON,
                              headers={"X-Mind-Force-Defer": "the writer's window is measured as the gate"})
    assert code == 200, body
    assert _stored(project_root)["defer_reason"] == CANON


def test_a_defer_with_a_real_precondition_is_written(goal):
    project_root, port = goal
    text = "precondition_unmet: window not yet open; after_time 2026-11-25T03:00Z"
    code, body = _update_goal(port, "defer_reason", text)
    assert code == 200, body
    assert _stored(project_root)["defer_reason"] == text


def test_clearing_a_budget_defer_is_never_refused(goal):
    project_root, port = goal
    assert _update_goal(port, "defer_reason", CANON,
                        headers={"X-Mind-Force-Defer": "fixture"})[0] == 200
    code, body = _update_goal(port, "defer_reason", None)
    assert code == 200, body
    assert not _stored(project_root).get("defer_reason")
