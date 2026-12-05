"""The owncloud-pull endpoint's agent-store lane (, step 2a).

POST /v1/admin/owncloud-pull?agent=<name> pulled the continuity set (and, on request,
temp/) and nothing else of agents/<name>/. Once git stops carrying an agent's
loop-written stores, a fresh clone or a wiped agent dir has no copy of them, so the
endpoint grew two opt-in params: with_stores=1 runs owncloud_sync.pull_agent_stores
after the continuity pull, and stores_dry_run=1 does the same without writing (and
implies the call). The pull's own behaviour is pinned in
core/scripts/tests/test_owncloud_pull_agent_stores.py; this file pins the wiring the
daemon adds: which params switch the lane on, what an error in it does to ok, and that
a request that did not ask for it is byte-for-byte what it was.
"""

import json
import os
import sys
import types
from pathlib import Path

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_MIND_API = os.path.dirname(_HERE)
_ROOT = os.path.dirname(_MIND_API)
for _p in (_MIND_API, os.path.join(_ROOT, "core", "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import owncloud_sync  # noqa: E402
import storage_backend  # noqa: E402
from src.endpoints import admin  # noqa: E402

BACKEND = object()


def _ctx(**query):
    return types.SimpleNamespace(
        query=dict(query), paths=types.SimpleNamespace(project_root=Path(_ROOT)))


@pytest.fixture
def lane(monkeypatch):
    """Own-cloud, with both pulls replaced by recorders."""
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setattr(storage_backend, "get_backend", lambda: BACKEND)
    calls = {"continuity": [], "stores": []}
    answers = {"continuity": {"agent": "alpha", "scanned": 17, "pulled": 0, "in_sync": 17,
                              "errors": 0, "pulled_files": []},
               "stores": {"agent": "alpha", "listed": 4, "pulled": 4, "errors": 0}}

    def continuity(be, agent, **kw):
        calls["continuity"].append((be, agent, kw))
        return dict(answers["continuity"])

    def stores(be, agent, *, dry_run=False):
        calls["stores"].append((be, agent, dry_run))
        answer = answers["stores"]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    monkeypatch.setattr(owncloud_sync, "pull_continuity", continuity)
    monkeypatch.setattr(owncloud_sync, "pull_agent_stores", stores)
    return types.SimpleNamespace(calls=calls, answers=answers)


def _post(**query):
    resp = admin.owncloud_pull(_ctx(**query))
    return resp.status, json.loads(resp.body)


def test_a_request_that_did_not_ask_for_stores_is_what_it_always_was(lane):
    status, body = _post(agent="alpha")
    assert status == 200 and body["ok"] is True and "stores" not in body
    assert lane.calls["stores"] == []
    assert len(lane.calls["continuity"]) == 1


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", " Yes "])
def test_with_stores_runs_the_lane_after_the_continuity_pull(lane, value):
    status, body = _post(agent="alpha", with_stores=value)
    assert status == 200 and body["ok"] is True
    assert body["stores"] == {"agent": "alpha", "listed": 4, "pulled": 4, "errors": 0}
    assert body["scanned"] == 17, "the continuity numbers stay at the top level"
    assert lane.calls["stores"] == [(BACKEND, "alpha", False)]


@pytest.mark.parametrize("query", [
    {"stores_dry_run": "1"},
    {"with_stores": "1", "stores_dry_run": "true"},
])
def test_a_dry_run_implies_the_lane_and_never_writes(lane, query):
    _post(agent="alpha", **query)
    assert lane.calls["stores"] == [(BACKEND, "alpha", True)]


@pytest.mark.parametrize("query", [
    {"with_stores": "0"}, {"with_stores": "no"}, {"with_stores": ""},
    {"stores_dry_run": "0"}, {"stores_dry_run": "false"},
])
def test_anything_but_a_yes_leaves_the_lane_off(lane, query):
    status, body = _post(agent="alpha", **query)
    assert status == 200 and "stores" not in body and lane.calls["stores"] == []


def test_a_fail_closed_stores_pull_is_ok_false_without_a_500(lane):
    lane.answers["stores"] = {"agent": "alpha", "errors": 0,
                              "error": "git's index could not be read, so nothing was pulled"}
    status, body = _post(agent="alpha", with_stores="1")
    assert status == 200 and body["ok"] is False
    assert "git's index" in body["stores"]["error"]
    assert "error" not in body, "the reason stays under stores; the top level is the continuity pull's"
    assert body["scanned"] == 17


def test_a_stores_pull_that_raises_is_a_500_with_the_reason(lane):
    lane.answers["stores"] = RuntimeError("bucket exploded")
    status, body = _post(agent="alpha", with_stores="1")
    assert status == 500 and body["ok"] is False
    assert "pull failed" in body["error"] and "bucket exploded" in body["error"]


def test_a_continuity_error_still_fails_the_call_when_the_stores_pull_was_clean(lane):
    lane.answers["continuity"] = {"agent": "alpha", "error": "no agents root", "errors": 0}
    status, body = _post(agent="alpha", with_stores="1")
    assert status == 200 and body["ok"] is False and body["stores"]["errors"] == 0


def test_the_local_backend_has_nothing_to_pull_whatever_is_asked(lane, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    status, body = _post(agent="alpha", with_stores="1")
    assert status == 200 and body["ok"] is False and "local files are the store" in body["reason"]
    assert lane.calls["stores"] == [] and lane.calls["continuity"] == []


def test_an_agent_is_still_required(lane):
    status, body = _post(with_stores="1")
    assert status == 400 and body["ok"] is False and lane.calls["stores"] == []
