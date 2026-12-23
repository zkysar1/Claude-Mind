"""Pins the fidelity line verify-preflight gained in : the close-review
entity diff, run at close time, so a closer sees a missing source entity IMMEDIATELY
instead of two days later at review.

The things that must not change are pinned here:

- The fidelity line CALLS the review-time engine, never a second copy. It imports
  close-review-verdict.source_fidelity and close-review-inputs.source_text by path,
  so there is ONE entity extractor (outcome 3). The test asserts the check reads the
  same source the review builds and the same diff the review computes.
- A closing note that OMITS one source entity FAILs, listing that entity verbatim
  (outcome 1). "OMITS" is the founding incident's defect, so the FAIL is mechanical:
  the diff says missing, the check says FAIL, the id is named in the finding.
- A fidelity FAIL FAILS Q1 too (outcome 1, "a SKIPPED is not a pass" applies to the
  overall verdict; a FAIL is a FAIL): derive_q1 folds the fidelity state in.
- The inputs cannot be built (no goal record, no artifact text, unreadable summary
  file): the line reads SKIPPED with a reason, never PASS (outcome 1).
- MUTATION-PROOF (outcome 2): when the check stops calling the engine and hard-codes
  a PASS, a note that omits a source entity no longer FAILs — this test goes red.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location("verify_preflight", CORE_SCRIPTS / "verify-preflight.py")
vp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vp)

GOAL_ID = "g-306-761"
# Two source entities: a goal-family id and a guard id, both enumerated in the source
# and both expected to appear in the closing note.
SOURCE_ENTITIES = ("g-115-999", "guard-777")
FULL_NOTE = (
    "OUTCOME 1: MET — the fidelity line runs at close time, per g-115-999 and guard-777. "
    "OUTCOME 2: MET — the test is mutation-proof. Source: core/scripts/verify-preflight.py."
)
# The same note with  dropped: one source entity is now missing.
OMITTED_NOTE = (
    "OUTCOME 1: MET — the fidelity line runs at close time, per guard-777. "
    "OUTCOME 2: MET — the test is mutation-proof. Source: core/scripts/verify-preflight.py."
)


def _goal(**over):
    """A goal record shaped like close-review-gate.load_goal returns: the source the
    review builds is close-review-inputs.source_text(goal)."""
    rec = {
        "id": GOAL_ID,
        "title": "Add a fidelity line to verify-preflight",
        # The source must enumerate the entities the closing note is expected to answer:
        # the description is what close-review-inputs.source_text folds into the source.
        "description": ("Run the close-review entity diff at close time. The founding "
                        "incident is g-115-999 and the guardrail is guard-777."),
        "verification": {
            "outcomes": [
                "the fidelity line PASSes when the diff reads missing none",
                "a test feeds a note omitting one source entity and FAILs",
            ],
            "checks": [],
        },
        "outcome_note": "",
    }
    rec.update(over)
    return rec


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def engine(monkeypatch):
    """Wire check_fidelity's two path-loaders to the REAL close-review modules, so the
    check runs the real source_fidelity against a goal record this test controls.
    Returns (vp, gate_stub, cri_stub) where gate_stub.load_goal returns the record."""
    crv = _load("crv_for_preflight_fidelity", CORE_SCRIPTS / "close-review-verdict.py")
    cri = _load("cri_for_preflight_fidelity", CORE_SCRIPTS / "close-review-inputs.py")
    box = {"goal": _goal()}

    class GateStub:
        def load_goal(self, goal_id, source):
            return box["goal"]

    monkeypatch.setattr(vp, "_crv", lambda: crv)
    monkeypatch.setattr(vp, "_cri", lambda: cri)
    monkeypatch.setattr(vp, "_gate", lambda: GateStub())
    return vp, box, crv, cri


def test_a_note_with_every_source_entity_passes(engine):
    vp, box, _crv, _cri = engine
    box["goal"]["outcome_note"] = FULL_NOTE
    v = vp.check_fidelity(GOAL_ID, "world", None, vp.run_script)
    assert v["state"] == vp.PASS, v
    assert v["findings"] == []


def test_a_note_omitting_one_source_entity_fails_and_names_it(engine, tmp_path):
    """Outcome 2's fixture: a closing note that omits one source entity FAILs, and the
    finding names that entity verbatim. The artifact is the --summary-file (what a
    worker's Phase 3.9 narrative holds); the record's outcome_note stays empty."""
    vp, box, _crv, _cri = engine
    box["goal"]["outcome_note"] = ""  # no note on the record: the summary file is the artifact
    note = tmp_path / "closure-note.md"
    note.write_text(OMITTED_NOTE, encoding="utf-8")
    v = vp.check_fidelity(GOAL_ID, "world", str(note), vp.run_script)
    assert v["state"] == vp.FAIL, v
    # The missing entity is named in the finding, verbatim (the whole lesson of the
    # founding incident: a count conceals the defect).
    assert any("g-115-999" in f for f in v["findings"]), v["findings"]
    assert v["data"]["missing"] == ["g-115-999"]


def test_a_fidelity_fail_fails_q1(engine):
    """Outcome 1: a fidelity FAIL is not merely reported, it fails Q1, so a closer who
    lets it through cannot record a Q1 pass. derive_q1 folds the fidelity state in."""
    vp, _box, _crv, _cri = engine
    ce = {"check": "closure-evidence", "state": vp.PASS, "summary": "ok", "findings": [],
          "remedy": None, "data": {}}
    art = {"check": "artifact", "state": vp.PASS, "summary": "ok", "findings": [],
           "remedy": None, "data": {"paths": ["x"]}}
    ps = {"check": "positive-state", "state": vp.PASS, "summary": "ok", "findings": [],
          "remedy": None, "data": {}}
    fid_fail = {"check": "fidelity", "state": vp.FAIL, "summary": "1 missing", "findings": [],
                "remedy": None, "data": {"missing": ["g-115-999"]}}
    q1 = vp.derive_q1(ce, art, ps, fid_fail)
    assert q1["state"] == vp.FAIL, q1
    assert "fidelity" in q1["summary"], q1["summary"]


def test_no_artifact_text_reads_skipped_never_pass(engine, tmp_path):
    """Outcome 1: when the inputs cannot be built, the line reads SKIPPED with a reason.
    A record with no outcome_note and no --summary-file has no artifact to diff."""
    vp, box, _crv, _cri = engine
    box["goal"]["outcome_note"] = ""
    v = vp.check_fidelity(GOAL_ID, "world", None, vp.run_script)
    assert v["state"] == vp.SKIPPED, v
    assert "NOT a pass" in v["summary"], v


def test_an_unreadable_summary_file_reads_skipped(engine, tmp_path):
    vp, box, _crv, _cri = engine
    box["goal"]["outcome_note"] = ""
    v = vp.check_fidelity(GOAL_ID, "world", str(tmp_path / "no-such-file.md"), vp.run_script)
    assert v["state"] == vp.SKIPPED, v


def test_the_check_calls_the_engine_not_a_second_copy(engine, monkeypatch):
    """Outcome 3: the fidelity line CALLS close-review-verdict.source_fidelity and
    close-review-inputs.source_text — one extractor, one source builder. A spy that
    records the call proves the check reaches the engine, so removing the call (or a
    second hand-rolled diff) is what a future change must not do."""
    vp, box, crv, cri = engine
    calls = {"source_text": 0, "source_fidelity": 0}

    real_source_text, real_fidelity = cri.source_text, crv.source_fidelity

    def spy_source_text(goal):
        calls["source_text"] += 1
        return real_source_text(goal)

    def spy_fidelity(*a, **k):
        calls["source_fidelity"] += 1
        return real_fidelity(*a, **k)

    monkeypatch.setattr(cri, "source_text", spy_source_text)
    monkeypatch.setattr(crv, "source_fidelity", spy_fidelity)
    box["goal"]["outcome_note"] = FULL_NOTE
    vp.check_fidelity(GOAL_ID, "world", None, vp.run_script)
    assert calls["source_text"] == 1, calls
    assert calls["source_fidelity"] == 1, calls


def test_one_entity_extractor_over_the_fidelity_path():
    """Outcome 3, the static half: the entity extractor (named_entities) is defined once
    and reached through ONE module. verify-preflight must not keep a second copy."""
    # The single extractor lives in goal_close_risk_tier; close-review-verdict imports it.
    crv_src = (CORE_SCRIPTS / "close-review-verdict.py").read_text(encoding="utf-8")
    assert "from goal_close_risk_tier import named_entities" in crv_src
    # verify-preflight.py must not re-define named_entities; it reaches source_fidelity
    # through the loaded module instead.
    vp_src = (CORE_SCRIPTS / "verify-preflight.py").read_text(encoding="utf-8")
    assert "def named_entities" not in vp_src, "verify-preflight must not keep a second extractor"
    assert "source_fidelity" in vp_src, "the fidelity check must call source_fidelity"
    assert "check_fidelity" in vp_src