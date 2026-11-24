"""test_goal_selector_fan_in_boost.py —  item (2) (2026-08-28).

Pins apply_fan_in_boost, the GRAPH-keyed post-scoring pass wired into
goal-selector.py cmd_select. Its two siblings are TIME-keyed (starvation_boost:
a goal rises because it has WAITED) and EVENT-keyed (pull_boost: a goal rises
because what it consumes has ARRIVED). This one is GRAPH-keyed: a goal rises
because other goals cannot start until it lands.

Before it, `blocked_by` was read only to SUPPRESS the dependent, never to LIFT
the blocker — so a READY root holding up five downstream goals competed on its
own unaided merit and lost. The inverse map already existed, but in the WRONG
COMMAND: cmd_blocked builds root_groups[...]["downstream_ids"], and cmd_select
never sees it.

Contracts pinned:
  * THE ACCEPTANCE BAR (the goal's own outcome (c)): a goal with 3 HIGH
    dependents outranks a SAME-PRIORITY lane goal, and does NOT under the
    disabled config — the positive control, so this cannot pass vacuously.
  * DECAY IS STRUCTURAL: only non-terminal dependents count, so the lift falls as
    dependents close and reaches zero at the last one. No signal to clear means
    no lost-clear failure mode (contrast pull_boost's max_age_hours valve).
  * NO-REGRESSION BY CONSTRUCTION: a goal nothing waits on is byte-identical.
  * SEQUENCING EDGES ONLY, NEVER depends_on (guard-4554): the edges are
    blocked_by and, since g-115-11884, a goal_completed_after precondition (the
    other way the same wait is written; collect_candidates already suppresses
    on it). depends_on is the {goal_id, expects} output-passing annotation, not
    a sequencing field. A goal sequenced with depends_on alone must get NO lift
    here, exactly as it gets no suppression elsewhere.
  * THE PRECONDITION READER (g-115-11884): only the STRING goal_id of a dict row
    typed goal_completed_after is an edge. Prose rows, other types, non-string
    ids and malformed containers are skipped without raising, and one dependent
    naming one blocker through both fields is ONE edge.
  * SIZING (guard-1895 (2)): the 3-HIGH lift exceeds the measured noise width,
    because an intervention smaller than the noise looks like a fix and is not.
  * THE CAP holds the lift BELOW the 4.5 one 3.0-raw directive adds at the seed
    weight (a reference point, not a ceiling: directive_boost is an unclamped
    sum), so a single fresh USER directive still outranks a machine-derived fan-in.
  * enabled=false -> byte-identical no-op; boost-only (no score is lowered).
  * the shipped aspirations.yaml fan_in_boost block loads (default ON).

Pattern mirrors test_goal_selector_pull_boost.py: spec_from_file_location load of
the hyphen-named module, capture/restore MIND_AGENT around import, pure
in-memory dicts, no subprocess, no daemon.
"""
from __future__ import annotations

import copy
import importlib.util
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")


def _load(alias, filename):
    path = CORE_SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gs = _load("goal_selector_fanin", "goal-selector.py")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


# --- config + fixtures ------------------------------------------------------

CFG = {
    "enabled": True,
    "per_dependent": 1.2,
    "cap": 4.0,
    "priority_weights": {"HIGH": 1.0, "MEDIUM": 0.5, "LOW": 0.25},
}

# Measured live on this queue 2026-08-28 (cc-07, 1368 candidates): weighted
# exploration_noise ~ U(0, 1.220) over 100% of candidates. The pass must clear it.
MEASURED_NOISE_WIDTH = 1.220

# The 4.5 one 3.0-raw directive adds at the seed weight (a reference point, not a
# ceiling: directive_boost is an unclamped sum). A machine-derived graph term must
# stay under it.
DIRECTIVE_BOOST_RAW_MAX = 4.5


def _entry(*, goal_id="g-x-1", score=5.0):
    """A synthetic scored-entry dict of the shape score_goal emits."""
    return {
        "goal_id": goal_id,
        "aspiration_id": "asp-x",
        "score": score,
        "recurring": False,
        "breakdown": {},
        "raw": {"priority": 3},
    }


def _dep(gid, blocked_by, priority="HIGH", status="pending"):
    return {"id": gid, "priority": priority, "status": status, "blocked_by": list(blocked_by)}


def _asps(goals, status="active"):
    return [{"id": "asp-x", "status": status, "goals": goals}]


# --- the acceptance bar -----------------------------------------------------


