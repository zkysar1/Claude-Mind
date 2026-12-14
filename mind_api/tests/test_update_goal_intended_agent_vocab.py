"""intended_agent is gated on the UPDATE path, not only at the ADD sites ().

THE DEFECT. gates/intended_agent_vocab.py refuses an off-vocabulary value but was
wired at the two ADD sites only, so update-goal wrote a quoted '"foxtrot"' or a
misspelled 'foxtrott' with rc 0. The stored string names nobody, so the goal
routed to no agent (measured 2026-12-12, g-391-138, about 50 minutes).

Same shape as test_update_goal_requires_capability_vocab.py: the check is FIELD
scoped (it evaluates the incoming value as a one-field goal), so a status write on
a legacy carrier never reaches it.
"""
import json
import pathlib
import sys
import tempfile

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
if str(_SRC.parent) not in sys.path:
    sys.path.insert(0, str(_SRC.parent))

_CORE = pathlib.Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from src.endpoints.aspirations_write import _run_update_goal_gates  # noqa: E402
import gates.intended_agent_vocab as iav  # noqa: E402

# A tmp meta dir: never aim the gate's telemetry at the process cwd (see the
# capability-vocab twin test for the measured cost).
_TMP_ROOT = pathlib.Path(tempfile.mkdtemp(prefix="intended-agent-vocab-test-"))


class _StubPaths:
    project_root = _TMP_ROOT
    world = _TMP_ROOT
    meta = _TMP_ROOT
    agent_name = "test-agent"


class _StubCtx:
    paths = _StubPaths()
    headers: dict = {}


@pytest.fixture(autouse=True)
def _roster(monkeypatch):
    monkeypatch.setattr(iav, "_resolve_roster", lambda: ("foxtrot", "bravo", "alpha"))


def _gate(value, field="intended_agent", goal_id="g-000-01"):
    return _run_update_goal_gates(_StubCtx(), goal_id, field, value)


def _body(resp):
    """Response.json() serialises to BYTES; decode explicitly or every content
    assertion passes vacuously against a gate that never fired."""
    if resp is None:
        return {}
    raw = getattr(resp, "body", None)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return raw if isinstance(raw, dict) else {}


@pytest.mark.parametrize("bad", [
    '"foxtrot"',          # the measured case: quotes stored with the name
    "'foxtrot'",
    "foxtrott",           # a misspelling
    "reducer",
    "any",
    "foxtrot bravo",
])
def test_off_vocabulary_value_is_refused(bad):
    resp, _ref, _cap = _gate(bad)
    assert resp is not None, f"{bad!r} was admitted - the gate did not fire"
    assert resp.status == 400
    body = _body(resp)
    assert body.get("error") == "unknown_intended_agent"
    assert body.get("gate") == "intended-agent-vocab"
    assert "intended_agent" in (body.get("detail") or "")


@pytest.mark.parametrize("good", ["foxtrot", "bravo", "either"])
def test_roster_name_and_either_still_write(good):
    resp, _ref, _cap = _gate(good)
    assert _body(resp).get("error") != "unknown_intended_agent"


@pytest.mark.parametrize("clearing", [None, ""])
def test_clearing_stays_open(clearing):
    resp, _ref, _cap = _gate(clearing)
    assert _body(resp).get("error") != "unknown_intended_agent"


def test_other_fields_never_reach_the_gate():
    """A status write on a goal that already carries an off-vocabulary
    intended_agent must still succeed: the check is field-scoped."""
    for f, v in (("status", "in-progress"), ("priority", "HIGH"),
                 ("progress_note", "unsticking this row")):
        resp, _ref, _cap = _gate(v, field=f)
        assert _body(resp).get("error") != "unknown_intended_agent", f


def test_gate_fails_open_when_the_evaluator_raises(monkeypatch):
    import src.endpoints.aspirations_write as aw

    def boom(*a, **kw):
        raise RuntimeError("simulated vocabulary failure")

    monkeypatch.setattr(aw, "_intended_agent_vocab_eval", boom)
    resp, _ref, _cap = _gate("foxtrott")
    assert _body(resp).get("error") != "unknown_intended_agent"


def test_either_only_roster_fails_open(monkeypatch):
    monkeypatch.setattr(iav, "_resolve_roster", lambda: ())
    resp, _ref, _cap = _gate("foxtrott")
    assert _body(resp).get("error") != "unknown_intended_agent"
