"""test_outcome_ledger.py -- the outcome ledger (world/knowledge/outcomes.yaml) and its consumers.

Covers, against fixture worlds under tmp_path (no live world, no daemon):
  * parse and validate (_outcome_ledger)
  * the CONTROLLED SCENARIO through the REAL cmd_select and the REAL score_goal,
    noise off: the top pick comes from the proof lane while its outcome is OPEN,
    and from the strategic-focus (polish) lane once the outcome's level is raised
    to required_level, and when outcome_alignment is disabled
  * the close gate predicate (gates/outcome_proof.py): refuses the proving lane
    while the outcome is open, allows it with the override and audits it
  * outcome-ledger.py status (ORPHANED, NO SUCCESSOR, PREMATURE), why, validate
  * the wiring: every aspiration-completion path calls the one predicate
The HTTP lane of the close gate is mind_api/tests/test_outcome_proof_close_daemon.py.
Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_outcome_ledger.py -q
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector resolves agent-scoped paths at import time; pin, then restore.
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
olcli = importlib.import_module("outcome-ledger")
aspirations = importlib.import_module("aspirations")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

import _outcome_ledger as ol  # noqa: E402
from gates import outcome_proof  # noqa: E402

ACCEPTANCE = "Observed twice unprompted in normal operation."
NOW = datetime(2026, 12, 5, 12, 0, 0)


def _ledger(level="instructed", required="organic", proven_by=("asp-901",), gates=(), **extra):
    oc = {"id": "oc-001", "statement": "A fixture capability is demonstrated end to end.",
          "serves": "Fixture vision line.", "required_level": required, "level": level,
          "acceptance": ACCEPTANCE, "proven_by": list(proven_by), "gates": list(gates),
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


def _write_queue(path: Path, asps) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(a) + "\n" for a in asps), encoding="utf-8")


def _goal(gid, status="pending", **extra):
    g = {"id": gid, "title": f"goal {gid}", "status": status, "participants": ["agent"],
         "category": "test", "priority": "MEDIUM"}
    g.update(extra)
    return g


@pytest.fixture(autouse=True)
def _pinned_roster(monkeypatch):
    """The claimability predicate reads the LIVE roster; pin it (as the floor tests do)."""
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])


# ── parse and validate ────────────────────────────────────────────────────────

def test_parse_normalizes_levels_and_open_state(tmp_path):
    _write_ledger(tmp_path, _ledger())
    led = ol.load(ol.ledger_path(tmp_path))
    assert led["present"] and led["error"] is None
    (o,) = led["outcomes"]
    assert (o["level_rank"], o["required_rank"], o["open"]) == (2, 3, True)
    assert ol.lane_maps(led["outcomes"], "world") == {"prove": {"asp-901": ["oc-001"]}, "gate": {}}
    _write_ledger(tmp_path, _ledger(level="organic"))
    assert ol.open_outcomes(ol.load(ol.ledger_path(tmp_path))["outcomes"]) == []


def test_absent_ledger_is_inert_and_unparseable_reports_without_raising(tmp_path):
    led = ol.load(ol.ledger_path(tmp_path))
    assert (led["present"], led["error"], led["outcomes"]) == (False, None, [])
    assert ol.validate(led) == []
    _write_ledger(tmp_path, "outcomes: [ {id: oc-001, proven_by: [asp-901]\n")
    led = ol.load(ol.ledger_path(tmp_path))
    assert led["present"] and led["error"] and led["outcomes"] == []
    assert [i["severity"] for i in ol.validate(led)] == ["error"]


def test_unknown_or_missing_required_level_keeps_the_outcome_open():
    assert ol.normalize({"id": "oc-001", "level": "organic", "required_level": "organc"})["open"]
    assert ol.normalize({"id": "oc-001", "level": "organic"})["open"]
    assert not ol.normalize({"id": "oc-001", "level": "sustained"})["open"]


def test_validate_accepts_a_well_formed_ledger(tmp_path):
    _write_ledger(tmp_path, _ledger(gates=("asp-902",)))
    issues = ol.validate(ol.load(ol.ledger_path(tmp_path)), known_asp_ids={"asp-901", "asp-902"})
    assert issues == []


def test_validate_names_each_defect(tmp_path):
    doc = {"outcomes": [
        {"id": "oc-1", "statement": "", "required_level": "organc", "level": "instructed",
         "proven_by": ["asp-901", "bogus"], "gates": ["asp-901"], "depends_on": ["oc-777"]},
        {"id": "oc-003", "statement": "s", "required_level": "organic", "level": "unproven",
         "depends_on": ["oc-004"]},
        {"id": "oc-004", "statement": "s", "required_level": "organic", "level": "organic",
         "depends_on": ["oc-003"], "proven_by": ["asp-999"]},
        {"id": "oc-003", "statement": "s", "required_level": "organic", "level": "unproven"},
    ]}
    _write_ledger(tmp_path, doc)
    msgs = [f"{i['outcome']}: {i['message']}" for i in
            ol.validate(ol.load(ol.ledger_path(tmp_path)), known_asp_ids={"asp-901"})
            if i["severity"] == "error"]
    joined = "\n".join(msgs)
    for needle in ("oc-1: id must look like oc-NNN", "oc-1: statement is empty",
                   "oc-1: required_level must be one of", "'bogus' is not an aspiration id",
                   "in both proven_by and gates: asp-901", "depends_on unknown outcome oc-777",
                   "unknown aspiration asp-999", "oc-003: duplicate id", "depends_on cycle"):
        assert needle in joined, f"missing {needle!r} in:\n{joined}"
    assert any("level organic has no evidence entry" in i["message"]
               for i in ol.validate(ol.load(ol.ledger_path(tmp_path))))


# ── the controlled scenario: the REAL cmd_select and the REAL score_goal ──────

LANE_PRIMARY = "Fixture directive: asp-902 polish lane comes first."


def _two_lanes():
    return [{"id": "asp-901", "title": "Proof lane", "status": "active",
             "goals": [_goal("g-901-01")]},
            {"id": "asp-902", "title": "Polish lane", "status": "active",
             "goals": [_goal("g-902-01")]}]


def _select(monkeypatch, tmp_path, capsys, world, *, config=None, asps=None,
            reducer_workers=0, focus=True, agent_asps=None):
    """Run the REAL cmd_select over fixture queues. `asps` replaces the two default
    lanes; `agent_asps` fills the runner's own queue (empty by default);
    `reducer_workers` makes the run the reducer with that many live worker
    Bodies (the reducer-only floor's condition); `focus=False` drops the standing
    directive."""
    asps = _two_lanes() if asps is None else asps
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir(exist_ok=True)
    (agent_dir / "local-paths.conf").write_text("placeholder\n")   # sidecar writers need it
    monkeypatch.setattr(gs, "WORLD_DIR", world)
    monkeypatch.setattr(gs, "AGENT_DIR", agent_dir)
    monkeypatch.setattr(gs, "AGENT_ASP_PATH", agent_dir / "aspirations.jsonl")
    monkeypatch.setattr(gs, "read_jsonl", lambda p: asps if p == gs.WORLD_ASP_PATH else (
        (agent_asps or []) if p == gs.AGENT_ASP_PATH else []))
    monkeypatch.setattr(gs, "refresh_aspiration_caches", lambda paths=None: True)
    monkeypatch.setattr(gs, "read_wm", lambda: {"slots": {}})
    monkeypatch.setattr(gs, "load_recent_class_completions", lambda window_size=20: [])
    monkeypatch.setattr(gs, "load_exploration_params", lambda: (0.0, 0.0))  # noise off
    monkeypatch.setattr(gs, "_record_strategy_application", lambda *a, **k: None)
    monkeypatch.setattr(gs, "_get_runner_capabilities", lambda: {"git-push"})
    team = {"strategic_focus": {"primary": LANE_PRIMARY, "set_by": "user"}} if focus else {}
    if reducer_workers:
        fresh = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
        team["agent_status"] = {"other": {"in_flight_bodies": {
            f"w{i}": {"claimed_at": fresh} for i in range(reducer_workers)}}}
        monkeypatch.setattr(gs, "_reducer_policy_inputs",
                            lambda agent_dir: (None, "sid-r", "sid-r"))
        monkeypatch.setattr(gs, "REDUCER_SELECTION_CONFIG",
                            dict(gs.reducer_selection_policy.DEFAULTS))
    monkeypatch.setattr(gs, "_load_team_state_cached", lambda: team)
    monkeypatch.setattr(gs, "_append_policy_diary", lambda entry, agent_dir: None)
    monkeypatch.setattr(gs, "emit_directive_honor_banner", lambda *a, **k: [])
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    # The focus boost at its largest (directive weight clamp 3.0) and the seed weight.
    monkeypatch.setattr(gs, "WEIGHTS", {**gs.WEIGHTS, "directive_boost": 3.0,
                                        "outcome_alignment": 1.0})
    monkeypatch.setattr(gs, "_STRATEGIC_FOCUS", None)
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    if config is not None:
        monkeypatch.setattr(gs, "OUTCOME_ALIGNMENT_CONFIG", config)
    gs.cmd_select(argparse.Namespace())
    out = capsys.readouterr()
    rows = json.loads(out.out)
    return {r["goal_id"]: r for r in rows}, rows[0]["goal_id"], out.err


def test_open_outcome_puts_the_proof_lane_on_top(monkeypatch, tmp_path, capsys):
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger())
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world)
    proof, polish = by_id["g-901-01"], by_id["g-902-01"]
    # Positive control: the competitor really carries the strategic-focus boost.
    assert polish["breakdown"]["directive_boost"] == pytest.approx(3.0)
    assert proof["breakdown"]["outcome_alignment"] == pytest.approx(5.0)
    assert top == "g-901-01", f"proof lane lost: {err}"
    assert "oc-001" in proof["outcome_alignment_reason"]
    assert "outcome_alignment_reason" not in polish
    # Otherwise-equal rows: the margin is exactly prove_weight - focus boost.
    assert proof["score"] - polish["score"] == pytest.approx(5.0 - 3.0, abs=0.011)
    # The strategic-focus floor yielded instead of hoisting the lane over it.
    assert "strategic-focus floor yielded" in err


def test_raising_the_level_to_required_hands_the_top_to_the_polish_lane(monkeypatch, tmp_path, capsys):
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger(level="organic"))
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world)
    assert top == "g-902-01", err
    assert by_id["g-901-01"]["breakdown"]["outcome_alignment"] == 0.0
    assert "outcome_alignment_reason" not in by_id["g-901-01"]


def test_disabling_the_criterion_hands_the_top_to_the_polish_lane(monkeypatch, tmp_path, capsys):
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger())
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world,
                              config={"enabled": False, "prove_weight": 5.0, "gate_penalty": 1.5})
    assert top == "g-902-01", err
    assert by_id["g-901-01"]["breakdown"]["outcome_alignment"] == 0.0
    assert "strategic-focus floor yielded" not in err


def test_an_agent_queue_lane_does_not_raise_the_world_aspiration_sharing_its_id(
        monkeypatch, tmp_path, capsys):
    # The close gate matches a lane only in its own queue (); the selector's
    # lane maps must too (finding 2026-12-09, "the outcome-ledger queue fix missed
    # two readers", item 2). A `queue: agent` lane naming asp-901 says nothing about
    # the WORLD asp-901: no +5, and the strategic-focus floor does not yield to it.
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger(queue="agent"))
    assert not outcome_proof.evaluate_close("asp-901", world_dir=world, source="world")["gated"]
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world)
    assert by_id["g-901-01"]["breakdown"]["outcome_alignment"] == 0.0
    assert "outcome_alignment_reason" not in by_id["g-901-01"]
    assert top == "g-902-01", err
    assert "strategic-focus floor yielded" not in err
    # The agent queue's own asp-901 is the one that lane raises.
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    cand = {"goal": _goal("g-901-01"), "aspiration": {"id": "asp-901"}, "source": "agent"}
    assert gs.score_goal(cand, {}, [], [], epsilon=0.0)["raw"]["outcome_alignment"] == 5.0
    cand["source"] = "world"
    assert gs.score_goal(cand, {}, [], [], epsilon=0.0)["raw"]["outcome_alignment"] == 0.0
    # An invalid queue value is counted in no queue, as the close gate counts it.
    _write_ledger(world, _ledger(queue="agnet"))
    assert ol.lane_maps(ol.load(ol.ledger_path(world))["outcomes"], "world") == {
        "prove": {}, "gate": {}}
    assert ol.lane_maps(ol.load(ol.ledger_path(world))["outcomes"], "agent") == {
        "prove": {}, "gate": {}}


def test_a_cross_agent_goal_reads_the_agent_queue_lanes(monkeypatch, tmp_path):
    # Review of PR 49: a sibling's goal routed to this runner carries source
    # "cross-agent:<owner>"; it is an agent-queue goal (aspirations-select Phase
    # 2.95 maps it to agent), so an agent lane raises it and a world lane does not.
    assert [ol.queue_of_source(s) for s in (
        "world", "agent", " Agent ", "cross-agent:bravo", "CROSS-AGENT:bravo", None, "", "x")] == [
        "world", "agent", "agent", "agent", "agent", "world", "world", "world"]
    _write_ledger(tmp_path, _ledger(queue="agent"))
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    cand = {"goal": _goal("g-901-01"), "aspiration": {"id": "asp-901"},
            "source": "cross-agent:bravo"}
    assert gs.score_goal(cand, {}, [], [], epsilon=0.0)["raw"]["outcome_alignment"] == 5.0
    _write_ledger(tmp_path, _ledger())   # control: a world lane does not raise it
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    assert gs.score_goal(cand, {}, [], [], epsilon=0.0)["raw"]["outcome_alignment"] == 0.0


def test_the_focus_floor_yields_to_an_agent_queue_proving_pick(monkeypatch, tmp_path, capsys):
    # Review of PR 49: the floor's yield reads the top row's own queue. An agent
    # lane proving the runner's own asp-901 puts it on top and the floor yields.
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger(queue="agent"))
    world_asps = [{"id": "asp-902", "title": "Polish lane", "status": "active",
                   "goals": [_goal("g-902-01")]}]
    agent_asps = [{"id": "asp-901", "title": "Proof lane", "status": "active",
                   "goals": [_goal("g-901-01")]}]
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world, asps=world_asps,
                              agent_asps=agent_asps)
    assert by_id["g-901-01"]["source"] == "agent", err
    assert by_id["g-901-01"]["breakdown"]["outcome_alignment"] == pytest.approx(5.0)
    assert top == "g-901-01", err
    assert "strategic-focus floor yielded" in err
    # Control: the same lane in the world queue does not raise the agent asp-901.
    _write_ledger(world, _ledger())
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world, asps=world_asps,
                              agent_asps=agent_asps)
    assert by_id["g-901-01"]["breakdown"]["outcome_alignment"] == 0.0
    assert top == "g-902-01", err
    assert "strategic-focus floor yielded" not in err


def test_lane_maps_needs_a_queue_and_ignores_its_case():
    # A hand-built entry whose queue skipped normalize() still lands in its queue.
    raw = dict(ol.normalize(_ledger()["outcomes"][0]), queue=" Agent ")
    assert ol.lane_maps([raw], "agent") == {"prove": {"asp-901": ["oc-001"]}, "gate": {}}
    assert ol.lane_maps([raw], "AGENT") == {"prove": {"asp-901": ["oc-001"]}, "gate": {}}
    assert ol.lane_maps([raw], "world") == {"prove": {}, "gate": {}}
    with pytest.raises(TypeError):
        ol.lane_maps([raw])


def test_banner_counts_each_outcome_only_in_its_own_queue(monkeypatch, tmp_path):
    # Review of PR 49: live goals and scored rows of the other queue neither keep
    # an outcome off the ORPHANED line nor off the STARVED line.
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(gs, "WEIGHTS", {**gs.WEIGHTS, "outcome_alignment": 1.0})
    agent_asps = [{"id": "asp-901", "goals": [_goal("g-901-01")]}]
    # A world outcome: the agent queue's live asp-901 goal does not prove it.
    _write_ledger(tmp_path, _ledger())
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    assert any("oc-001 is OPEN with ZERO live goals" in l
               for l in gs.emit_outcome_alignment_banner([], agent_aspirations=agent_asps))
    # An agent outcome: the agent queue's goal is its live goal.
    _write_ledger(tmp_path, _ledger(queue="agent"))
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)

    def lines(rows):
        return gs.emit_outcome_alignment_banner([], scored_rows=rows,
                                                agent_aspirations=agent_asps)

    assert not any("ZERO live" in l for l in lines([]))
    assert any("0 selectable" in l for l in lines([]))
    # A world row of asp-901 is not the agent lane's goal; an agent or cross-agent row is.
    assert any("0 selectable" in l for l in lines(
        [{"goal_id": "g-901-09", "aspiration_id": "asp-901", "source": "world"}]))
    for src in ("agent", "cross-agent:bravo"):
        assert not any("0 selectable" in l for l in lines(
            [{"goal_id": "g-901-01", "aspiration_id": "asp-901", "source": src}]))


def test_gated_lane_penalty_and_its_exemptions():
    st = {"lanes": {"world": {"prove": {"asp-901": ["oc-001"]}, "gate": {"asp-902": ["oc-001"]}}}}
    cfg = {"enabled": True, "prove_weight": 5.0, "gate_penalty": 1.5}
    assert gs.outcome_alignment_raw({"title": "polish"}, "asp-902", st, cfg) == (
        -1.5, "gated by oc-001 (-1.5)")
    assert gs.outcome_alignment_raw({"title": "t", "recurring": True}, "asp-902", st, cfg)[0] == 0.0
    assert gs.outcome_alignment_raw({"title": "Unblock: x"}, "asp-902", st, cfg)[0] == 0.0
    assert gs.outcome_alignment_raw({"title": "t"}, "asp-901", st, cfg) == (5.0, "proves oc-001 (+5)")
    assert gs.outcome_alignment_raw({"title": "t"}, "asp-901", st, dict(cfg, enabled=False)) == (0.0, None)


def test_unreadable_ledger_scores_zero_with_one_advisory_line(monkeypatch, tmp_path, capsys):
    _write_ledger(tmp_path, "outcomes: [ {id: oc-001, proven_by: [asp-901]\n")
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    monkeypatch.setattr(gs, "WEIGHTS", {**gs.WEIGHTS, "outcome_alignment": 1.0})
    cand = {"goal": _goal("g-901-01"), "aspiration": {"id": "asp-901"}, "source": "world"}
    row = gs.score_goal(cand, {}, [], [], epsilon=0.0)
    assert row["raw"]["outcome_alignment"] == 0.0
    capsys.readouterr()
    lines = gs.emit_outcome_alignment_banner([])
    assert len(lines) == 1 and "unreadable" in lines[0]
    assert capsys.readouterr().err.count("OUTCOME-ALIGNMENT") == 1


def test_banner_flags_an_orphaned_outcome_and_a_criterion_that_is_off(monkeypatch, tmp_path):
    _write_ledger(tmp_path, _ledger())
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    monkeypatch.setattr(gs, "WEIGHTS", {**gs.WEIGHTS, "outcome_alignment": 1.0})
    asps = [{"id": "asp-901", "goals": [_goal("g-901-01", status="completed")]}]
    assert any("oc-001 is OPEN with ZERO live goals" in l for l in gs.emit_outcome_alignment_banner(asps))
    asps[0]["goals"].append(_goal("g-901-02"))   # control: one live proving goal
    assert not any("ZERO live" in l for l in gs.emit_outcome_alignment_banner(asps))
    monkeypatch.setattr(gs, "WEIGHTS", {k: v for k, v in gs.WEIGHTS.items() if k != "outcome_alignment"})
    assert any("criterion OFF" in l for l in gs.emit_outcome_alignment_banner(asps))


def test_banner_flags_a_proving_lane_whose_live_goals_the_scorer_returned_none_of(monkeypatch, tmp_path):
    """: a pending goal that is blocked or deferred still counts as LIVE, so the
    ORPHANED line stayed silent while the proving lane had nothing selectable (asp-391 on
    2026-12-06: 8 pending goals, 0 selectable). The STARVED line reads the scorer's rows."""
    _write_ledger(tmp_path, _ledger())
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    monkeypatch.setattr(gs, "WEIGHTS", {**gs.WEIGHTS, "outcome_alignment": 1.0})
    asps = [{"id": "asp-901", "goals": [_goal("g-901-01", blocked_by=["g-999-99"]),
                                        _goal("g-901-02")]}]

    def starved(rows):
        return [l for l in gs.emit_outcome_alignment_banner(asps, scored_rows=rows)
                if "0 selectable" in l]

    (line,) = starved([])   # the scorer returned nothing from the proving lane
    assert "oc-001 is OPEN with 2 live goal(s)" in line and "asp-901" in line
    assert not any("ZERO live" in l for l in gs.emit_outcome_alignment_banner(asps, scored_rows=[]))
    # controls: a row of the lane silences it, a row of another lane does not, and a run
    # that has not scored (None) stays silent rather than calling the lane starved
    assert starved([{"goal_id": "g-901-02", "aspiration_id": "asp-901"}]) == []
    assert len(starved([{"goal_id": "g-902-01", "aspiration_id": "asp-902"}])) == 1
    assert [l for l in gs.emit_outcome_alignment_banner(asps) if "0 selectable" in l] == []


def test_the_real_select_names_a_proving_lane_it_cannot_pick_from(monkeypatch, tmp_path, capsys):
    """, end to end: cmd_select hands the banner the scorer's own rows. The proving
    lane's only goal is pending, so it is LIVE, but a pending goal blocks it: not a candidate."""
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger())
    asps = [{"id": "asp-901", "title": "Proof lane", "status": "active",
             "goals": [_goal("g-901-01", blocked_by=["g-902-01"])]},
            {"id": "asp-902", "title": "Polish lane", "status": "active",
             "goals": [_goal("g-902-01")]}]
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world, asps=asps)
    assert "g-901-01" not in by_id and top == "g-902-01", err   # blocked, so not in the pool
    assert "oc-001 is OPEN with 1 live goal(s)" in err and "0 selectable" in err
    # control: the same lane with a selectable goal says nothing of the kind
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world)
    assert top == "g-901-01" and "0 selectable" not in err