def test_three_high_dependents_outrank_a_same_priority_peer():
    """outcome (c): the root wins, and ONLY because of the fan-in pass."""
    root = _entry(goal_id="g-x-root", score=7.05)
    peer = _entry(goal_id="g-x-peer", score=7.05 + MEASURED_NOISE_WIDTH)
    asps = _asps([_dep(f"g-x-d{i}", ["g-x-root"]) for i in range(3)])

    scored = [copy.deepcopy(root), copy.deepcopy(peer)]
    gs.apply_fan_in_boost(scored, asps, CFG)
    by = {s["goal_id"]: s for s in scored}
    assert by["g-x-root"]["score"] > by["g-x-peer"]["score"]

    # POSITIVE CONTROL: with the pass disabled the root LOSES, so the assertion
    # above is measuring the pass and not the fixture.
    ctrl = [copy.deepcopy(root), copy.deepcopy(peer)]
    gs.apply_fan_in_boost(ctrl, asps, {**CFG, "enabled": False})
    cby = {s["goal_id"]: s for s in ctrl}
    assert cby["g-x-root"]["score"] < cby["g-x-peer"]["score"]


def test_three_high_lift_clears_the_measured_noise_width():
    """guard-1895 (2): sized against the NOISE WIDTH, not the deficit."""
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(scored, _asps([_dep(f"g-x-d{i}", ["g-x-root"]) for i in range(3)]), CFG)
    lift = scored[0]["breakdown"]["fan_in_boost"]
    assert lift > MEASURED_NOISE_WIDTH, f"{lift} does not clear noise {MEASURED_NOISE_WIDTH}"


def test_cap_holds_the_lift_below_the_directive_boost_ceiling():
    """A machine-derived graph term must never outrank a fresh USER directive."""
    scored = [_entry(goal_id="g-x-root")]
    many = _asps([_dep(f"g-x-d{i}", ["g-x-root"]) for i in range(25)])
    gs.apply_fan_in_boost(scored, many, CFG)
    assert scored[0]["breakdown"]["fan_in_boost"] == CFG["cap"]
    assert scored[0]["breakdown"]["fan_in_boost"] < DIRECTIVE_BOOST_RAW_MAX


# --- decay ------------------------------------------------------------------


def test_lift_decays_as_dependents_close_and_is_gone_at_the_last():
    lifts = []
    for n_open in (3, 2, 1, 0):
        goals = [_dep(f"g-x-d{i}", ["g-x-root"],
                      status="pending" if i < n_open else "completed")
                 for i in range(3)]
        scored = [_entry(goal_id="g-x-root")]
        gs.apply_fan_in_boost(scored, _asps(goals), CFG)
        lifts.append(scored[0]["breakdown"].get("fan_in_boost", 0.0))
    assert lifts == sorted(lifts, reverse=True), lifts
    assert lifts[-1] == 0.0, "a root whose dependents have all closed must get no lift"
    assert lifts[0] > lifts[-1]


def test_terminal_dependents_do_not_count():
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(
        scored, _asps([_dep("g-x-d0", ["g-x-root"], status="completed")]), CFG)
    assert "fan_in_boost" not in scored[0]["breakdown"]


# --- no-regression ----------------------------------------------------------


def test_a_goal_nothing_depends_on_is_byte_identical():
    before = _entry(goal_id="g-x-lonely", score=9.9)
    scored = [copy.deepcopy(before)]
    gs.apply_fan_in_boost(scored, _asps([_dep("g-x-d0", ["g-x-other"])]), CFG)
    assert scored[0] == before


def test_disabled_config_is_a_noop():
    before = _entry(goal_id="g-x-root", score=9.9)
    scored = [copy.deepcopy(before)]
    gs.apply_fan_in_boost(scored, _asps([_dep("g-x-d0", ["g-x-root"])]),
                          {**CFG, "enabled": False})
    assert scored[0] == before


def test_the_pass_never_lowers_a_score():
    scored = [_entry(goal_id="g-x-root", score=5.0), _entry(goal_id="g-x-other", score=5.0)]
    gs.apply_fan_in_boost(scored, _asps([_dep("g-x-d0", ["g-x-root"])]), CFG)
    assert all(s["score"] >= 5.0 for s in scored)


# --- guard-4554: blocked_by ONLY --------------------------------------------


def test_depends_on_alone_produces_no_lift():
    """guard-4554: depends_on is the output-passing annotation, not sequencing.

    A goal sequenced with depends_on alone is not suppressed elsewhere in the
    selector; it must not be lifted here either, or the two halves would
    disagree about what a dependency IS.
    """
    dep = {"id": "g-x-d0", "priority": "HIGH", "status": "pending",
           "depends_on": [{"goal_id": "g-x-root", "expects": "a value"}]}
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(scored, _asps([dep]), CFG)
    assert "fan_in_boost" not in scored[0]["breakdown"]


