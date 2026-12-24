"""The aspiration goals rewrite refuses a string for a structured goal field.

PR 59 (8bddb85c8) put the structured-field check on the bulk add
(_validate_aspiration). The other door that writes whole goal records,
POST /v1/aspirations/update with a "goals" body (aspirations-update.sh), still
stored blocked_by="g-374-16985 waiting on X" verbatim and answered 200, while the
single add-goal refuses the same value with 400 malformed_structured_value
(RSI research desk, 2026-12-17, finding 3). The read side wraps that string as
one dependency id that matches nothing, so the dependency never resolves.

A string already stored on a goal before this check (and sent back unchanged in
the rewrite) still passes, so an aspiration that carries an old bad value is not
wedged against every later edit.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest


def _post(port, query, body):
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update?"
           f"{urllib.parse.urlencode(query)}")
    req = urllib.request.Request(url, data=body.encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _put_goals(port, goals):
    return _post(port, {"asp_id": "asp-001", "source": "world"},
                 json.dumps({"goals": goals}))


def _world(root: Path) -> Path:
    return root / "world" / "aspirations.jsonl"


def _goals(root):
    for line in _world(root).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            if rec.get("id") == "asp-001":
                return {g["id"]: g for g in rec.get("goals", [])}
    raise AssertionError("asp-001 not found")


_BASE = [
    {"id": "g-001-01", "title": "First", "status": "pending"},
    {"id": "g-001-02", "title": "Second", "status": "completed"},
]


@pytest.mark.parametrize("field,value", [
    ("blocked_by", "g-374-16985 waiting on X"),
    ("blocker_ref", "see g-001-01"),
    ("tags", "infra"),
])
def test_rewrite_refuses_a_string_on_an_existing_goal(running_daemon, field, value):
    root, port = running_daemon
    assert _put_goals(port, _BASE)[0] == 200
    status, text = _put_goals(port, [dict(_BASE[0], **{field: value}), _BASE[1]])
    assert status == 400, text
    assert "malformed_structured_value" in text
    assert field not in _goals(root)["g-001-01"]


def test_rewrite_refuses_a_string_on_a_new_goal(running_daemon):
    root, port = running_daemon
    assert _put_goals(port, _BASE)[0] == 200
    new = {"id": "g-001-03", "title": "Third", "status": "pending",
           "blocked_by": "g-374-16985 waiting on X"}
    status, text = _put_goals(port, _BASE + [new])
    assert status == 400, text
    assert "malformed_structured_value" in text and "g-001-03" in text
    assert "g-001-03" not in _goals(root)


def test_rewrite_accepts_a_list_value(running_daemon):
    root, port = running_daemon
    assert _put_goals(port, _BASE)[0] == 200
    status, text = _put_goals(port, [dict(_BASE[0], blocked_by=["g-001-02"]), _BASE[1]])
    assert status == 200, text
    assert _goals(root)["g-001-01"]["blocked_by"] == ["g-001-02"]


def test_rewrite_keeps_an_unchanged_legacy_string(running_daemon):
    """A bad value stored before the check does not wedge later edits."""
    root, port = running_daemon
    assert _put_goals(port, _BASE)[0] == 200
    lines = []
    for line in _world(root).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            if rec.get("id") == "asp-001":
                rec["goals"][0]["blocked_by"] = "legacy prose"
            line = json.dumps(rec)
        lines.append(line)
    _world(root).write_text("\n".join(lines) + "\n", encoding="utf-8")
    edited = [dict(_BASE[0], title="First, renamed", blocked_by="legacy prose"), _BASE[1]]
    status, text = _put_goals(port, edited)
    assert status == 200, text
    assert _goals(root)["g-001-01"]["title"] == "First, renamed"


def test_shared_helper_used_by_both_twins():
    """The CLI twin (aspirations.py update-asp-field ... goals) calls the same helper."""
    import sys
    scripts = Path(__file__).resolve().parents[2] / "core" / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    from _goal_fields import goals_rewrite_structured_error as check

    stored = [{"id": "g-001-01", "blocked_by": "legacy prose"}]
    assert check(stored, [{"id": "g-001-01", "blocked_by": "legacy prose"}]) is None
    assert check(stored, [{"id": "g-001-01", "blocked_by": ["g-001-02"]}]) is None
    why = check(stored, [{"id": "g-001-01", "blocked_by": "new prose"}])
    assert why and "malformed_structured_value" in why and "g-001-01" in why
    why = check(stored, [{"id": "g-001-09", "tags": "infra"}])
    assert why and "g-001-09" in why and "'tags'" in why


# ── other wrong types (2026-12-17 midday finding: the rewrite refused strings only) ──

@pytest.mark.parametrize("field,value", [
    ("blocked_by", 5),
    ("tags", True),
    ("participants", 1.5),
    ("verification", ["outcome one"]),
    ("verification", 7),
])
def test_rewrite_refuses_a_number_a_boolean_or_a_non_object_verification(
        running_daemon, field, value):
    root, port = running_daemon
    assert _put_goals(port, _BASE)[0] == 200
    status, text = _put_goals(port, [dict(_BASE[0], **{field: value}), _BASE[1]])
    assert status == 400, text
    assert "malformed_structured_value" in text and "g-001-01" in text
    assert field not in _goals(root)["g-001-01"]


def test_rewrite_still_accepts_an_object_verification_and_a_null(running_daemon):
    root, port = running_daemon
    assert _put_goals(port, _BASE)[0] == 200
    ver = {"outcomes": ["done"], "checks": [], "preconditions": []}
    status, text = _put_goals(port, [dict(_BASE[0], verification=ver, blocked_by=None),
                                     _BASE[1]])
    assert status == 200, text
    assert _goals(root)["g-001-01"]["verification"] == ver


def test_helper_refuses_wrong_types_but_keeps_an_unchanged_stored_value():
    import sys
    scripts = Path(__file__).resolve().parents[2] / "core" / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    from _goal_fields import goals_rewrite_structured_error as check

    for field, value in (("depends_on", 3), ("tags", False), ("verification", ["x"])):
        why = check([], [{"id": "g-001-01", field: value}])
        assert why and "malformed_structured_value" in why and repr(field) in why, why
    stored = [{"id": "g-001-01", "blocked_by": 5}]
    assert check(stored, [{"id": "g-001-01", "blocked_by": 5}]) is None
    assert check([], [{"id": "g-001-01", "amended_fields": {"title": "x"}}]) is None