def test_a_reducer_only_row_beside_a_proving_row_leaves_the_proving_row_on_top(
        monkeypatch, tmp_path, capsys):
    """: the focus floor yields to a proving pick by returning NO pick, so the
    reducer-only floor saw no prior hoist and wrote index 0 over it. The REAL cmd_select,
    the reducer role, four live workers."""
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger())
    lanes = _two_lanes() + [{"id": "asp-903", "title": "Reducer lane", "status": "active",
                             "goals": [_goal("g-903-01", executable_by_role="reducer")]}]
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world, asps=lanes,
                              reducer_workers=4)
    assert "g-903-01" in by_id                       # the reducer-only row is in the pool
    assert "strategic-focus floor yielded" in err    # the focus floor left the proof on top
    assert top == "g-901-01", f"a later floor hoisted over the proving pick: {err}"
    # control: with nothing to yield to (no directive, criterion off) the same floor DOES
    # take index 0, so the green arm above is the yield at work and not an inert floor
    by_id, top, err = _select(monkeypatch, tmp_path, capsys, world, asps=lanes,
                              reducer_workers=4, focus=False,
                              config={"enabled": False, "prove_weight": 5.0, "gate_penalty": 1.5})
    assert top == "g-903-01", err


# ── the close gate predicate ──────────────────────────────────────────────────