def test_dict_valued_depends_on_does_not_raise():
    """The crash guard-4554 warns about: dict values must never reach a set/str op."""
    dep = {"id": "g-x-d0", "priority": "HIGH", "status": "pending",
           "blocked_by": ["g-x-root"],
           "depends_on": [{"goal_id": "g-x-root", "expects": "a value"}]}
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(scored, _asps([dep]), CFG)  # must not raise
    assert scored[0]["breakdown"]["fan_in_boost"] > 0


# --- census correctness -----------------------------------------------------


def test_priority_weighting_ranks_high_above_low():
    def lift(pri):
        scored = [_entry(goal_id="g-x-root")]
        gs.apply_fan_in_boost(
            scored, _asps([_dep("g-x-d0", ["g-x-root"], priority=pri)]), CFG)
        return scored[0]["breakdown"].get("fan_in_boost", 0.0)
    assert lift("HIGH") > lift("MEDIUM") > lift("LOW")


def test_self_reference_is_excluded():
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(scored, _asps([_dep("g-x-root", ["g-x-root"])]), CFG)
    assert "fan_in_boost" not in scored[0]["breakdown"]


def test_inactive_aspirations_do_not_contribute():
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(
        scored, _asps([_dep("g-x-d0", ["g-x-root"])], status="paused"), CFG)
    assert "fan_in_boost" not in scored[0]["breakdown"]


def test_census_is_recorded_for_telemetry():
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(scored, _asps([_dep(f"g-x-d{i}", ["g-x-root"]) for i in range(2)]), CFG)
    assert scored[0]["raw"]["fan_in_dependents"] == 2
    assert scored[0]["raw"]["fan_in_weight"] == 2.0


def test_malformed_blocked_by_does_not_raise():
    for bad in (None, 17, {"a": 1}):
        dep = {"id": "g-x-d0", "priority": "HIGH", "status": "pending", "blocked_by": bad}
        scored = [_entry(goal_id="g-x-root")]
        gs.apply_fan_in_boost(scored, _asps([dep]), CFG)  # must not raise


def test_a_bare_string_blocked_by_counts_as_ONE_id_not_its_characters():
    """A LIVE data shape, not a hypothetical (measured 2026-08-28 on the world queue).

    Some records store blocked_by as a bare STRING rather than a list. Iterating
    that string yields CHARACTERS, so a naive census attributes dependents to
    ids like "g", "-", "2" and "3" -- which is exactly what a hand-rolled census
    did before this test was written. _ensure_list wraps the string, so the pass
    itself is correct; this pins that, because "does not raise" would pass just
    as happily on the char-splitting version.
    """
    dep = {"id": "g-x-d0", "priority": "HIGH", "status": "pending", "blocked_by": "g-x-root"}
    scored = [_entry(goal_id="g-x-root"), _entry(goal_id="g"), _entry(goal_id="-")]
    gs.apply_fan_in_boost(scored, _asps([dep]), CFG)
    by = {s["goal_id"]: s for s in scored}
    assert by["g-x-root"]["breakdown"]["fan_in_boost"] == 1.2
    assert "fan_in_boost" not in by["g"]["breakdown"]
    assert "fan_in_boost" not in by["-"]["breakdown"]


# --- : the same wait, written as a goal_completed_after precondition


def _pc(target, **extra):
    """A structured completion-precondition row, shaped like the live corpus."""
    return {"type": "goal_completed_after", "goal_id": target,
            "after_ref": "iso:2026-10-01T00:00:00", **extra}


def _pc_dep(gid, rows, priority="HIGH", status="pending", **extra):
    """A dependent whose only edge is verification.preconditions (rows kept verbatim)."""
    return {"id": gid, "priority": priority, "status": status,
            "verification": {"preconditions": rows}, **extra}


def _root_after(goals, cfg=CFG):
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(scored, _asps(goals), cfg)
    return scored[0]


def test_a_goal_completed_after_precondition_lifts_its_blocker():
    """outcome 1: the edge collect_candidates already SUPPRESSES on must also LIFT."""
    root = _root_after([_pc_dep("g-x-d0", [_pc("g-x-root")])])
    assert root["breakdown"]["fan_in_boost"] == 1.2
    assert root["raw"]["fan_in_dependents"] == 1
    assert root["raw"]["fan_in_weight"] == 1.0
    # POSITIVE CONTROL: the same dependent naming a different goal gives the root
    # nothing, so the lift above is the precondition read and not the fixture.
    other = _root_after([_pc_dep("g-x-d0", [_pc("g-x-other")])])
    assert "fan_in_boost" not in other["breakdown"]


