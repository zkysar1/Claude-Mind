""" — update-goal refuses broken JSON for a list or object field.

Both value encoders (the heredoc-free `-c` program in aspirations-update-goal.sh
and aspirations.py::parse_value) keep the raw string when a value opening with
{ or [ does not parse. For a list or object field that stored a typo as text
while the write reported success. The daemon gate is the live path; the wrapper
and the CLI twin call the same helper.
"""
import json
import os
import pathlib
import subprocess
import sys

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "core" / "scripts"
for _p in (str(_REPO / "mind_api"), str(_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.endpoints.aspirations_write import _run_update_goal_gates  # noqa: E402
from _goal_fields import (  # noqa: E402
    GOAL_KNOWN_FIELDS, GOAL_STRUCTURED_FIELDS, malformed_structured_error)

_TEXT = "[appended:alpha-note] a note that opens with a bracket and is not JSON"


class _StubPaths:
    project_root = pathlib.Path(".")
    world = pathlib.Path(".")
    agent_name = "test-agent"


class _StubCtx:
    paths = _StubPaths()
    headers: dict = {}


def test_every_structured_field_is_a_known_goal_field():
    assert GOAL_STRUCTURED_FIELDS - GOAL_KNOWN_FIELDS == set()


@pytest.mark.parametrize("field,value", [
    ("verification", '{"outcomes": ["a",]}'),
    ("verification", '{"outcomes": ["a"]'),
    ("tags", '["a", "b"'),
    ("blocked_by", "[g-001-01]"),
    ("participants", "  ['agent']"),
    ("blocker_ref", '{"type": "x",'),
    ("tags", '["double", "encoded"]'),
])
def test_daemon_refuses_json_looking_text_on_a_structured_field(field, value):
    resp, ref, cap = _run_update_goal_gates(_StubCtx(), "g-000-01", field, value)
    assert resp is not None and resp.status == 400
    assert "malformed_structured_value" in str(resp.body)
    assert field in str(resp.body)
    assert ref is None and cap is None


@pytest.mark.parametrize("field,value", [
    ("tags", ["a", "b"]),
    ("blocked_by", []),
    ("progress_note", _TEXT),
    ("description", "{braces} that are prose"),
    ("origin_signal", '{"not": '),
])
def test_helper_and_gate_leave_valid_values_and_text_fields_alone(field, value):
    assert malformed_structured_error(field, value) is None


@pytest.mark.parametrize("field,value", [
    ("tags", ["a", "b"]),
    ("blocked_by", []),
])
def test_daemon_gate_passes_a_decoded_list(field, value):
    resp, _ref, _cap = _run_update_goal_gates(_StubCtx(), "g-000-01", field, value)
    assert resp is None


def _wrapper_encoder_source():
    text = (_SCRIPTS / "aspirations-update-goal.sh").read_text(encoding="utf-8")
    start = text.index("ENCODED_VALUE=$(printf")
    body = text.index("-c '", start) + len("-c '")
    return text[body:text.index("\n')\n", body)]


def _encode(field, value):
    env = dict(os.environ, MIND_NOTE_FIELD=field, MIND_SCRIPTS_DIR=str(_SCRIPTS),
               MIND_NOTE_STAMP="", MIND_COMPANION_NOTE="",
               MIND_COMPANION_LEDGER_EVIDENCE="", MIND_COMPANION_LEDGER_VERDICT="")
    return subprocess.run([sys.executable, "-c", _wrapper_encoder_source()],
                          input=value, capture_output=True, text=True, env=env,
                          timeout=60)


def test_wrapper_encoder_refuses_broken_json_and_prints_nothing():
    run = _encode("verification", '{"outcomes": ["a",]}')
    assert run.returncode != 0
    assert run.stdout == ""
    assert "malformed_structured_value" in run.stderr
    assert "JSON error" in run.stderr


def test_wrapper_encoder_keeps_a_bracket_opening_text_value():
    run = _encode("progress_note", _TEXT)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == _TEXT


def test_wrapper_encoder_round_trips_a_valid_object():
    value = {"outcomes": ["a"], "checks": []}
    run = _encode("verification", json.dumps(value))
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == value


def test_cli_twin_refuses_before_touching_the_store(capsys, monkeypatch, tmp_path):
    import argparse
    import aspirations
    # With the refusal removed the call runs on into the store: keep it in tmp.
    monkeypatch.setattr(aspirations, "LIVE_PATH", tmp_path / "aspirations.jsonl")
    args = argparse.Namespace(goal_id="g-000-01", field="tags", value='["a",')
    with pytest.raises(SystemExit) as exc:
        aspirations.cmd_update_goal(args)
    assert exc.value.code == 1
    assert "malformed_structured_value" in capsys.readouterr().err