def test_close_gate_refuses_the_proving_lane_while_the_outcome_is_open(tmp_path):
    _write_ledger(tmp_path, _ledger())
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, meta_dir=tmp_path)
    assert r["gated"] and r["would_block"] and r["override_applied"] is None
    assert "oc-001" in r["message"] and ACCEPTANCE in r["message"]
    assert "instructed < required organic" in r["message"]
    assert outcome_proof.OVERRIDE_FLAG in r["remedy"]
    assert not (tmp_path / "override-bypass-ledger.jsonl").exists()


def test_close_gate_allows_it_with_the_override_and_audits_it(tmp_path):
    _write_ledger(tmp_path, _ledger())
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, meta_dir=tmp_path,
                                     override="owner accepted the demo", caller="test")
    assert r["gated"] and not r["would_block"]
    assert r["override_applied"] == "owner accepted the demo"
    recs = [json.loads(l) for l in
            (tmp_path / "override-bypass-ledger.jsonl").read_text(encoding="utf-8").splitlines()
            if l.strip()]
    assert len(recs) == 1
    rec = recs[0]
    assert rec["gate"] == outcome_proof.GATE_ID and rec["asp_id"] == "asp-901"
    assert rec["outcome_ids"] == ["oc-001"] and rec["justification"] == "owner accepted the demo"
    assert "slots_filled" not in rec   # a single-gate record (gate-overrides.md)


