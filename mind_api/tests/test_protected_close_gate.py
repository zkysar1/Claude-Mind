"""Protected-close gate, daemon lane + gate unit (, Runway Plan v4 step 4).

A goal tagged protect_class is not closed moot (skipped / superseded / expired) by anyone but its own claim holder.
The daemon is the hot path (aspirations-update-goal.sh is daemon-only); the CLI twin and groom-verdict are pinned
structurally / by their own test (core/scripts/tests/test_groom.py).
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "core" / "scripts"))

from gates.protected_close import evaluate  # noqa: E402


def _post(port, path, query, body, *, agent="alpha"):
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _add(port, **extra):
    goal = {"title": "Protected goal", "status": "pending", "origin_signal": "user_directive"}
    goal.update(extra)
    code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                       json.dumps(goal).encode("utf-8"))
    assert code == 200, f"fixture seed failed: {code} {body}"
    return json.loads(body)["goal"]["id"]


def _update(port, gid, field, value, **query):
    q = {"id": gid, "field": field, "source": "world"}
    q.update(query)
    return _post(port, "/v1/aspirations/update-goal", q, json.dumps(value).encode("utf-8"))


# --- the predicate -------------------------------------------------------------

def test_a_moot_close_of_a_tagged_goal_is_refused_without_the_claim():
    for status in ("skipped", "superseded", "expired"):
        out = evaluate({"id": "g-1", "protect_class": "money-path"}, status)
        assert out and out["refuse"] and out["protect_class"] == "money-path"


def test_the_goals_own_claim_holder_may_close_it():
    goal = {"id": "g-1", "protect_class": "money-path", "claimed_by_sid": "sid-a", "executed_by_sid": "sid-b"}
    assert evaluate(goal, "skipped", "sid-a") is None
    assert evaluate(goal, "skipped", "sid-b") is None
    assert evaluate(goal, "skipped", "sid-other") is not None
    assert evaluate(goal, "skipped", "") is not None and evaluate(goal, "skipped", None) is not None


def test_other_statuses_and_untagged_goals_are_not_this_gates_business():
    assert evaluate({"id": "g-1", "protect_class": "x"}, "completed") is None
    assert evaluate({"id": "g-1", "protect_class": "x"}, "blocked") is None
    assert evaluate({"id": "g-1"}, "skipped") is None
    for blank in (None, "", "   ", 5, ["x"]):
        assert evaluate({"id": "g-1", "protect_class": blank}, "skipped") is None


def test_the_gate_fails_open_on_a_malformed_goal():
    assert evaluate(None, "skipped") is None
    assert evaluate("not a dict", "skipped") is None


# --- the daemon lane -------------------------------------------------------------

def test_the_daemon_refuses_a_moot_close_of_a_tagged_goal_and_leaves_it_open(running_daemon):
    _root, port = running_daemon
    gid = _add(port, protect_class="money-path")
    code, body = _update(port, gid, "status", "skipped")
    assert code == 400, body
    out = json.loads(body)
    assert out["error"] == "protected_goal_close_refused" and out["gate"] == "protected-close"
    assert out["gate_output"]["protect_class"] == "money-path"
    # the refusal wrote nothing: the goal still reads pending
    code, body = _update(port, gid, "title", "Protected goal, renamed")
    assert code == 200 and json.loads(body)["goal"]["status"] == "pending"


def test_an_untagged_goal_closes_as_before(running_daemon):
    _root, port = running_daemon
    gid = _add(port, title="Untagged goal")
    code, body = _update(port, gid, "status", "skipped")
    assert code == 200, body
    assert json.loads(body)["goal"]["status"] == "skipped"


def test_clearing_the_tag_is_the_deliberate_way_out(running_daemon):
    _root, port = running_daemon
    gid = _add(port, protect_class="cash-savers")
    assert _update(port, gid, "status", "skipped")[0] == 400
    code, body = _update(port, gid, "protect_class", None)
    assert code == 200, body
    code, body = _update(port, gid, "status", "skipped")
    assert code == 200, body


def test_both_other_doors_call_the_same_gate():
    daemon = (REPO / "mind_api/src/endpoints/aspirations_write.py").read_text(encoding="utf-8")
    cli = (REPO / "core/scripts/aspirations.py").read_text(encoding="utf-8")
    groom = (REPO / "core/scripts/groom.py").read_text(encoding="utf-8")
    assert 'from gates.protected_close import evaluate as _protect_eval' in daemon
    assert '_protect_eval(_pown, value, ctx.query.get("sid"))' in daemon
    assert 'from gates.protected_close import evaluate as _protect_eval' in cli
    assert 'from gates.protected_close import evaluate as _protect_eval' in groom
