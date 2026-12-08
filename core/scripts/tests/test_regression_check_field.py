"""test_regression_check_field.py -- lesson admission gate.

`regression_check` is an optional field on guardrails and reasoning-bank entries.
reflect-on-outcome's Lesson regression check writes it when a new lesson has been
tried against past solved goals of its category before it is saved (FGSE, arXiv
2611.14326: test a lesson on archived solved cases before committing it). It lives
in two hand-kept-in-sync validators -- the daemon's (mind_api/src/store_registry.py)
and the CLI's (core/scripts/reasoning-bank.py) -- so this pins, for BOTH:

  * the name is allowlisted on guardrails (the strict store) and NOT defaulted,
    so old records stay byte-identical;
  * absent and null validate (every record written before the gate);
  * each well-formed verdict validates, and each malformed shape is refused
    loudly rather than coerced;
  * the unknown-field gate is still live (negative control);
  * the two validators agree case by case.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mind_api.src import store_registry as daemon  # noqa: E402

# Same env stash/restore as test_guard_enforced_by_field.py (guard-588).
_ORIG_MIND_WORLD = os.environ.get("MIND_WORLD")
_ORIG_MIND_AGENT = os.environ.get("MIND_AGENT")
os.environ["MIND_WORLD"] = tempfile.mkdtemp(prefix="regression-check-test-")
os.environ.pop("MIND_AGENT", None)

_spec = importlib.util.spec_from_file_location("reasoning_bank", CORE_SCRIPTS / "reasoning-bank.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

if _ORIG_MIND_WORLD is not None:
    os.environ["MIND_WORLD"] = _ORIG_MIND_WORLD
elif "MIND_WORLD" in os.environ:
    del os.environ["MIND_WORLD"]
if _ORIG_MIND_AGENT is not None:
    os.environ["MIND_AGENT"] = _ORIG_MIND_AGENT


def _guard(**extra):
    rec = {
        "id": "guard-900",
        "rule": "Never do X without first doing Y.",
        "category": "framework",
        "trigger_condition": "before doing X",
        "source": "g-000-00",
        "status": "active",
    }
    rec.update(extra)
    return rec


def _rb(**extra):
    rec = {
        "id": "rb-900",
        "title": "Do Y before X",
        "type": "failure",
        "category": "framework",
        "content": "X failed when Y was skipped.",
        "applies_to": "framework",
        "status": "active",
    }
    rec.update(extra)
    return rec


VALIDATORS = {
    "daemon-guard": (lambda r: daemon.validate_guard_record(None, r), _guard),
    "cli-guard": (lambda r: cli.validate_guard_record(r), _guard),
    "daemon-rb": (lambda r: daemon.validate_rb_record(None, r), _rb),
    "cli-rb": (lambda r: cli.validate_rb_record(r), _rb),
}

VALID = [
    {"verdict": "pass", "checked": 5},
    {"verdict": "pass", "checked": 3, "cases": ["exp-g-001-01", "exp-g-001-02", "exp-g-001-03"]},
    {"verdict": "narrowed", "checked": 4, "narrowed_for": ["exp-g-002-07"]},
    {"verdict": "no_cases", "checked": 0},
]

INVALID = [
    "pass",
    ["pass"],
    {"checked": 3},
    {"verdict": "maybe", "checked": 3},
    {"verdict": "pass", "checked": -1},
    {"verdict": "pass", "checked": True},
    {"verdict": "pass", "checked": "3"},
    {"verdict": "pass", "checked": 0},
    {"verdict": "no_cases", "checked": 2},
    {"verdict": "narrowed", "checked": 2},
    {"verdict": "narrowed", "checked": 2, "narrowed_for": []},
    {"verdict": "pass", "checked": 2, "cases": "exp-g-001-01"},
    {"verdict": "pass", "checked": 2, "cases": [1, 2]},
    {"verdict": "pass", "checked": 2, "harmed": ["exp-g-001-01"]},
]


@pytest.mark.parametrize("name", sorted(VALIDATORS))
def test_absent_and_null_validate(name):
    validate, base = VALIDATORS[name]
    validate(base())
    validate(base(regression_check=None))


@pytest.mark.parametrize("name", sorted(VALIDATORS))
@pytest.mark.parametrize("value", VALID, ids=[v["verdict"] + str(i) for i, v in enumerate(VALID)])
def test_valid_shapes_accepted_unchanged(name, value):
    validate, base = VALIDATORS[name]
    rec = base(regression_check=dict(value))
    validate(rec)
    assert rec["regression_check"] == value


@pytest.mark.parametrize("name", sorted(VALIDATORS))
@pytest.mark.parametrize("value", INVALID, ids=[f"bad{i}" for i in range(len(INVALID))])
def test_invalid_shapes_refused(name, value):
    validate, base = VALIDATORS[name]
    with pytest.raises(ValueError, match="regression_check"):
        validate(base(regression_check=value))


def test_allowlisted_without_default_on_guardrails():
    for mod in (daemon, cli):
        assert "regression_check" in mod.GUARD_KNOWN_FIELDS
        assert "regression_check" not in mod.GUARD_DEFAULT_FIELDS
        assert "regression_check" not in mod.RB_DEFAULT_FIELDS


@pytest.mark.parametrize("validate", [
    lambda r: daemon.validate_guard_record(None, r),
    lambda r: cli.validate_guard_record(r),
], ids=["daemon", "cli"])
def test_unknown_field_gate_still_live(validate):
    with pytest.raises(ValueError, match="Unknown field"):
        validate(_guard(regression_checks={"verdict": "pass", "checked": 1}))


def test_validators_agree():
    assert daemon.REGRESSION_CHECK_VERDICTS == cli.REGRESSION_CHECK_VERDICTS
    assert daemon._REGRESSION_CHECK_KEYS == cli._REGRESSION_CHECK_KEYS
    for value in VALID + INVALID:
        outcomes = []
        for validate in (lambda r: daemon.validate_guard_record(None, r),
                         lambda r: cli.validate_guard_record(r)):
            try:
                validate(_guard(regression_check=value))
                outcomes.append("ok")
            except ValueError:
                outcomes.append("refused")
        assert outcomes[0] == outcomes[1], value