def test_close_gate_passes_every_other_close(tmp_path):
    assert outcome_proof.evaluate_close("asp-901", world_dir=tmp_path)["basis"] == "ledger-absent"
    _write_ledger(tmp_path, _ledger(gates=("asp-902",)))
    assert not outcome_proof.evaluate_close("asp-902", world_dir=tmp_path)["gated"]  # gated lane
    assert not outcome_proof.evaluate_close("asp-903", world_dir=tmp_path)["gated"]  # unrelated
    _write_ledger(tmp_path, _ledger(level="organic"))
    assert not outcome_proof.evaluate_close("asp-901", world_dir=tmp_path)["gated"]  # proven


def test_close_gate_on_an_unreadable_ledger_holds_only_a_named_aspiration(tmp_path):
    _write_ledger(tmp_path, "outcomes: [ {id: oc-001, proven_by: [asp-901]\n")
    held = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path)
    assert held["would_block"] and held["basis"] == "ledger-unreadable"
    passed = outcome_proof.evaluate_close("asp-90", world_dir=tmp_path)   # token boundary
    assert not passed["gated"] and passed["warnings"]


def test_close_gate_holds_a_named_aspiration_in_a_ledger_that_is_not_utf8(tmp_path):
    # A UTF-16 save or a cp1252 byte used to leave raw_text empty, so the hold matched
    # nothing and every close passed (fresh-eyes 2026-12-06, undecodable ledger).
    text = yaml.safe_dump(_ledger(), sort_keys=False)
    smart_quoted = text.replace("A fixture", chr(0x201C) + "A fixture")
    p = _write_ledger(tmp_path, "")
    for raw in (text.encode("utf-16"), smart_quoted.encode("cp1252")):
        p.write_bytes(raw)
        held = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path)
        assert held["would_block"] and held["basis"] == "ledger-unreadable", held
        assert not outcome_proof.evaluate_close("asp-903", world_dir=tmp_path)["gated"]


