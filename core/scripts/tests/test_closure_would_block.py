"""Pins the closure would-block observation (): the pure module and its registration.

THE POINT OF THE OBSERVER. A closure-evidence gate refused at the rate a naive
version would have (73 percent, measured 2026-08-06) is overridden by reflex, so
the enforcement decision needs a measured rate on the closes the real gate never
sees: update_goal called directly, and complete_by. This module says what a gate
WOULD refuse there, and it must refuse nothing and touch nothing.

Every would-block assertion below is paired with a control on the same fixture
that must come back the other way (guard-1082): a verdict that blocked everything
would "catch" every bad close while telling the decision nothing.

The daemon half (the call sites, the sweep exclusion, refuses-nothing on the live
path, fail-open) is mind_api/tests/test_closure_would_block_daemon.py. The report
is test_closure_would_block_report.py.
"""
from __future__ import annotations

import json
import pathlib
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
REPO = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from gates import closure_evidence  # noqa: E402
from gates import closure_would_block as cwb  # noqa: E402

TABLE = "OUTCOME 1: MET - 3 files changed. Source: `git diff --stat` printed 3 files\n"
TWO_OUTCOMES = ["first outcome", "second outcome"]


def goal(outcomes=("an outcome",), note=None, **kw):
    g = {"id": "g-000-01", "title": "t", "verification": {"outcomes": list(outcomes)}}
    if note is not None:
        g["outcome_note"] = note
    g.update(kw)
    return g


def obs(g, path=cwb.PATH_UPDATE_GOAL, **kw):
    return cwb.evaluate(g, closure_path=path, **kw)


# ── the verdict ──────────────────────────────────────────────────────────────

def test_a_close_with_outcomes_and_no_note_would_be_blocked_as_no_table():
    r = obs(goal())
    assert r["would_block"] is True
    assert r["no_table"] is True
    assert r["decision_path"] == "would-block:no-table"
    assert (r["has_outcomes"], r["n_outcomes"], r["note_chars"]) == (True, 1, 0)


def test_control_the_same_goal_with_an_evidenced_table_would_pass():
    r = obs(goal(note=TABLE))
    assert r["would_block"] is False
    assert r["no_table"] is False
    assert r["decision_path"] == "would-pass"


def test_a_table_with_a_met_row_that_cites_no_value_is_defective_not_missing():
    r = obs(goal(note="OUTCOME 1: MET.\n"))
    assert r["would_block"] is True
    assert r["no_table"] is False, "a table exists; it is the row that is empty"
    assert r["decision_path"] == "would-block:defective-table"
    assert r["n_problems"] >= 1


def test_a_not_met_row_past_the_declared_outcomes_is_judged_on_its_carrier_phrase():
    """:  declared one outcome and closed with a second, NOT MET row naming no
    'deferred to'. The observer runs the same structural half, so it counts that close."""
    table = TABLE + "\nOUTCOME 2: NOT MET - acceptance not banked. Residual carried by g-115-9999.\n"
    r = obs(goal(note=table))
    assert (r["would_block"], r["decision_path"]) == (True, "would-block:defective-table")
    # Control: the same row with its deferral passes, and the carrier is still not looked up.
    assert obs(goal(note=table.replace("Residual carried by", "Deferred to")))["would_block"] is False


def test_every_outcome_needs_its_own_row():
    one_of_two = goal(outcomes=TWO_OUTCOMES, note=TABLE)
    both = goal(outcomes=TWO_OUTCOMES,
                note=TABLE + "\nOUTCOME 2: MET - 5 rows written. Source: `wc -l out.txt` printed 5\n")
    assert obs(one_of_two)["would_block"] is True
    assert obs(both)["would_block"] is False


