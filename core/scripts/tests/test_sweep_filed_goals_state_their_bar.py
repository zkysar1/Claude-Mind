""" (folded into ): a goal a sweep files states the bar it closes against.

The filer of g-115-14880 counted 118 of 119 sweep-filed goals with no verification key, so every close was
graded against nothing. The producer still running is completed-not-committed-sweep.py (_file_investigate); its
goals carry a non-empty verification.outcomes.

Every test drives the filer with a hand-built input; the daemon write is upstream and is covered by the sweep
suites. Anti-vacuity: test_the_predicate_rejects_a_payload_with_no_bar is the positive control, so a builder
that drops the key cannot pass by the predicate being too loose.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_sweep_filed_goals_state_their_bar.py
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cnc = _load("cnc_states_a_bar", "completed-not-committed-sweep.py")


def _states_a_bar(payload):
    """True when the payload carries at least one non-blank outcome under verification.outcomes."""
    ver = payload.get("verification")
    outs = ver.get("outcomes") if isinstance(ver, dict) else None
    return isinstance(outs, list) and bool(outs) and all(isinstance(o, str) and o.strip() for o in outs)


def test_the_predicate_rejects_a_payload_with_no_bar():
    assert not _states_a_bar({"title": "Investigate: x"})
    assert not _states_a_bar({"verification": {"outcomes": []}})
    assert not _states_a_bar({"verification": {"outcomes": ["   "]}})
    assert not _states_a_bar({"verification": {"checks": []}})
    assert _states_a_bar({"verification": {"outcomes": ["a bar"]}})


class _CapturingRT:
    def __init__(self):
        self.bodies = []

    def aspirations_add_goal(self, asp_id, body, source=None):
        self.bodies.append(body)
        return {"id": "g-100-99"}


STRANDED = {"goal_id": "g-100-02", "source": "world", "title": "Some deliverable", "age_hours": 30.0,
            "reason": "stranded_open_pr", "shas_off_default": ["a" * 40],
            "pull_request": {"number": 7, "url": "https://example.invalid/pull/7", "age_hours": 29.0, "state": "OPEN"}}
ABSENT = {"goal_id": "g-100-03", "source": "world", "title": "Another deliverable", "age_hours": 30.0,
          "reason": "commit_absent", "shas_absent_local_only": ["b" * 40]}


@pytest.mark.parametrize("entry", [STRANDED, ABSENT], ids=["stranded-open-pr", "commit-absent"])
def test_an_investigate_goal_states_a_bar_on_both_branches(monkeypatch, entry):
    rt = _CapturingRT()
    monkeypatch.setattr(cnc, "_rt", rt)
    assert cnc._file_investigate(dict(entry)) == "g-100-99"
    assert len(rt.bodies) == 1 and _states_a_bar(rt.bodies[0])
    assert rt.bodies[0]["origin_signal"], "the key was added beside the existing fields, not instead of them"


# : "or its record names why it cannot be" let an ownerless closure pass (). The bar asks
# who lands the deliverable, and keeps a leg for a deliberate abandonment.
OWNER_CLAUSES = (
    "pending or in-progress goal whose own verification outcome is landing it",
    "ask the sequencer order reads whose holder goal stays open",
    "closes as blocked with a blocker reference",
    "deliberately abandoned, the closing note says so",
    "A recorded reason alone does not meet this",
)


@pytest.mark.parametrize("entry", [STRANDED, ABSENT], ids=["stranded-open-pr", "commit-absent"])
def test_the_investigate_bar_needs_an_owner_not_a_recorded_reason(monkeypatch, entry):
    rt = _CapturingRT()
    monkeypatch.setattr(cnc, "_rt", rt)
    assert cnc._file_investigate(dict(entry)) == "g-100-99"
    bar = " ".join(rt.bodies[0]["verification"]["outcomes"])
    assert [c for c in OWNER_CLAUSES if c not in bar] == []