def test_close_gate_override_warns_when_its_audit_row_cannot_be_written(tmp_path):
    # A failed audit append used to leave no record and no warning (fresh-eyes 2026-12-06).
    _write_ledger(tmp_path, _ledger())
    (tmp_path / outcome_proof.OVERRIDE_LEDGER).mkdir()   # appending to a directory fails
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, meta_dir=tmp_path,
                                     override="owner accepted the demo", caller="test")
    assert r["override_applied"] == "owner accepted the demo" and not r["would_block"]
    assert any("audit row was not written" in w for w in r["warnings"]), r["warnings"]


def test_the_cli_status_write_is_refused_while_open(monkeypatch, tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger())
    live = world / "aspirations.jsonl"
    _write_queue(live, [{"id": "asp-901", "status": "active", "goals": []}])
    before = live.read_bytes()
    monkeypatch.setattr(aspirations, "LIVE_PATH", live)
    monkeypatch.setattr(aspirations, "WORLD_DIR", world)
    monkeypatch.setattr(aspirations, "META_DIR", tmp_path)
    with pytest.raises(SystemExit) as exc:
        aspirations.cmd_update_asp_field(
            argparse.Namespace(asp_id="asp-901", field="status", value="completed"))
    assert exc.value.code == 1
    assert live.read_bytes() == before


