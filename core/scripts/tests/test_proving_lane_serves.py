"""test_proving_lane_serves.py -- the filing-time proving-lane advisory ().

Covers gates/proving_lane_serves.py against fixture worlds under tmp_path (no
live world, no daemon):
  * a goal filed into an OPEN outcome's proven_by lane with NO serves_outcome
    warns, naming the outcome id and the lane
  * the same goal WITH serves_outcome (string or list) is silent
  * a goal in a NON-proving lane is silent
  * an ABSENT / UNREADABLE / EMPTY ledger is inert (never warns, never raises)
  * the selector is untouched: outcome_alignment still lifts by membership
    (this is design C -- the warning branch, not a ranking change)
Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_proving_lane_serves.py -q
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

pls = importlib.import_module("gates.proving_lane_serves")

ACCEPTANCE = "Observed twice unprompted in normal operation."


def _ledger(level="instructed", required="organic", proven_by=("asp-901",), **extra):
    oc = {"id": "oc-001", "statement": "A fixture capability is demonstrated end to end.",
          "serves": "Fixture vision line.", "required_level": required, "level": level,
          "acceptance": ACCEPTANCE, "proven_by": list(proven_by), "gates": [],
          "depends_on": [],
          "evidence": [{"date": "2026-12-01", "ref": "g-901-01", "level": "instructed",
                        "note": "directed run"}],
          "updated": "2026-12-05"}
    oc.update(extra)
    return {"outcomes": [oc]}


def _write_ledger(world: Path, doc) -> Path:
    p = world / "knowledge" / "outcomes.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False),
                 encoding="utf-8")
    return p


def _goal(gid, **extra):
    g = {"id": gid, "title": f"goal {gid}", "status": "pending",
         "participants": ["agent"], "category": "framework-infrastructure",
         "priority": "MEDIUM"}
    g.update(extra)
    return g


# ── the warning fires ─────────────────────────────────────────────────────────

def test_proving_lane_goal_without_serves_outcome_warns(tmp_path):
    _write_ledger(tmp_path, _ledger())
    r = pls.evaluate(_goal("g-901-99"), asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is True
    assert r["outcomes"] == ["oc-001"]
    assert "oc-001" in r["message"] and "asp-901" in r["message"]
    assert "proving lane" in r["message"]


def test_serves_outcome_string_silences(tmp_path):
    _write_ledger(tmp_path, _ledger())
    r = pls.evaluate(_goal("g-901-99", serves_outcome="oc-001"),
                     asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is False


def test_serves_outcome_list_silences(tmp_path):
    _write_ledger(tmp_path, _ledger())
    r = pls.evaluate(_goal("g-901-99", serves_outcome=["oc-001", "oc-002"]),
                     asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is False


def test_serves_outcome_naming_a_different_outcome_still_warns(tmp_path):
    _write_ledger(tmp_path, _ledger())
    r = pls.evaluate(_goal("g-901-99", serves_outcome="oc-999"),
                     asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is True


# ── no warning where none is owed ─────────────────────────────────────────────

def test_non_proving_lane_is_silent(tmp_path):
    _write_ledger(tmp_path, _ledger(proven_by=("asp-901",)))
    r = pls.evaluate(_goal("g-902-01"), asp_id="asp-902", world_dir=tmp_path)
    assert r["warned"] is False


def test_closed_outcome_lane_is_silent(tmp_path):
    # level raised to required_level => the outcome is no longer OPEN.
    _write_ledger(tmp_path, _ledger(level="organic", required="organic"))
    r = pls.evaluate(_goal("g-901-99"), asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is False


def test_absent_ledger_is_inert(tmp_path):
    r = pls.evaluate(_goal("g-901-99"), asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is False
    assert r["basis"] == "ledger-absent"


def test_unreadable_ledger_is_inert(tmp_path):
    _write_ledger(tmp_path, "outcomes: [ {id: oc-001, proven_by: [asp-901]\n")
    r = pls.evaluate(_goal("g-901-99"), asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is False
    assert r["basis"] == "ledger-unreadable"


def test_empty_ledger_is_inert(tmp_path):
    _write_ledger(tmp_path, {"outcomes": []})
    r = pls.evaluate(_goal("g-901-99"), asp_id="asp-901", world_dir=tmp_path)
    assert r["warned"] is False


def test_queue_mismatch_is_silent(tmp_path):
    # The outcome lives in the agent queue; a world filing does not match it.
    _write_ledger(tmp_path, _ledger(queue="agent"))
    r = pls.evaluate(_goal("g-901-99"), asp_id="asp-901", world_dir=tmp_path,
                     source="world")
    assert r["warned"] is False


def test_missing_asp_id_or_world_dir_is_silent(tmp_path):
    _write_ledger(tmp_path, _ledger())
    assert pls.evaluate(_goal("g-901-99"), asp_id="", world_dir=tmp_path)["warned"] is False
    assert pls.evaluate(_goal("g-901-99"), asp_id="asp-901", world_dir=None)["warned"] is False


# ── the selector is untouched (design C, not a ranking change) ────────────────

def test_selector_lift_still_keys_on_membership(tmp_path):
    """Design C leaves the selector alone: outcome_alignment_raw still adds
    prove_weight by LANE MEMBERSHIP, so a proving-lane goal is lifted whether
    or not it carries serves_outcome. This test pins that the advisory did NOT
    change ranking."""
    _SAVED_AGENT = os.environ.get("MIND_AGENT")
    os.environ.setdefault("MIND_AGENT", "alpha")
    try:
        gs = importlib.import_module("goal-selector")
        # state is a plain lane map, keyed by queue (test_outcome_ledger.py
        # pattern), NOT a disk read. Membership decides the lift, not serves_outcome: both goals
        # sit in lane asp-901 and both are lifted by +5.0, even the one the
        # advisory would warn about. The advisory warns; the selector still lifts.
        st = {"lanes": {"world": {"prove": {"asp-901": ["oc-001"]}, "gate": {}}}}
        cfg = {"enabled": True, "prove_weight": 5.0, "gate_penalty": 1.5}
        v_with, reason = gs.outcome_alignment_raw(_goal("g-901-a"), "asp-901",
                                                  state=st, config=cfg)
        v_without, _ = gs.outcome_alignment_raw(
            _goal("g-901-b", serves_outcome="oc-001"), "asp-901",
            state=st, config=cfg)
        assert v_with == 5.0 and v_without == 5.0
        assert reason == "proves oc-001 (+5)"
    finally:
        if _SAVED_AGENT is None:
            os.environ.pop("MIND_AGENT", None)
        else:
            os.environ["MIND_AGENT"] = _SAVED_AGENT


def test_advisory_does_not_import_selector():
    """The advisory is a filing-path warning; it must not import the selector.
    Design C: the selector is untouched, so the advisory source must carry no
    selector import (prose mentions are fine -- check imports only)."""
    src = Path(pls.__file__).read_text(encoding="utf-8")
    assert "import goal-selector" not in src
    assert "import goal_selector" not in src
    assert "from goal-selector" not in src
    assert "from goal_selector" not in src