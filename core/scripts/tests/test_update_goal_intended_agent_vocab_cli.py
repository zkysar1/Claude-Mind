"""CLI half of the intended_agent UPDATE-path refusal ().

Daemon half: mind_api/tests/test_update_goal_intended_agent_vocab.py. The CLI lane
(core/scripts/aspirations.py::cmd_update_goal) carries the same field-scoped
refusal (guard-547), so the two writers cannot disagree on what is stored.
"""
import argparse
import pathlib
import sys

import pytest

_CORE = pathlib.Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

import aspirations  # noqa: E402
import gates.intended_agent_vocab as iav  # noqa: E402


@pytest.fixture(autouse=True)
def _roster(monkeypatch):
    monkeypatch.setattr(iav, "_resolve_roster", lambda: ("foxtrot", "bravo"))


def _args(value):
    return argparse.Namespace(goal_id="g-000-01", field="intended_agent",
                              value=value, source="world")


@pytest.mark.parametrize("bad", ['"foxtrot"', "foxtrott", "reducer"])
def test_cli_refuses_off_vocabulary_value(bad, capsys):
    with pytest.raises(SystemExit) as ei:
        aspirations.cmd_update_goal(_args(bad))
    assert ei.value.code == 1
    err = capsys.readouterr().err
    assert "intended_agent" in err and "g-000-01" in err


def test_cli_gate_sits_before_the_store_write():
    """The refusal must precede any lock or store access: a refused write costs no I/O."""
    text = (_CORE / "aspirations.py").read_text(encoding="utf-8")
    start = text.index("def cmd_update_goal(")
    body = text[start:]
    gate = body.index('field == "intended_agent"')
    for later in ("acquire_lock(", "read_jsonl(LIVE_PATH)"):
        pos = body.find(later)
        assert pos == -1 or gate < pos, f"{later} precedes the intended_agent gate"


@pytest.mark.parametrize("clearing", ["null", ""])
def test_cli_clearing_never_reaches_the_vocabulary_check(clearing, monkeypatch, tmp_path):
    """Clearing is the unstick path: the gate must not evaluate it. The call may still
    exit later (no such goal in this fixture); only the gate's silence is asserted.
    The store is the test's own: this call gets past the gate, so it takes the store's lock."""
    seen = []
    (tmp_path / "aspirations.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(aspirations, "LIVE_PATH", tmp_path / "aspirations.jsonl")
    monkeypatch.setattr(aspirations, "ARCHIVE_PATH", tmp_path / "aspirations-archive.jsonl")
    monkeypatch.setattr(aspirations, "_intended_agent_vocab_evaluate",
                        lambda goal, **kw: seen.append(goal) or {"would_block": True, "message": "x"})
    with pytest.raises(SystemExit) as ei:
        aspirations.cmd_update_goal(_args(clearing))
    assert seen == [], "the vocabulary check ran on a clearing write"
    assert ei.value.code == 1  # the missing-goal exit, not the gate's message path
    assert (tmp_path / "aspirations.jsonl").read_text(encoding="utf-8") == ""
