""": malformed_structured_error rejects ANY string for structured fields."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _goal_fields import (
    GOAL_STRUCTURED_FIELDS,
    _STRUCTURED_OBJECT_FIELDS,
    malformed_structured_error,
)


def test_prose_string_for_blocked_by_refused():
    """A bare prose string (not bracket-starting) must be refused."""
    err = malformed_structured_error("blocked_by", "g-374-16985 waiting on X")
    assert err is not None, "prose string for blocked_by must be refused"
    assert "STRING" in err, "error message must name the type"


def test_json_starting_string_for_blocked_by_refused():
    """A string that looks like JSON but is double-encoded must be refused."""
    err = malformed_structured_error("blocked_by", '["g-374-16985"]')
    assert err is not None, "double-encoded JSON string must be refused"


def test_valid_list_for_blocked_by_accepted():
    """A proper list must pass through."""
    err = malformed_structured_error("blocked_by", ["g-374-16985"])
    assert err is None, "valid list for blocked_by must be accepted"


def test_empty_list_for_blocked_by_accepted():
    """An empty list is valid."""
    err = malformed_structured_error("blocked_by", [])
    assert err is None, "empty list must be accepted"


def test_none_for_structured_field_accepted():
    """None is acceptable (absent field semantics)."""
    err = malformed_structured_error("blocked_by", None)
    assert err is None, "None must be accepted"


def test_prose_string_for_verification_refused():
    """A prose string for an object field must be refused."""
    err = malformed_structured_error("verification", "I will verify manually")
    assert err is not None, "prose string for verification must be refused"


def test_valid_dict_for_verification_accepted():
    """A proper dict must pass through."""
    err = malformed_structured_error("verification", {"outcomes": ["test passes"]})
    assert err is None, "valid dict for verification must be accepted"


def test_int_for_structured_field_accepted():
    """Numbers are not strings, so they pass (semantic check happens elsewhere)."""
    err = malformed_structured_error("blocked_by", 42)
    assert err is None, "int must be accepted (type check is elsewhere)"


def test_structured_fields_are_all_strings_checked():
    """Every field in GOAL_STRUCTURED_FIELDS should be checked for string type."""
    # Spot-check a few known fields
    for field in ["blocked_by", "verification", "fire_when", "closure_stands"]:
        assert field in GOAL_STRUCTURED_FIELDS, f"{field} should be in GOAL_STRUCTURED_FIELDS"
        err = malformed_structured_error(field, "test string")
        assert err is not None, f"string for {field} must be refused"


def test_structured_object_fields_are_subset():
    """_STRUCTURED_OBJECT_FIELDS should be a subset of GOAL_STRUCTURED_FIELDS."""
    assert _STRUCTURED_OBJECT_FIELDS.issubset(GOAL_STRUCTURED_FIELDS), \
        "_STRUCTURED_OBJECT_FIELDS must be a subset"


if __name__ == "__main__":
    test_prose_string_for_blocked_by_refused()
    test_json_starting_string_for_blocked_by_refused()
    test_valid_list_for_blocked_by_accepted()
    test_empty_list_for_blocked_by_accepted()
    test_none_for_structured_field_accepted()
    test_prose_string_for_verification_refused()
    test_valid_dict_for_verification_accepted()
    test_int_for_structured_field_accepted()
    test_structured_fields_are_all_strings_checked()
    test_structured_object_fields_are_subset()
    print("All structured-type tests passed.")