def test_the_live_corpus_shape_lifts_a_medium_blocker():
    """The  ->  pair as stored on 2026-10-27: a MEDIUM dependent
    that also carries the structured defer, a null blocked_by, and extra keys on the row."""
    dep = {"id": "g-x-d0", "priority": "MEDIUM", "status": "pending", "blocked_by": None,
           "defer_reason": "precondition_unmet: outcome 1(ii) is sequenced behind g-x-root",
           "verification": {"outcomes": ["o"], "preconditions": [
               _pc("g-x-root", id="pc-x-recovery-layer", description="why this edge exists")]}}
    root = _root_after([dep])
    assert root["breakdown"]["fan_in_boost"] == 0.6
    assert root["raw"]["fan_in_dependents"] == 1
    assert root["raw"]["fan_in_weight"] == 0.5


def test_three_high_precondition_dependents_outrank_a_same_priority_peer():
    """The acceptance bar of the blocked_by pass, held by the precondition edge too."""
    root = _entry(goal_id="g-x-root", score=7.05)
    peer = _entry(goal_id="g-x-peer", score=7.05 + MEASURED_NOISE_WIDTH)
    asps = _asps([_pc_dep(f"g-x-d{i}", [_pc("g-x-root")]) for i in range(3)])

    scored = [copy.deepcopy(root), copy.deepcopy(peer)]
    gs.apply_fan_in_boost(scored, asps, CFG)
    by = {s["goal_id"]: s for s in scored}
    assert by["g-x-root"]["score"] > by["g-x-peer"]["score"]

    ctrl = [copy.deepcopy(root), copy.deepcopy(peer)]
    gs.apply_fan_in_boost(ctrl, asps, {**CFG, "enabled": False})
    cby = {s["goal_id"]: s for s in ctrl}
    assert cby["g-x-root"]["score"] < cby["g-x-peer"]["score"]


def test_one_blocker_named_through_both_fields_is_ONE_edge():
    both = _pc_dep("g-x-d0", [_pc("g-x-root")], blocked_by=["g-x-root"])
    root = _root_after([both])
    assert root["raw"]["fan_in_dependents"] == 1
    assert root["breakdown"]["fan_in_boost"] == 1.2


def test_two_precondition_rows_naming_one_blocker_are_ONE_edge():
    root = _root_after([_pc_dep("g-x-d0", [_pc("g-x-root"), _pc("g-x-root")])])
    assert root["raw"]["fan_in_dependents"] == 1
    assert root["breakdown"]["fan_in_boost"] == 1.2


def test_dependents_waiting_through_either_field_add_up():
    root = _root_after([_dep("g-x-d0", ["g-x-root"]),
                        _pc_dep("g-x-d1", [_pc("g-x-root")])])
    assert root["raw"]["fan_in_dependents"] == 2
    assert root["raw"]["fan_in_weight"] == 2.0
    assert root["breakdown"]["fan_in_boost"] == 2.4


def test_precondition_edge_decays_when_the_dependent_closes():
    lifts = []
    for status in ("pending", "in-progress", "completed"):
        root = _root_after([_pc_dep("g-x-d0", [_pc("g-x-root")], status=status)])
        lifts.append(root["breakdown"].get("fan_in_boost", 0.0))
    assert lifts == [1.2, 1.2, 0.0], lifts


def test_priority_weighting_holds_for_precondition_dependents():
    def lift(pri):
        root = _root_after([_pc_dep("g-x-d0", [_pc("g-x-root")], priority=pri)])
        return root["breakdown"].get("fan_in_boost", 0.0)
    assert lift("HIGH") > lift("MEDIUM") > lift("LOW") > 0


def test_a_precondition_self_reference_is_excluded():
    assert "fan_in_boost" not in _root_after(
        [_pc_dep("g-x-root", [_pc("g-x-root")])])["breakdown"]


def test_inactive_aspirations_do_not_contribute_through_preconditions():
    scored = [_entry(goal_id="g-x-root")]
    gs.apply_fan_in_boost(
        scored, _asps([_pc_dep("g-x-d0", [_pc("g-x-root")])], status="paused"), CFG)
    assert "fan_in_boost" not in scored[0]["breakdown"]


def test_only_goal_completed_after_rows_are_edges():
    """Every other predicate type is a different kind of wait; none names a goal edge."""
    rows = [{"type": "pr_merged", "goal_id": "g-x-root", "pr": "org/repo#1"},
            {"type": "file_check", "goal_id": "g-x-root", "path": "p"},
            {"type": "after_time", "goal_id": "g-x-root", "delay_seconds": 5},
            {"type": "command_succeeds", "goal_id": "g-x-root",
             "command": "bash core/scripts/x.sh"}]
    assert "fan_in_boost" not in _root_after([_pc_dep("g-x-d0", rows)])["breakdown"]


