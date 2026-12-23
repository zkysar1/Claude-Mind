""": the daemon's update_goal path refuses a precondition_unmet defer that waits on a
live goal in words nothing reads (Layer 0i), and logs every decision as a gate-firings row.

Drives the layer over HTTP through the daemon's own update_goal against a hermetic project, then
reads the record and the row back. Pins mind_api/src/endpoints/aspirations_write.py (Layer 0i and
the trigger_matched read in _log_gate_verdict) against core/scripts/gates/defer_unread_goal_wait.py.
The file names are spelled out because the scoped suite runner selects a test by them.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

GID = "g-001-61"
DEP = "g-001-62"
GATE = "defer-unread-goal-wait"
WHY = {"X-Mind-Force-Defer": "the id is only mentioned; the wait is a clock"}
UNREAD = "precondition_unmet: waits for g-001-62 to close first."
READABLE = "precondition_unmet: depends on: g-001-62 first."
DATED = "precondition_unmet: waits for g-001-62 to close; recheck after 2099-01-05T08:00:00."
COVER = {"id": "pc-dep-closed", "type": "goal_completed_after", "goal_id": DEP,
         "after_ref": "iso:2026-12-21T09:00:00"}


@pytest.fixture(autouse=True)
def _allow_gate_log_under_pytest(monkeypatch):
    # _gate_log.log is a no-op under pytest unless this is set; the in-process daemon shares this
    # env and writes to the hermetic fixture's meta dir (as test_gate_firings_defer_family does).
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


def _rows(meta_dir, gate_id=GATE):
    import _gate_log
    out = []
    for path in _gate_log.firings_paths(meta_dir):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r.get("gate_id") == gate_id:
                    out.append(r)
    return out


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


def _update_goal(port, field, value, headers=None, gid=GID):
    return _post(port, "/v1/aspirations/update-goal", {"id": gid, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"), headers=headers)


def _goal(root, gid=GID):
    for line in (root / "world" / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals") or []:
                if g.get("id") == gid:
                    return g
    raise AssertionError(gid + " not in the world queue")


def _add(port, gid, title, status="pending"):
    code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                       json.dumps({"id": gid, "title": title, "status": status,
                                   "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200, body


@pytest.fixture
def goals(running_daemon):
    project_root, port = running_daemon
    _add(port, GID, "Waiting goal")
    _add(port, DEP, "Goal it waits on")
    return project_root, port


def test_an_unread_wait_on_a_live_goal_is_refused_then_forced_with_a_logged_override(goals):
    root, port = goals
    code, body = _update_goal(port, "defer_reason", UNREAD)
    assert code == 400, body
    out = json.loads(body)
    assert (out["error"], out["gate"]) == ("defer_unread_goal_wait", GATE)
    assert out["gate_output"]["waits"] == [DEP]
    for needle in ("goal-precondition-set.sh", "goal_completed_after", "blocked_by", "--force-defer"):
        assert needle in out["gate_output"]["message"], needle
    assert not _goal(root).get("defer_reason")
    [row] = _rows(root / "meta")
    assert (row["decision"], row["trigger_matched"], row["extra"]["goal_id"]) == ("block", DEP, GID)

    code, body = _update_goal(port, "defer_reason", UNREAD, headers=WHY)
    assert code == 200, body
    assert _goal(root)["defer_reason"] == UNREAD
    got = _rows(root / "meta")
    assert [r["decision"] for r in got] == ["block", "override"]
    assert got[1]["override_reason"] == WHY["X-Mind-Force-Defer"]


def test_the_readable_depends_on_form_is_let_through_as_a_pass_row(goals):
    root, port = goals
    code, body = _update_goal(port, "defer_reason", READABLE)
    assert code == 200, body
    [row] = _rows(root / "meta")
    assert (row["decision"], row["trigger_matched"]) == ("pass", DEP)


def test_a_stored_goal_completed_after_lets_the_same_words_through(goals):
    root, port = goals
    code, body = _update_goal(port, "verification",
                              {"outcomes": ["done"], "checks": [], "preconditions": [COVER]})
    assert code == 200, body
    code, body = _update_goal(port, "defer_reason", UNREAD)
    assert code == 200, body
    assert [r["decision"] for r in _rows(root / "meta")] == ["noop"]


def test_a_date_the_same_write_pairs_holds_the_goal_and_is_stored(goals):
    # The write pairs the text's date as deferred_until AFTER this layer runs, so the layer judges
    # the date the write leaves, not the stored record (guard-4951).
    root, port = goals
    assert not _goal(root).get("deferred_until")
    code, body = _update_goal(port, "defer_reason", DATED)
    assert code == 200, body
    got = _goal(root)
    assert (got["defer_reason"], got["deferred_until"]) == (DATED, "2099-01-05T08:00:00")
    [row] = _rows(root / "meta")
    assert (row["decision"], row["trigger_matched"]) == ("pass", DEP)


def test_a_wait_on_a_closed_goal_is_let_through(running_daemon):
    root, port = running_daemon
    _add(port, GID, "Waiting goal")
    _add(port, DEP, "Goal it waits on", status="completed")
    code, body = _update_goal(port, "defer_reason", UNREAD)
    assert code == 200, body
    [row] = _rows(root / "meta")
    assert row["decision"] == "pass"


def test_an_id_no_live_store_holds_is_let_through(goals):
    root, port = goals
    code, body = _update_goal(port, "defer_reason", "precondition_unmet: waits for g-001-99 first.")
    assert code == 200, body
    [row] = _rows(root / "meta")
    assert (row["decision"], row["trigger_matched"]) == ("pass", "g-001-99")


def _boom(*args, **kwargs):
    raise RuntimeError("boom")


def test_a_gate_that_raises_is_a_fail_open_row_and_the_write_goes_on(goals, monkeypatch):
    import gates.defer_unread_goal_wait as gate

    monkeypatch.setattr(gate, "evaluate", _boom)
    root, port = goals
    code, body = _update_goal(port, "defer_reason", UNREAD)
    assert code == 200, body
    [row] = _rows(root / "meta")
    assert (row["decision"], row["gate_error"]) == ("fail_open", "RuntimeError")


def test_a_store_index_that_cannot_be_built_is_a_fail_open_row_and_the_write_goes_on(goals, monkeypatch):
    import gates.defer_names_goal as names

    monkeypatch.setattr(names, "goal_index_for", _boom)
    root, port = goals
    code, body = _update_goal(port, "defer_reason", UNREAD)
    assert code == 200, body
    [row] = _rows(root / "meta")
    assert row["decision"] == "fail_open" and "failed internally" in row["gate_error"]


def test_a_write_to_another_field_or_a_cleared_defer_leaves_no_row(goals):
    root, port = goals
    assert _update_goal(port, "progress_note", "Working on it.")[0] == 200
    assert _update_goal(port, "defer_reason", None)[0] == 200
    assert _rows(root / "meta") == []