def test_the_cli_status_write_checks_the_queue_it_writes(monkeypatch, tmp_path):
    # --source agent points LIVE_PATH at the agent's own queue, so the CLI close
    # gate must evaluate the agent queue, not a hard-coded "world" (finding
    # 2026-12-09, "the outcome-ledger queue fix missed two readers", item 1).
    world = tmp_path / "world"
    world.mkdir()
    live = tmp_path / "agent" / "aspirations.jsonl"
    monkeypatch.setattr(aspirations, "LIVE_PATH", live)
    monkeypatch.setattr(aspirations, "WORLD_DIR", world)
    monkeypatch.setattr(aspirations, "META_DIR", tmp_path)
    # An agent-queue lane gates the agent's own asp-901: the close is refused.
    _write_ledger(world, _ledger(queue="agent"))
    _write_queue(live, [{"id": "asp-901", "status": "active", "goals": []}])
    before = live.read_bytes()
    with pytest.raises(SystemExit) as exc:
        aspirations.cmd_update_asp_field(argparse.Namespace(
            source="agent", asp_id="asp-901", field="status", value="completed"))
    assert exc.value.code == 1
    assert live.read_bytes() == before
    # A world lane with the same bare id does not gate the agent queue's close.
    _write_ledger(world, _ledger())
    aspirations.cmd_update_asp_field(argparse.Namespace(
        source="agent", asp_id="asp-901", field="status", value="completed"))
    assert json.loads(live.read_text(encoding="utf-8"))["status"] == "completed"


def test_every_completion_path_calls_the_one_predicate():
    src = (REPO_ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py").read_text(
        encoding="utf-8")
    lines = src.split("\n")

    def calls(fn, name):
        return any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == name
                   for n in ast.walk(fn))

    funcs = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)]
    callers = {f.name for f in funcs if calls(f, "_outcome_proof_close_eval")}
    assert callers == {"complete", "complete_intent", "update_aspiration", "retire"}
    # Population check: any function that writes an aspiration's status to
    # completed or retired must be a caller, so a new close path fails here
    # (: retire is a close path too).
    writers = {f.name for f in funcs
               if 'asp["status"] = "completed"' in "\n".join(lines[f.lineno - 1:f.end_lineno])
               or 'asp["status"] = "retired"' in "\n".join(lines[f.lineno - 1:f.end_lineno])}
    assert writers and writers <= callers, writers - callers
    cli = (CORE_SCRIPTS / "aspirations.py").read_text(encoding="utf-8")
    cli_callers = {f.name for f in ast.walk(ast.parse(cli)) if isinstance(f, ast.FunctionDef)
                   and calls(f, "_outcome_proof_close_eval")}
    assert cli_callers == {"cmd_update_asp_field"}


# ── outcome-ledger.py: status, why, validate ──────────────────────────────────

def _lanes_world(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger(gates=("asp-902",)))
    yesterday = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    _write_queue(world / "aspirations.jsonl", [
        {"id": "asp-901", "status": "active",
         "goals": [_goal("g-901-01", status="completed", completed_at="2026-11-01")]},
        {"id": "asp-902", "status": "active",
         "goals": [_goal("g-902-01", status="completed", completed_at=yesterday),
                   _goal("g-902-02", status="completed", completed_at="2026-11-01"),
                   _goal("g-902-03")]},
    ])
    return world


def test_status_reports_orphaned_when_the_proof_lane_has_no_live_goals(tmp_path):
    world = _lanes_world(tmp_path)
    rep = olcli.status_report(world, [], now=NOW)
    (row,) = rep["outcomes"]
    assert row["open"] and row["orphaned"]
    assert row["proven_by_live"] == {"asp-901": 0} and row["gates_live"] == {"asp-902": 1}
    assert row["premature"] == ["g-902-01"]    # only the gates-lane completion inside 7 days
    # Control: a live proving goal in an AGENT queue clears ORPHANED (agent queues count).
    agent = tmp_path / "agents" / "agent-x"
    _write_queue(agent / "aspirations.jsonl",
                 [{"id": "asp-901", "status": "active", "goals": [_goal("g-901-02")]}])
    (row,) = olcli.status_report(world, [agent], now=NOW)["outcomes"]
    assert not row["orphaned"] and row["proven_by_live"] == {"asp-901": 1}


def test_status_on_an_absent_ledger_is_inert(tmp_path, capsys):
    rep = olcli.status_report(tmp_path, [])
    assert rep["present"] is False and rep["outcomes"] == []
    assert olcli._print_status(rep) == 0 and "inert" in capsys.readouterr().out


def test_why_names_the_outcome_and_the_lane(tmp_path):
    world = _lanes_world(tmp_path)
    assert olcli.why_lines("g-901-01", world, []) == (
        0, ["serves oc-001 via asp-901 (proving) -> serves: Fixture vision line."])
    assert olcli.why_lines("g-902-03", world, []) == (
        0, ["serves oc-001 via asp-902 (gated) -> serves: Fixture vision line."])
    rc, lines = olcli.why_lines("g-999-01", world, [])
    assert rc == 1 and "not found" in lines[0]


# ── : the close-gate gaps the fresh-eyes review found ────────────────

