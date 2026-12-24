"""closed_via: every completed close records the path that closed it ().

The words (worker | reducer | session) come from core/scripts/close-path.sh and
reach the daemon as X-Mind-Close-Path; the daemon stamps the write that closes.
The detector itself is covered in core/scripts/tests/test_close_path.py.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid

import pytest

from mind_api.tests.test_runtime_update_goal_cascade import (
    _post, _read_goal, _seed_goal, _update)
from mind_api.tests.test_wrapper_aspirations_update_goal import REPO_ROOT, _bash

HDR = "X-Mind-Close-Path"
# An agent with no dir in the real checkout, so session-mode-get.sh answers
# "reader" for it on every box: a close outside the loop.
SESSION_AGENT = "closed-via-session-probe"


def _headers(via):
    return {} if via is None else {HDR: via}


def _close(port, goal_id, via):
    code, body = _update(port, goal_id, "status", "completed", headers=_headers(via))
    assert code == 200, body


def _complete_by(port, goal_id, via):
    code, body = _post(port, "/v1/aspirations/complete-by",
                       {"goal_id": goal_id, "source": "world", "agent_name": "alpha"},
                       b"", headers=_headers(via))
    assert code == 200, body


def _add(port, status, via):
    goal = {"title": f"Maintain: closed_via fixture {uuid.uuid4().hex[:8]}", "status": status,
            "origin_signal": "user_directive", "description": "x" * 100}
    code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                       json.dumps(goal).encode("utf-8"), headers=_headers(via))
    assert code == 200, body
    return json.loads(body)["goal_id"]


@pytest.mark.parametrize("via", ["worker", "reducer", "session"])
def test_completed_close_records_each_path(running_daemon, via):
    project_root, port = running_daemon
    goal = _seed_goal(port)
    _close(port, goal["id"], via)
    assert _read_goal(project_root, goal["id"])["closed_via"] == via


@pytest.mark.parametrize("via", [None, "", "robot"])
def test_close_with_no_known_path_records_none(running_daemon, via):
    project_root, port = running_daemon
    goal = _seed_goal(port)
    _close(port, goal["id"], via)
    stored = _read_goal(project_root, goal["id"])
    assert stored["status"] == "completed"
    assert "closed_via" not in stored


def test_repeat_completed_write_keeps_the_closing_path(running_daemon):
    project_root, port = running_daemon
    goal = _seed_goal(port)
    _close(port, goal["id"], "worker")
    _close(port, goal["id"], "session")
    assert _read_goal(project_root, goal["id"])["closed_via"] == "worker"


def test_complete_by_records_each_recurring_cycle(running_daemon):
    project_root, port = running_daemon
    goal = _seed_goal(port, recurring=True, interval_hours=24)
    for via in ("worker", "reducer", None):  # None: a client that sent no path clears the old one
        _complete_by(port, goal["id"], via)
        stored = _read_goal(project_root, goal["id"])
        assert stored["status"] == "pending"
        assert stored["closed_via"] == via


def test_complete_by_closing_a_one_shot_records_its_path(running_daemon):
    project_root, port = running_daemon
    goal = _seed_goal(port)
    _complete_by(port, goal["id"], "session")
    stored = _read_goal(project_root, goal["id"])
    assert (stored["status"], stored["closed_via"]) == ("completed", "session")


def test_attribution_recall_after_a_close_keeps_its_path(running_daemon):
    """complete-by on a goal update-goal already closed is the reducer's
    attribution re-call, not a close."""
    project_root, port = running_daemon
    goal = _seed_goal(port)
    _close(port, goal["id"], "worker")
    _complete_by(port, goal["id"], "reducer")
    assert _read_goal(project_root, goal["id"])["closed_via"] == "worker"


@pytest.mark.parametrize("status,expected", [("completed", "session"), ("pending", None)])
def test_filing_records_a_path_only_for_a_completed_goal(running_daemon, status, expected):
    project_root, port = running_daemon
    goal_id = _add(port, status, "session")
    assert _read_goal(project_root, goal_id).get("closed_via") == expected


def _archived_hypothesis(project_root) -> str:
    hyp = "2026-01-01_closed-via-probe"
    (project_root / "world" / "pipeline.jsonl").write_text(
        json.dumps({"id": hyp, "stage": "archived"}) + "\n", encoding="utf-8")
    return hyp


def test_retiring_an_archived_hypothesis_goal_records_the_path(running_daemon):
    """recover-recurring Case 3 writes completed itself."""
    project_root, port = running_daemon
    goal = _seed_goal(port, recurring=True, interval_hours=24,
                      hypothesis_id=_archived_hypothesis(project_root))
    code, body = _post(port, "/v1/aspirations/recover-recurring", {"source": "world"}, b"",
                       headers=_headers("reducer"))
    assert code == 200, body
    stored = _read_goal(project_root, goal["id"])
    assert (stored["status"], stored["closed_via"]) == ("completed", "reducer")


# --- the shell wrappers, end to end -----------------------------------------

def _run_wrapper(project_root, name, args, *, role, stdin=""):
    agent = "alpha" if role else SESSION_AGENT
    home = project_root / "agents" / agent
    if not home.exists():
        home.mkdir()
        shutil.copy(project_root / "agents" / "alpha" / "local-paths.conf", home / "local-paths.conf")
    env = dict(os.environ)
    for k in ("BODY_ROLE", "MIND_SID", "RT_PORT_FILE", "RT_PID_FILE"):
        env.pop(k, None)
    env.update(MIND_AGENT=agent, MSYS_NO_PATHCONV="1", RT_DIR=str(project_root / "mind_api" / "state"))
    if role:
        env["BODY_ROLE"] = role
    proc = subprocess.run([_bash(), (REPO_ROOT / "core" / "scripts" / name).as_posix(), *args],
                          env=env, input=stdin, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"{name} rc={proc.returncode}: {proc.stderr}"


WRAPPER_PATHS = [("worker", "worker"), ("", "session")]  # (BODY_ROLE, expected closed_via)


@pytest.mark.parametrize("role,expected", WRAPPER_PATHS)
def test_update_goal_wrapper_sends_the_path(running_daemon, role, expected):
    project_root, port = running_daemon
    goal = _seed_goal(port)
    _run_wrapper(project_root, "aspirations-update-goal.sh",
                 ["--source", "world", goal["id"], "status", "completed"], role=role)
    assert _read_goal(project_root, goal["id"])["closed_via"] == expected


@pytest.mark.parametrize("role,expected", WRAPPER_PATHS)
def test_complete_by_wrapper_sends_the_path(running_daemon, role, expected):
    project_root, port = running_daemon
    goal = _seed_goal(port, recurring=True, interval_hours=24)
    _run_wrapper(project_root, "aspirations-complete-by.sh",
                 ["--source", "world", goal["id"]], role=role)
    assert _read_goal(project_root, goal["id"])["closed_via"] == expected


@pytest.mark.parametrize("role,expected", WRAPPER_PATHS)
def test_recover_recurring_wrapper_sends_the_path(running_daemon, role, expected):
    project_root, port = running_daemon
    goal = _seed_goal(port, recurring=True, interval_hours=24,
                      hypothesis_id=_archived_hypothesis(project_root))
    _run_wrapper(project_root, "aspirations-recover-recurring.sh", ["--source", "world"], role=role)
    assert _read_goal(project_root, goal["id"])["closed_via"] == expected


@pytest.mark.parametrize("role,expected", WRAPPER_PATHS)
def test_add_goal_wrapper_sends_the_path(running_daemon, role, expected):
    project_root, port = running_daemon
    title = f"Maintain: closed_via wrapper fixture {uuid.uuid4().hex[:8]}"
    goal = {"title": title, "status": "completed", "origin_signal": "user_directive",
            "description": "x" * 100}
    _run_wrapper(project_root, "aspirations-add-goal.sh", ["--source", "world", "asp-001"],
                 role=role, stdin=json.dumps(goal))
    live = (project_root / "world" / "aspirations.jsonl").read_text(encoding="utf-8")
    stored = [g for line in live.splitlines() if line.strip()
              for g in json.loads(line).get("goals", []) if g.get("title") == title]
    assert [g.get("closed_via") for g in stored] == [expected]
