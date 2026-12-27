"""Goal title and description are plain text at every write door, and one bad stored
record does not stop the duplication gate.

2026-12-24: a whole goal object was stored in one goal's description. The wrapper
aspirations-update-goal.sh decodes a value that opens with { and parses, the daemon
checked only list and object fields, and goal_duplication.py joined title and
description of every open goal: every later filing failed with a TypeError.
"""
import argparse
import importlib
import json
import os
import pathlib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "core" / "scripts"
for _p in (str(_REPO / "mind_api"), str(_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.endpoints.aspirations_write import (  # noqa: E402
    _run_update_goal_gates, _validate_aspiration)
from gates import goal_duplication as gate  # noqa: E402

_OBJECT = {"id": "g-001-09", "title": "A whole goal", "description": "its text"}
_NOT_TEXT = [("description", _OBJECT), ("description", ["a"]), ("description", 7),
             ("description", True), ("title", _OBJECT), ("title", 7), ("title", None),
             ("progress_note", _OBJECT), ("outcome_note", 7), ("outcome_notes", ["a"]),
             ("notes", True), ("evidence_note", _OBJECT), ("coordination_note", 1.5),
             ("verification_notes", ["a"])]


class _StubCtx:
    class paths:
        project_root = pathlib.Path(".")
        world = pathlib.Path(".")
        agent_name = "test-agent"
    headers: dict = {}


def _encode(field, value):
    """The value encoder embedded in aspirations-update-goal.sh, run as the wrapper does."""
    text = (_SCRIPTS / "aspirations-update-goal.sh").read_text(encoding="utf-8")
    start = text.index("ENCODED_VALUE=$(printf")
    body = text.index("-c '", start) + len("-c '")
    env = dict(os.environ, MIND_NOTE_FIELD=field, MIND_SCRIPTS_DIR=str(_SCRIPTS),
               MIND_NOTE_STAMP="", MIND_COMPANION_NOTE="",
               MIND_COMPANION_LEDGER_EVIDENCE="", MIND_COMPANION_LEDGER_VERDICT="")
    run = subprocess.run([sys.executable, "-c", text[body:text.index("\n')\n", body)]],
                         input=value, capture_output=True, text=True, env=env, timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


# ── the write ──

def test_an_object_sent_through_the_wrapper_is_refused_by_the_daemon():
    decoded = _encode("description", json.dumps(_OBJECT))
    assert decoded == _OBJECT  # the way in: the wrapper hands the daemon an object
    resp, _ref, _cap = _run_update_goal_gates(_StubCtx(), "g-001-01", "description", decoded)
    assert resp is not None and resp.status == 400


@pytest.mark.parametrize("field,value", _NOT_TEXT)
def test_update_refuses_and_names_the_field_and_the_form(field, value):
    resp, _ref, _cap = _run_update_goal_gates(_StubCtx(), "g-001-01", field, value)
    assert resp is not None and resp.status == 400
    body = str(resp.body)
    assert "non_text_value" in body and field in body and "plain text" in body


@pytest.mark.parametrize("value", [
    "plain", "", "{braces} that are prose", "[appended:note] prose", None])
def test_update_keeps_text_and_the_null_that_clears(value):
    for field in ("description", "progress_note"):
        resp, _ref, _cap = _run_update_goal_gates(_StubCtx(), "g-001-01", field, value)
        assert resp is None, field


@pytest.mark.parametrize("field,value", _NOT_TEXT)
def test_bulk_add_and_its_cli_twin_refuse(field, value):
    import aspirations
    goal = {"title": "Bulk goal", "status": "pending", "priority": "MEDIUM",
            "verification": {"outcomes": ["it holds"], "checks": [], "preconditions": []}}
    goal[field] = value
    asp = {"title": "Bulk", "status": "active", "priority": "MEDIUM",
           "archived": False, "goals": [goal]}
    with pytest.raises(ValueError, match="non_text_value"):
        _validate_aspiration(json.loads(json.dumps(asp)), auto_id=True)
    asp["id"], goal["id"] = "asp-001", "g-001-01"
    with pytest.raises(ValueError, match="non_text_value"):
        aspirations.validate_aspiration(asp)


def test_cli_update_twin_refuses_before_the_store(capsys, monkeypatch, tmp_path):
    import aspirations
    monkeypatch.setattr(aspirations, "LIVE_PATH", tmp_path / "aspirations.jsonl")
    with pytest.raises(SystemExit) as exc:
        aspirations.cmd_update_goal(argparse.Namespace(
            goal_id="g-001-01", field="description", value=json.dumps(_OBJECT)))
    assert exc.value.code == 1
    assert "non_text_value" in capsys.readouterr().err


# ── the daemon, end to end ──

def _post(port, path, query, body):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/{path}?{urllib.parse.urlencode(query)}",
        data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


_ASP = {"asp_id": "asp-001", "source": "world"}
_BASE = [{"id": "g-001-01", "title": "First", "status": "pending", "description": "one"},
         {"id": "g-001-02", "title": "Second", "status": "pending"}]


def _new_goal(**kw):
    return dict({"title": "Paint the garden fence green", "status": "pending",
                 "priority": "MEDIUM", "origin_signal": "user_directive"}, **kw)


def _break_stored(root, value, field="description"):
    """Store the bad value behind the daemon's back, as an older daemon did."""
    store = root / "world" / "aspirations.jsonl"
    recs = [json.loads(x) for x in store.read_text(encoding="utf-8").splitlines() if x.strip()]
    for rec in recs:
        if rec["id"] == "asp-001":
            rec["goals"][0][field] = value
    store.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


@pytest.mark.parametrize("field", ["title", "description", "progress_note", "outcome_note"])
def test_add_goal_refuses_an_object(running_daemon, field):
    _root, port = running_daemon
    status, text = _post(port, "add-goal", _ASP, _new_goal(**{field: _OBJECT}))
    assert status == 400 and "non_text_value" in text, text


def test_goals_rewrite_refuses_a_new_object_and_keeps_an_old_one(running_daemon):
    root, port = running_daemon
    assert _post(port, "update", _ASP, {"goals": _BASE})[0] == 200
    bad = [dict(_BASE[0], description=_OBJECT), _BASE[1]]
    status, text = _post(port, "update", _ASP, {"goals": bad})
    assert status == 400 and "non_text_value" in text and "g-001-01" in text, text
    _break_stored(root, _OBJECT)
    status, text = _post(port, "update", _ASP, {"goals": [bad[0], dict(_BASE[1], title="2nd")]})
    assert status == 200, text


def test_one_broken_record_does_not_stop_a_filing(running_daemon, capfd):
    root, port = running_daemon
    assert _post(port, "update", _ASP, {"goals": _BASE})[0] == 200
    _break_stored(root, _OBJECT)
    status, text = _post(port, "add-goal", _ASP, _new_goal())
    assert status == 200, text
    lines = [x for x in capfd.readouterr().err.splitlines() if "holds no text in" in x]
    assert len(lines) == 1 and "g-001-01" in lines[0] and "description" in lines[0]


# ── search ──

def _query(port, **params):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/query?{urllib.parse.urlencode(params)}")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


@pytest.mark.parametrize("field", ["title", "description"])
@pytest.mark.parametrize("param,needle,expected", [
    ("description_contains", "two", "g-001-02"),
    ("title_contains", "second", "g-001-02"),
])
def test_search_answers_past_a_broken_record(running_daemon, field, param, needle, expected):
    root, port = running_daemon
    goals = [_BASE[0], dict(_BASE[1], description="two")]
    assert _post(port, "update", _ASP, {"goals": goals})[0] == 200
    _break_stored(root, _OBJECT, field)
    status, text = _query(port, **{param: needle})
    assert status == 200, text
    assert [g["goal_id"] for g in json.loads(text)] == [expected], text


# ── the duplicate searches that read stored goals ──

def _searches():
    import aspirations
    from gates.residual_work import find_existing_successor
    from src.endpoints import aspirations_write as daemon
    return {
        "daemon-unblock": ("Unblock: fix the gate for g-001-05", lambda items:
                           daemon._find_existing_unblock_for(items, "g-001-05", "gate", None)),
        "cli-unblock": ("Unblock: fix the gate for g-001-05", lambda items:
                        aspirations._find_existing_unblock_for(
                            items, "g-001-05", "gate", also_scan_agent=False)),
        "successor": ("Residual: finish g-001-05", lambda items:
                      find_existing_successor(items, "g-001-05")),
    }


@pytest.mark.parametrize("name", ["daemon-unblock", "cli-unblock", "successor"])
@pytest.mark.parametrize("field", ["title", "description"])
def test_a_duplicate_search_passes_a_broken_record_and_finds_the_next(capsys, name, field):
    title, search = _searches()[name]
    broken = {"id": "g-001-01", "status": "pending", "title": "First",
              "description": "one", field: _OBJECT}
    twin = {"id": "g-001-02", "status": "pending", "title": title}
    hit = search([{"id": "asp-001", "goals": [broken, twin]}])
    assert hit is not None and hit["id"] == "g-001-02"
    warned = [x for x in capsys.readouterr().err.splitlines() if "holds no text in" in x]
    assert len(warned) == 1 and "g-001-01" in warned[0] and field in warned[0]


def test_one_broken_record_does_not_stop_a_defer_from_filing_its_unblock(
        running_daemon, monkeypatch):
    daemon = importlib.import_module("mind_api.src.endpoints.aspirations_write")
    root, port = running_daemon
    assert _post(port, "update", _ASP, {"goals": _BASE})[0] == 200
    _break_stored(root, _OBJECT)
    monkeypatch.setattr(daemon, "_capability_eval", lambda value, **kw: {
        "would_block": True, "decision": "block", "matched_capability": "notify",
        "matches": [], "unblock_suggested": True, "unblock_title": "Unblock: notify",
        "unblock_description": "Notify them."})
    status, text = _post(port, "update-goal", {
        "id": "g-001-02", "field": "defer_reason", "source": "world"}, "blocked on user feedback")
    assert status == 400 and json.loads(text).get("filed_unblock_id"), text


# ── the query ──

def _query(port, **params):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/query?{urllib.parse.urlencode(params)}")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


@pytest.mark.parametrize("field,value", [("title", _OBJECT), ("title", None),
                                         ("description", _OBJECT), ("description", ["a"])])
def test_a_text_search_answers_past_a_broken_record(running_daemon, capfd, field, value):
    root, port = running_daemon
    rows = [dict(g, title="Needle " + g["title"], description="needle") for g in _BASE]
    assert _post(port, "update", _ASP, {"goals": rows})[0] == 200
    _break_stored(root, value, field)
    status, text = _query(port, **{field + "_contains": "needle"})
    assert status == 200, text
    assert [row["goal_id"] for row in json.loads(text)] == ["g-001-02"]
    warned = [x for x in capfd.readouterr().err.splitlines() if "holds no text in" in x]
    assert len(warned) == (0 if value is None else 1), warned  # a null is no broken record
    assert all("g-001-01" in x and field in x for x in warned)


# ── the check ──

def _gate_world(tmp_path, monkeypatch, **bad):
    agents = tmp_path / "agents"
    agents.mkdir()
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(agents))
    goals = [dict({"id": "g-001-01", "title": "First", "status": "pending"}, **bad),
             {"id": "g-001-02", "title": "Paint the garden fence", "status": "pending"}]
    (world / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-001", "status": "active", "goals": goals}) + "\n",
        encoding="utf-8")
    return world


@pytest.mark.parametrize("field", ["title", "description", "origin_signal", "discovered_by"])
def test_gate_leaves_a_bad_stored_field_out_and_still_compares(
        tmp_path, monkeypatch, capsys, field):
    world = _gate_world(tmp_path, monkeypatch, **{field: _OBJECT})
    out = gate.evaluate({"title": "Paint the garden fence", "description": "green"},
                        agent_name="alpha", world_dir=world, project_root=tmp_path)
    assert out["would_block"] is True  # the good twin is still found
    warned = [x for x in capsys.readouterr().err.splitlines() if "holds no text in" in x]
    assert len(warned) == 1 and "g-001-01" in warned[0] and field in warned[0]


@pytest.mark.parametrize("field", ["title", "description"])
def test_every_check_gets_text_for_the_proposed_goal(tmp_path, monkeypatch, field):
    world = _gate_world(tmp_path, monkeypatch)
    seen = []
    for name in ("_extract_signals", "_check_target_state", "_check_pending_queue",
                 "_check_saturated_frontier", "_saturation_segments"):
        def spy(goal, *a, _real=getattr(gate, name), _name=name, **k):
            assert all(isinstance(goal.get(f) or "", str) for f in ("title", "description"))
            seen.append(_name)
            return _real(goal, *a, **k)
        monkeypatch.setattr(gate, name, spy)
    goal = {"title": "Measure and audit the fence", "description": "Measure and audit it"}
    goal[field] = _OBJECT
    out = gate.evaluate(goal, agent_name="alpha", world_dir=world, project_root=tmp_path)
    assert out["would_block"] is False
    assert len(set(seen)) == 5
