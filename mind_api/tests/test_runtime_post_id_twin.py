"""Daemon add-goal endpoint with the REAL gates: ONE BOARD POST, ONE GOAL (-a).

The gate's own matrix lives in core/scripts/tests/test_goal_duplication_gate_post_id_twin.py.
This file proves the path no unit test can see: that the endpoint ACCEPTS the
`names_task` field (the add endpoint refuses an unregistered field before the
duplication gate runs, so an unregistered escape hatch would be unusable), that it
refuses the second goal on a post with the first goal named in the response, and
that the accepted record keeps names_task.

Nothing is monkeypatched. The agent-queue scan is pointed at an empty tmp dir so no
live queue is read.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

POST = "msg-29990101-000000-peer-001"
FIRST_TITLE = "Measure the receipt gap on coordination replies"
SECOND_TITLE = "Rename the staging bucket lifecycle rule"


def _add_goal(port, goal, agent="alpha"):
    qs = urllib.parse.urlencode({"asp_id": "asp-001", "source": "world"})
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/add-goal?{qs}",
        data=json.dumps(goal).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _stored_goal(project_root, title):
    live = project_root / "world" / "aspirations.jsonl"
    for line in live.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        for goal in json.loads(line).get("goals", []):
            if goal.get("title") == title:
                return goal
    raise AssertionError(f"no stored goal titled {title!r}")


def test_second_goal_on_one_post_is_refused_then_accepted_with_names_task(
        running_daemon, monkeypatch, tmp_path):
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(tmp_path / "no-agent-queues"))
    project_root, port = running_daemon

    first = {"title": FIRST_TITLE, "status": "pending",
             "description": "Count reply posts against receipt rows for each agent.",
             "origin_signal": f"board_post:{POST}"}
    code, body = _add_goal(port, first, agent="alpha")
    assert code == 200, body
    first_id = _stored_goal(project_root, FIRST_TITLE)["id"]

    second = {"title": SECOND_TITLE, "status": "pending",
              "description": "The lifecycle rule name no longer matches the naming scheme.",
              "origin_signal": f"board_post:{POST}"}
    code, body = _add_goal(port, second, agent="bravo")
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "goal_duplication_blocked"
    assert err["gate"] == "goal-duplication-gate"
    assert first_id in err["gate_output"]["reason"], "the refusal must name the first goal"
    assert "names_task" in err["gate_output"]["reason"]

    named = dict(second, names_task="rename the lifecycle rule")
    code, body = _add_goal(port, named, agent="bravo")
    assert code == 200, body
    assert _stored_goal(project_root, SECOND_TITLE)["names_task"] == "rename the lifecycle rule"


def test_control_an_unregistered_field_is_refused_by_this_same_endpoint(running_daemon,
                                                                       monkeypatch, tmp_path):
    """Positive control: the field allowlist is live in this harness, so the
    acceptance of names_task above is evidence that it is registered, not that the
    endpoint stopped checking."""
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(tmp_path / "no-agent-queues"))
    _project_root, port = running_daemon
    code, body = _add_goal(port, {"title": SECOND_TITLE, "status": "pending",
                                  "origin_signal": f"board_post:{POST}-ctl",
                                  "names_the_task": "typo of the registered field"})
    assert code == 400, body
    assert json.loads(body)["error"] == "unknown_goal_field"


def test_names_task_equal_to_the_first_title_is_still_refused(running_daemon, monkeypatch,
                                                              tmp_path):
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(tmp_path / "no-agent-queues"))
    project_root, port = running_daemon
    code, body = _add_goal(port, {"title": FIRST_TITLE, "status": "pending",
                                  "description": "Count reply posts against receipt rows.",
                                  "origin_signal": f"insight_trigger:{POST}"})
    assert code == 200, body
    code, body = _add_goal(port, {"title": SECOND_TITLE, "status": "pending",
                                  "description": "The lifecycle rule name drifted.",
                                  "origin_signal": f"board_post:{POST}",
                                  "names_task": FIRST_TITLE.upper()}, agent="bravo")
    assert code == 400, body
    assert json.loads(body)["error"] == "goal_duplication_blocked"
