""" follow-up: the bulk aspiration add refuses a string for a structured goal field.

Commit 6fd0fc01d added the structured-field shape check to the single-goal add
(_add_goal_once), the update gates and the CLI validate_aspiration. The live bulk
path, POST /v1/aspirations/add (aspirations-add.sh), validates embedded goals with
_validate_aspiration, which was left out, so a goal born inside a new aspiration
could still store blocked_by="g-374-16985 waiting on X" verbatim (RSI desk,
2026-12-13). The read side wraps that string as one dependency id that matches
nothing, so the dependency never resolves and nothing says so.
"""
import pathlib
import sys

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "core" / "scripts"
for _p in (str(_REPO / "mind_api"), str(_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.endpoints.aspirations_write import _validate_aspiration  # noqa: E402


def _asp(**goal_fields):
    goal = {
        "title": "Bulk-path goal",
        "status": "pending",
        "priority": "MEDIUM",
        "verification": {"outcomes": ["the check passes"], "checks": [], "preconditions": []},
    }
    goal.update(goal_fields)
    return {"title": "Bulk path", "status": "active", "priority": "MEDIUM",
            "archived": False, "goals": [goal]}


@pytest.mark.parametrize("field,value", [
    ("blocked_by", "g-374-16985 waiting on X"),
    ("blocked_by", '["g-374-16985"]'),
    ("blocker_ref", "see g-001-01"),
    ("tags", "infra"),
    ("participants", "agent"),
])
def test_bulk_add_refuses_a_string_for_a_structured_field(field, value):
    with pytest.raises(ValueError, match="malformed_structured_value"):
        _validate_aspiration(_asp(**{field: value}), auto_id=True)


@pytest.mark.parametrize("field,value", [
    ("blocked_by", ["g-374-16985"]),
    ("blocked_by", []),
    ("tags", ["infra"]),
    ("participants", ["agent"]),
])
def test_bulk_add_accepts_list_values(field, value):
    _validate_aspiration(_asp(**{field: value}), auto_id=True)


def test_bulk_add_leaves_text_fields_alone():
    _validate_aspiration(_asp(description="[appended:note] prose that opens with a bracket"),
                         auto_id=True)