def test_zero_outcome_ledger_is_advisory_on_every_consumer(tmp_path, monkeypatch, capsys):
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, "outcomes: []\n")
    # 1. the shared predicate helper
    r = outcome_proof.evaluate_close("asp-901", world_dir=world)
    assert not r["gated"] and not r["would_block"] and r["warnings"]
    assert "ZERO outcomes" in r["warnings"][0]
    # 2. the standalone advisory helper never blocks
    adv = outcome_proof.empty_ledger_advisory(world, asp_id="asp-901")
    assert adv and "ZERO outcomes" in adv
    assert outcome_proof.empty_ledger_advisory(tmp_path) is None   # absent ledger: inert
    # 3. the selector banner
    monkeypatch.setattr(gs, "WORLD_DIR", world)
    monkeypatch.setattr(gs, "_OUTCOME_LEDGER_STATE", None)
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    lines = gs.emit_outcome_alignment_banner([])
    assert any("ZERO outcomes" in l for l in lines)
    # 4. outcome-ledger.sh status and validate
    assert olcli.main(["--world-dir", str(world), "status"]) == 0
    assert "ZERO outcomes" in capsys.readouterr().out
    assert olcli.main(["--world-dir", str(world), "validate"]) == 0
    assert "ZERO outcomes" in capsys.readouterr().out
    # Control: a non-empty ledger carries no advisory.
    _write_ledger(world, _ledger())
    assert not outcome_proof.evaluate_close("asp-901", world_dir=world)["warnings"]


def test_validate_advisory_tracks_the_loaded_ledger_not_a_literal(tmp_path, capsys):
    """: the validate branch used to pass a literal outcomes: [] to
    empty_ledger_advisory, so the ZERO-outcomes advisory fired for EVERY present
    ledger — including one that holds outcomes. Pin both directions through the
    validate command itself."""
    world = tmp_path / "world"
    world.mkdir()
    # Plant the proving lane so validate's unknown-aspiration-id check stays clean
    # (an unknown id is an ERROR, which would mask the advisory assertions).
    _write_queue(world / "aspirations.jsonl",
                 [{"id": "asp-901", "status": "active", "goals": [_goal("g-901-01")]}])
    # Direction 1 (the regression): a ledger HOLDING one outcome prints no advisory
    # from validate, and still prints its summary line.
    _write_ledger(world, _ledger())
    assert olcli.main(["--world-dir", str(world), "validate"]) == 0
    out = capsys.readouterr().out
    assert "ZERO outcomes" not in out
    assert "validate: 0 error(s), 0 warning(s)" in out
    # Control: the status command on the same ledger also prints no advisory.
    assert olcli.main(["--world-dir", str(world), "status"]) == 0
    assert "ZERO outcomes" not in capsys.readouterr().out
    # Direction 2: a genuinely empty ledger (outcomes: []) still gets the advisory.
    _write_ledger(world, "outcomes: []\n")
    assert olcli.main(["--world-dir", str(world), "validate"]) == 0
    assert "ZERO outcomes" in capsys.readouterr().out


def test_retire_of_a_proving_aspiration_is_refused_without_override(tmp_path, monkeypatch):
    _write_ledger(tmp_path, _ledger())
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, action="retire")
    assert r["gated"] and r["would_block"]
    assert "Retiring asp-901" in r["message"]
    assert "aspirations-retire.sh" in r["remedy"]
    # The audited override still opens the door, recorded as a retire.
    r2 = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, action="retire",
                                      override="owner retired the lane", caller="test")
    assert not r2["would_block"] and r2["override_applied"] == "owner retired the lane"
    rec = [json.loads(l) for l in
           (tmp_path / "override-bypass-ledger.jsonl").read_text(encoding="utf-8").splitlines()
           if l.strip()][0]
    assert rec["context"]["action"] == "retire"
    # The CLI close path refuses the write too: status=retired through
    # cmd_update_asp_field hits the same predicate.
    world = tmp_path
    live = world / "aspirations.jsonl"
    _write_queue(live, [{"id": "asp-901", "status": "active", "goals": []}])
    before = live.read_bytes()
    old_live, old_world = aspirations.LIVE_PATH, aspirations.WORLD_DIR
    aspirations.LIVE_PATH, aspirations.WORLD_DIR = live, world
    try:
        with pytest.raises(SystemExit) as exc:
            aspirations.cmd_update_asp_field(
                argparse.Namespace(asp_id="asp-901", field="status", value="retired"))
        assert exc.value.code == 1
    finally:
        aspirations.LIVE_PATH, aspirations.WORLD_DIR = old_live, old_world
    assert live.read_bytes() == before


def test_malformed_proven_by_and_duplicate_keys_are_surfaced(tmp_path):
    # A comma string in proven_by is not an id: the lane is flagged, not ungated.
    _write_ledger(tmp_path, {"outcomes": [{
        "id": "oc-001", "statement": "s", "serves": "v", "level": "unproven",
        "required_level": "organic", "acceptance": ACCEPTANCE,
        "proven_by": ["asp-1, asp-002"], "gates": [], "depends_on": [], "evidence": []}]})
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path)
    assert not r["would_block"] and r["warnings"]
    assert any("not an aspiration id" in w for w in r["warnings"])
    # A duplicate mapping key is a load error, never a silent drop.
    _write_ledger(tmp_path, "outcomes:\n- id: oc-001\n  level: organic\noutcomes:\n- id: oc-002\n")
    led = ol.load(ol.ledger_path(tmp_path))
    assert led["error"] and "DuplicateLedgerKeyError" in led["error"]
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path)
    assert not r["would_block"]   # fail-open, but never silently:
    assert r["basis"] == "ledger-unreadable" and r["warnings"]
    # validate() exits 1 on the duplicate key.
    assert olcli.main(["--world-dir", str(tmp_path), "validate"]) == 1


def test_agent_queue_asp_sharing_a_world_lane_id_is_not_gated(tmp_path):
    _write_ledger(tmp_path, _ledger(proven_by=("asp-901",)))
    # Same bare id, agent queue: the world-queue lane does not gate it.
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, source="agent")
    assert not r["gated"] and not r["would_block"]
    # The world queue still does.
    r = outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, source="world")
    assert r["gated"] and r["would_block"]
    # An entry stating queue: agent gates the agent queue, not the world one.
    _write_ledger(tmp_path, _ledger(proven_by=("asp-901",), queue="agent"))
    assert outcome_proof.evaluate_close("asp-901", world_dir=tmp_path, source="agent")["gated"]
    assert not outcome_proof.evaluate_close("asp-901", world_dir=tmp_path)["gated"]