def test_a_not_met_row_must_name_a_carrier_but_the_carrier_is_not_looked_up():
    bare = goal(note="OUTCOME 1: NOT MET - not done yet\n")
    deferred = goal(note="OUTCOME 1: NOT MET - not done yet; deferred to g-115-9999\n")
    assert obs(bare)["would_block"] is True
    # No store query on the write path: a named carrier passes whether or not it is live.
    assert obs(deferred)["would_block"] is False


def test_a_goal_with_no_verification_outcomes_is_never_blocked():
    for g in ({"id": "g-000-02"}, {"id": "g-000-02", "verification": {"outcomes": []}},
              {"id": "g-000-02", "verification": None}):
        r = obs(g)
        assert (r["would_block"], r["has_outcomes"], r["decision_path"]) == (False, False, "no-outcomes")


def test_a_recurring_cycle_close_is_judged_as_a_one_shot_close():
    cycle = goal(recurring=True)
    # The real evaluator waves a recurring goal through, which is why complete_by
    # cycles were never measured. Control: it does, on the very same record.
    assert closure_evidence.evaluate(cycle, "")["decision"] == "noop"
    r = obs(cycle, path=cwb.PATH_COMPLETE_BY)
    assert r["would_block"] is True and r["recurring"] is True
    assert r["closure_path"] == cwb.PATH_COMPLETE_BY
    assert obs(goal(recurring=True, note=TABLE), path=cwb.PATH_COMPLETE_BY)["would_block"] is False


def test_the_input_goal_is_not_mutated():
    g = goal(recurring=True)
    before = json.dumps(g, sort_keys=True)
    obs(g, path=cwb.PATH_COMPLETE_BY)
    assert json.dumps(g, sort_keys=True) == before, "recurring must be neutralised on a copy"


def test_a_non_string_note_reads_as_no_note():
    r = obs(goal(note=["not", "text"]))
    assert r["note_chars"] == 0 and r["would_block"] is True


# ── the dimensions the first measurement said matter ─────────────────────────

def test_hypothesis_and_origin_dimensions_are_structural_fields_of_the_record():
    r = obs(goal(hypothesis_id="2026-10-18_x", origin_signal="pending_question:abc-123"))
    assert (r["hypothesis_goal"], r["origin_kind"]) == (True, "pending_question")
    plain = obs(goal())
    assert (plain["hypothesis_goal"], plain["origin_kind"]) == (False, "")


def test_closer_role_is_recorded_as_sent_lowercased_and_bounded():
    assert obs(goal(), closer_role=" Worker ")["closer_role"] == "worker"
    assert obs(goal(), closer_role=None)["closer_role"] == ""
    assert len(obs(goal(), closer_role="x" * 80)["closer_role"]) == 16


# ── who closed it ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("claim_sid, request_sid, expected", [
    ("sid-a", "sid-a", "holder"),
    ("sid-a", " sid-a ", "holder"),
    ("sid-a", "sid-b", "non_holder"),        # a sweep or another session closing it
    ("sid-a", None, "non_holder"),           # a claim exists and the caller named no session
    ("sid-a", "", "non_holder"),
    (None, "sid-a", "unattributed"),         # no claim session on the record
    ("", "sid-a", "unattributed"),
    (None, None, "unattributed"),
])
def test_population_is_read_off_the_claim(claim_sid, request_sid, expected):
    g = goal()
    if claim_sid is not None:
        g["claimed_by_sid"] = claim_sid
    assert cwb.population(g, request_sid) == expected
    assert obs(g, request_sid=request_sid)["population"] == expected


# ── what it must not do ──────────────────────────────────────────────────────