MALFORMED_VERIFICATIONS = (
    None, [], "prose", 17,
    {"preconditions": None}, {"preconditions": {"a": 1}},
    {"preconditions": "a prose precondition naming g-x-root"}, {"preconditions": 17},
)

MALFORMED_ROWS = (
    "a prose precondition naming g-x-root", None, 17, ["g-x-root"], {},
    {"goal_id": "g-x-root"},
    {"type": "goal_completed_after"},
    {"type": "goal_completed_after", "goal_id": None},
    {"type": "goal_completed_after", "goal_id": ""},
    {"type": "goal_completed_after", "goal_id": 17},
    {"type": "goal_completed_after", "goal_id": {"id": "g-x-root"}},
    {"type": "goal_completed_after", "goal_id": ["g-x-root"]},
    {"type": ["goal_completed_after"], "goal_id": "g-x-root"},
)


def test_malformed_verification_containers_do_not_raise_or_count():
    for bad in MALFORMED_VERIFICATIONS:
        dep = {"id": "g-x-d0", "priority": "HIGH", "status": "pending", "verification": bad}
        root = _root_after([dep])  # must not raise
        assert "fan_in_boost" not in root["breakdown"], bad


def test_malformed_rows_are_skipped_and_a_valid_sibling_row_still_counts():
    """outcome 2, both halves in one record: the bad rows neither raise nor count, and
    they do not void the dependent's one valid edge either."""
    root = _root_after([_pc_dep("g-x-d0", list(MALFORMED_ROWS) + [_pc("g-x-root")])])
    assert root["raw"]["fan_in_dependents"] == 1
    assert root["breakdown"]["fan_in_boost"] == 1.2


def test_a_dict_valued_goal_id_never_reaches_a_dict_key():
    """guard-4554's hazard in its new location: an unhashable id used as a key raises
    TypeError in the fleet's mandatory selection entry point."""
    for bad in ({"id": "g-x-root"}, ["g-x-root"]):
        row = {"type": "goal_completed_after", "goal_id": bad, "after_ref": "iso:2026-10-01T00:00:00"}
        assert "fan_in_boost" not in _root_after([_pc_dep("g-x-d0", [row])])["breakdown"]


def test_depends_on_stays_ignored_beside_a_precondition_edge():
    dep = {"id": "g-x-d0", "priority": "HIGH", "status": "pending",
           "depends_on": [{"goal_id": "g-x-annotated", "expects": "a value"}],
           "verification": {"preconditions": [_pc("g-x-root")]}}
    scored = [_entry(goal_id="g-x-root"), _entry(goal_id="g-x-annotated")]
    gs.apply_fan_in_boost(scored, _asps([dep]), CFG)
    by = {s["goal_id"]: s for s in scored}
    assert by["g-x-root"]["breakdown"]["fan_in_boost"] == 1.2
    assert "fan_in_boost" not in by["g-x-annotated"]["breakdown"]


def test_a_goal_only_unrelated_preconditions_name_is_byte_identical():
    before = _entry(goal_id="g-x-lonely", score=9.9)
    scored = [copy.deepcopy(before)]
    gs.apply_fan_in_boost(scored, _asps([_pc_dep("g-x-d0", [_pc("g-x-other")])]), CFG)
    assert scored[0] == before


def test_the_census_never_evaluates_a_predicate(monkeypatch):
    """command_succeeds rows RUN scripts. The selector evaluates them once, in the
    candidate filter; a census taken on every selection must only read the edge."""
    import predicate

    def _boom(*args, **kwargs):
        raise AssertionError("apply_fan_in_boost must not evaluate predicates")

    monkeypatch.setattr(predicate, "evaluate_all", _boom)
    rows = [_pc("g-x-root"), {"type": "command_succeeds", "command": "bash core/scripts/x.sh"}]
    assert _root_after([_pc_dep("g-x-d0", rows)])["breakdown"]["fan_in_boost"] == 1.2


# --- shipped config ---------------------------------------------------------


def test_shipped_config_loads_and_is_enabled():
    cfg = gs.load_fan_in_config()
    assert cfg["enabled"] is True
    assert cfg["per_dependent"] > 0 and cfg["cap"] > 0
    assert float(cfg["priority_weights"]["HIGH"]) * 3 * float(cfg["per_dependent"]) > MEASURED_NOISE_WIDTH
    assert cfg["cap"] < DIRECTIVE_BOOST_RAW_MAX