def test_validate_cli_exit_codes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(olcli, "default_agent_dirs", lambda: [])
    world = _lanes_world(tmp_path)
    assert olcli.main(["--world-dir", str(world), "validate"]) == 0
    _write_ledger(world, _ledger(proven_by=("asp-999",)))
    assert olcli.main(["--world-dir", str(world), "validate"]) == 1
    assert "unknown aspiration asp-999" in capsys.readouterr().out
    (world / "knowledge" / "outcomes.yaml").unlink()
    assert olcli.main(["--world-dir", str(world), "validate"]) == 0
    assert "inert" in capsys.readouterr().out


# ── : NO SUCCESSOR, an attempt fell short and nothing aims to raise it ─

def _short_entry(day=date(2026, 12, 3), ref="g-901-07", level="instructed"):
    return {"date": day, "ref": ref, "level": level, "note": "fell short"}


def _successor(gid="g-901-09", status="pending", filed="2026-12-04T09:00:00", serves="oc-001"):
    return _goal(gid, status=status, created_at=filed, serves_outcome=serves)


def _row(evidence, lane=(), other=(), **ledger):
    """The census row for oc-001: `lane` goals sit in its proving aspiration
    asp-901, `other` goals in an aspiration it does not list."""
    oc = ol.normalize(_ledger(evidence=evidence, **ledger)["outcomes"][0])
    (row,) = ol.census([oc], [{"id": "asp-901", "goals": list(lane)},
                              {"id": "asp-903", "goals": list(other)}], now=NOW)
    return row


def _status_with(tmp_path, capsys, goal):
    """The printed status of a world whose newest evidence fell short and whose
    proving lane holds one goal."""
    world = tmp_path / "world"
    world.mkdir()
    _write_ledger(world, _ledger(evidence=[_short_entry()]))
    _write_queue(world / "aspirations.jsonl",
                 [{"id": "asp-901", "status": "active", "goals": [goal]}])
    assert olcli.main(["--world-dir", str(world), "status"]) == 0
    return capsys.readouterr().out.splitlines()


def test_status_prints_no_successor_beside_a_lane_busy_with_other_work(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(olcli, "default_agent_dirs", lambda: [])
    out = _status_with(tmp_path, capsys, _goal("g-901-08", created_at="2026-12-04T09:00:00"))
    assert "  proven_by: asp-901 live=1" in out
    assert not any("ORPHANED" in line for line in out)
    assert ("  NO SUCCESSOR: newest evidence g-901-07 (2026-12-03) reads instructed, below "
            "organic, and no live proving-lane goal filed since carries serves_outcome: oc-001"
            ) in out


def test_status_prints_no_such_line_when_a_linked_goal_was_filed_since(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(olcli, "default_agent_dirs", lambda: [])
    out = _status_with(tmp_path, capsys, _successor())
    assert "  proven_by: asp-901 live=1" in out
    assert not any("NO SUCCESSOR" in line for line in out)


@pytest.mark.parametrize("lane, other", [
    pytest.param([_goal("g-901-08", created_at="2026-12-04T09:00:00")], [], id="no-link"),
    pytest.param([_successor(serves="oc-002")], [], id="names-another-outcome"),
    pytest.param([_successor(status="completed")], [], id="already-closed"),
    pytest.param([_successor(filed="2026-12-02T23:59:59")], [], id="filed-before-the-entry"),
    pytest.param([_goal("g-901-09", serves_outcome="oc-001")], [], id="no-filing-time"),
    pytest.param([], [_successor()], id="outside-the-proving-lanes"),
])
def test_a_goal_that_is_not_a_successor_leaves_the_line_up(lane, other):
    assert _row([_short_entry()], lane, other)["no_successor"] == {
        "ref": "g-901-07", "date": "2026-12-03", "level": "instructed"}


@pytest.mark.parametrize("goal", [
    pytest.param(_successor(), id="pending"),
    pytest.param(_successor(status="in-progress"), id="in-progress"),
    pytest.param(_successor(filed="2026-12-03T00:00:00"), id="filed-the-day-of-the-entry"),
])
def test_a_successor_clears_the_line(goal):
    assert _row([_short_entry()], [goal])["no_successor"] is None


def test_the_newest_evidence_entry_decides():
    short = _short_entry()
    met = _short_entry(day=date(2026, 12, 4), ref="g-901-10", level="organic")
    # A newer entry at the required level: nothing to chase, in either list order.
    assert _row([short, met])["no_successor"] is None
    assert _row([met, short])["no_successor"] is None
    # A newer short entry brings the line back, and so does a later-listed one on
    # the same date.
    later = _short_entry(day=date(2026, 12, 5), ref="g-901-11")
    assert _row([later, met])["no_successor"]["ref"] == "g-901-11"
    tie = _short_entry(day=met["date"], ref="g-901-12")
    assert _row([met, tie])["no_successor"]["ref"] == "g-901-12"


def test_a_proven_outcome_and_one_with_no_evidence_get_no_line():
    assert _row([_short_entry()], level="organic")["no_successor"] is None
    assert _row([])["no_successor"] is None
    assert _row([_short_entry()])["no_successor"]   # control: same entry, open outcome


def test_a_zoned_evidence_time_compares_with_naive_goal_times():
    at_noon = [_short_entry(day=datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc))]
    assert _row(at_noon, [_successor(filed="2026-12-03T13:00:00")])["no_successor"] is None
    assert _row(at_noon, [_successor(filed="2026-12-03T11:00:00")])["no_successor"]


def test_the_link_field_is_one_the_goal_store_accepts():
    import _goal_fields
    assert _goal_fields.is_known(ol.LINK_FIELD)