def test_the_verdict_reads_neither_the_disk_nor_the_store(monkeypatch):
    note = ("OUTCOME 1: MET - the file exists. Source: core/scripts/definitely-not-here.py and "
            "world/nope.md and /nowhere/at/all.txt\n")
    touched = []

    def tripwire(self, *a, **kw):
        touched.append(str(self))
        raise AssertionError("disk touched")

    # Control first: the real gate's default probe DOES stat the path, so the patch bites.
    monkeypatch.setattr(pathlib.Path, "exists", tripwire)
    real = closure_evidence.evaluate(
        goal(note=note), note,
        roots={"project": Path("/opt/mind"), "world": Path("/opt/world"),
               "meta": Path("/opt/meta"), "agents": Path("/opt/agents")})
    assert touched, "control: the default probe never stat anything, so this test proves nothing"
    assert any("could not be probed" in w for w in real["warnings"])

    touched.clear()
    r = obs(goal(note=note))
    assert touched == [], "the observer stat a path on the hot write path"
    assert r["would_block"] is False, "a cited path never makes the structural verdict a block"


def test_a_missing_path_is_not_a_block_on_this_basis():
    """The full gate refuses a MET row whose cited framework file is absent; this observer cannot
    know, so its rate is a lower bound. Pinned so nobody reads it as the full gate's rate."""
    note = "OUTCOME 1: MET - done. Source: core/scripts/this-file-does-not-exist-anywhere.py\n"
    full = closure_evidence.evaluate(goal(note=note), note, roots={"project": REPO})
    assert full["decision"] == "block", "control: the full gate does refuse the missing path"
    assert obs(goal(note=note))["would_block"] is False
    assert obs(goal(note=note))["basis"] == "structural"


def test_the_result_has_a_would_block_key_and_no_refusal_key():
    r = obs(goal())
    assert "would_block" in r
    for forbidden in ("blocked", "refused", "problems", "remedy"):
        assert forbidden not in r, f"{forbidden!r} would let a caller treat an observation as a verdict"


def test_the_result_is_json_serialisable_for_the_firing_row():
    json.dumps(obs(goal(hypothesis_id="h", origin_signal="idea:x"), request_sid="s"))


def test_the_module_has_no_exception_handler_so_a_fault_cannot_become_an_all_clear():
    """guard-3803: the fail-open surface belongs at the call site, where it is counted."""
    src = (CORE_SCRIPTS / "gates" / "closure_would_block.py").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines()
                     if not ln.lstrip().startswith("#"))
    body = code.split('"""', 2)[2]          # past the module docstring
    assert "try:" not in body and "except" not in body


def test_every_branch_sets_a_distinct_decision_path():
    paths = {
        obs(goal())["decision_path"],
        obs(goal(note="OUTCOME 1: MET.\n"))["decision_path"],
        obs(goal(note=TABLE))["decision_path"],
        obs({"id": "g-1"})["decision_path"],
    }
    assert paths == {"would-block:no-table", "would-block:defective-table", "would-pass", "no-outcomes"}


# ── registration (the retirement evaluator never sees an unregistered gate) ──

def _entry():
    reg = yaml.safe_load((REPO / "core" / "config" / "gates.yaml").read_text(encoding="utf-8"))
    return next((g for g in reg["gates"] if g["id"] == cwb.GATE_ID), None)


def test_the_gate_is_registered_and_instrumented():
    e = _entry()
    assert e is not None, f"{cwb.GATE_ID} is not in core/config/gates.yaml"
    assert e["instrumented"] is True
    assert e["override_flag"] is None, "an observer has no override: it refuses nothing"
    assert e["retirement_eligible"] is False, "its pass rows are observations, not gate activity"
    assert (REPO / e["script"]).is_file()


def test_the_registry_row_records_its_promotion_and_retirement_criteria_at_birth():
    notes = _entry()["tuning_notes"]
    assert "PROMOTION CRITERION" in notes and "RETIREMENT CRITERION" in notes, \
        "guard-769: a new defense records how it ends when it is created"


def test_the_daemon_imports_the_same_gate_id_it_is_registered_under():
    src = (REPO / "mind_api" / "src" / "endpoints" / "aspirations_write.py").read_text(encoding="utf-8")
    assert "from gates.closure_would_block import" in src
    assert cwb.GATE_ID == "closure-would-block"
