"""test_goal_selector_lane_pin_filter.py --  ranking-time lane pin.

A lane pin is EXCLUSIONARY ("take ONLY x, y, z"), and every selector mechanism
that honors a user directive is ADDITIVE, so before this change a pinned-out goal
was scored, surfaced as the pinned agent's top pick, and refused only at claim
time (guard-2912). collect_candidates now drops, for the CALLING agent, exactly
the goals the claim-time gate (gates.lane_pin.evaluate) would refuse, and
collect_blocked classifies the same goals not_my_lane -- the exact inverse, so a
goal is a candidate XOR blocked, never both and never neither (guard-1698).

Coverage:
  * unit: the pinned agent's candidates omit the out-of-lane goal; an unpinned
    agent sees it (and pays nothing: no per-goal gate call).
  * unit: only `would_block` drops a goal -- an `ambiguous` goal (matches BOTH
    lanes) stays, exactly as at claim; deleting the registry row lifts the filter.
  * unit: collect_blocked is the exact inverse (partition, synth blocker_ref).
  * unit: fail-open on an absent or unreadable registry.
  * unit: the filter writes NO gate-firing records (positive control: a plain
    evaluate() does), and the telemetry switch itself.
  * E2E: cmd_select omits the goal, reports pinned_out_count on stderr and the
    verdict sidecar's banners, and an emptied pool says so in the all_blocked
    object; an unpinned agent's output carries no trace of the feature.

The registry fixture is SYNTHETIC and domain-free. Its verdicts are asserted
FIRST (test_fixture_verdicts_are_as_designed), so a fixture that silently stopped
classifying cannot turn every other test into a vacuous pass (guard-2421).
"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")

import gates.lane_pin as lp  # noqa: E402  (first, so goal-selector's own import reuses THIS module object)

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


PINNED = "pinnedagent"
UNPINNED = "otheragent"

_IN_CELL = ("RUN WIDGET SESSIONS: headless widget sessions on staging; "
            "widget session log capture; relay and host plugin fixes only.")
_OUT_CELL = ("ALL CODE work: gadget scripts, workflow files, analyzers, "
             "framework scripts, log analysis.")


def _registry(rows=None):
    """A capability-routing document with a Standing Lane Pins section."""
    if rows is None:
        rows = (f"| pin-t01 | {PINNED} | {_IN_CELL} | {_OUT_CELL} | "
                f"2026-08-06 | user directive | user directive only |\n")
    return ("# Capability Routing\n\n## Standing Lane Pins\n\n"
            "| id | agent | in-lane | out-of-lane | pinned | provenance | expires |\n"
            "|----|-------|---------|-------------|--------|------------|---------|\n"
            + rows + "\n## Later Section\n\nUnrelated.\n")


def _goal(gid, title):
    return {"id": gid, "title": title, "status": "pending",
            "participants": ["agent"], "category": "ops", "priority": "MEDIUM"}


G_OUT = _goal("g-out", "Fix gadget scripts retry logic")
G_IN = _goal("g-in", "Run widget sessions on staging")
G_NEUTRAL = _goal("g-neutral", "Review quarterly budget notes")
G_AMBIGUOUS = _goal("g-ambiguous", "Capture widget session log for gadget scripts")
ALL_GOALS = [G_OUT, G_IN, G_NEUTRAL, G_AMBIGUOUS]


def _asps(goals):
    return [{"id": "asp-test", "status": "active", "goals": goals}]


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    """Point the selector at a tmp world holding the synthetic registry, pin the
    roster and the runner capabilities, and start each test with a clean drop set."""
    reg = tmp_path / "conventions" / "capability-routing.md"
    reg.parent.mkdir(parents=True)
    reg.write_text(_registry(), encoding="utf-8")
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(gs, "AGENT_NAME", PINNED)
    monkeypatch.setattr(gs, "_get_runner_capabilities", lambda: set())
    monkeypatch.setattr(lp, "_roster", lambda: {"alpha", PINNED, UNPINNED})
    gs._LANE_PINNED_OUT.clear()
    gs._LANE_IN.clear()
    yield reg
    gs._LANE_PINNED_OUT.clear()
    gs._LANE_IN.clear()


def _ids(candidates):
    return {c["goal"]["id"] for c in candidates}


# ── the fixture itself ────────────────────────────────────────────────────────

def test_fixture_verdicts_are_as_designed():
    """The claim gate's verdict on each fixture goal. Every other test leans on
    these four classifications, so they are asserted rather than assumed."""
    def verdict(goal):
        return lp.evaluate(PINNED, goal, registry_text=_registry(), telemetry=False)
    assert verdict(G_OUT)["would_block"] is True
    assert verdict(G_OUT)["verdict"] == "out-of-lane"
    assert verdict(G_IN)["would_block"] is False
    assert verdict(G_IN)["verdict"] == "in-lane"
    assert verdict(G_IN)["reason"] == "in-lane"
    assert verdict(G_NEUTRAL)["would_block"] is False
    # The gate words an unmatched goal `in-lane` too; only the reason tells them apart.
    assert verdict(G_NEUTRAL)["reason"] == "in-lane-or-unmatched"
    amb = verdict(G_AMBIGUOUS)
    assert amb["would_block"] is False and amb["verdict"] == "ambiguous", amb


# ── the collection-time filter ────────────────────────────────────────────────

def test_pinned_out_goal_never_appears_for_the_pinned_agent():
    cands = gs.collect_candidates(_asps(ALL_GOALS), source="world")
    assert "g-out" not in _ids(cands), "pinned-out goal must not be ranked"
    assert _ids(cands) == {"g-in", "g-neutral", "g-ambiguous"}, _ids(cands)
    assert gs._LANE_PINNED_OUT == {"g-out"}, gs._LANE_PINNED_OUT


def test_the_same_goal_appears_for_an_unpinned_agent(monkeypatch):
    """The pin binds ONE agent. Everyone else keeps the goal (that is what makes
    dropping it safe: it is guaranteed to the fleet, not hidden from it)."""
    monkeypatch.setattr(gs, "AGENT_NAME", UNPINNED)
    cands = gs.collect_candidates(_asps(ALL_GOALS), source="world")
    assert _ids(cands) == {"g-out", "g-in", "g-neutral", "g-ambiguous"}, _ids(cands)
    assert gs._LANE_PINNED_OUT == set()


def test_unpinned_agent_pays_no_per_goal_gate_call(monkeypatch):
    """Most agents hold no pin: the registry is parsed once and evaluate() is never
    reached per goal (a per-goal call re-parses the registry, ~1.3 ms each)."""
    monkeypatch.setattr(gs, "AGENT_NAME", UNPINNED)
    assert gs._lane_pin_check() is None

    def boom(*a, **k):
        raise AssertionError("evaluate() must not run for an unpinned agent")
    monkeypatch.setattr(gs, "_lane_pin_eval", boom)
    assert len(gs.collect_candidates(_asps(ALL_GOALS), source="world")) == 4


def test_ambiguous_goal_stays_a_candidate():
    """Only would_block drops a goal. A goal matching BOTH lanes is allowed at
    claim, so dropping it here would be a NEW false refusal the gate never makes."""
    cands = gs.collect_candidates(_asps([G_AMBIGUOUS]), source="world")
    assert _ids(cands) == {"g-ambiguous"}
    assert gs._LANE_PINNED_OUT == set()


def test_deleting_the_pin_row_lifts_the_filter(_world):
    """A pin retires by deleting its registry row; the filter parses it live."""
    assert "g-out" not in _ids(gs.collect_candidates(_asps(ALL_GOALS), source="world"))
    _world.write_text(_registry(rows=""), encoding="utf-8")
    gs._LANE_PINNED_OUT.clear()
    cands = gs.collect_candidates(_asps(ALL_GOALS), source="world")
    assert "g-out" in _ids(cands), "no row, no pin: the goal is ranked again"
    assert gs._LANE_PINNED_OUT == set()


def test_absent_registry_fails_open(_world):
    _world.unlink()
    assert gs._lane_pin_check() is None
    assert _ids(gs.collect_candidates(_asps(ALL_GOALS), source="world")) == {
        "g-out", "g-in", "g-neutral", "g-ambiguous"}


def test_unreadable_registry_fails_open_and_says_so(_world, capsys):
    """A registry that exists but cannot be read is not 'no pins': it is said on
    stderr (guard-1977) and ranks unfiltered; the claim gate still applies."""
    _world.unlink()
    _world.mkdir()  # reading a directory raises IsADirectoryError, not FileNotFoundError
    assert gs._lane_pin_check() is None
    err = capsys.readouterr().err
    assert "lane-pin registry unreadable" in err and "NOT pin-filtered" in err, err


# ── the blocked-view inverse ──────────────────────────────────────────────────

def test_blocked_view_is_the_exact_inverse():
    """Every fixture goal is a candidate XOR blocked: nothing vanishes from both
    directions (guard-1698), nothing shows in both."""
    cand_ids = _ids(gs.collect_candidates(_asps(ALL_GOALS), source="world"))
    blocked = gs.collect_blocked(_asps(ALL_GOALS))
    blocked_ids = {b["goal_id"] for b in blocked}
    assert blocked_ids == {"g-out"}, blocked
    assert cand_ids & blocked_ids == set()
    assert cand_ids | blocked_ids == {g["id"] for g in ALL_GOALS}

    entry = blocked[0]
    assert entry["block_reason"] == "not_my_lane", entry
    assert "pin-t01" in entry["block_detail"] and PINNED in entry["block_detail"], entry
    ref = entry["blocker_ref"]
    assert isinstance(ref, dict) and ref["type"] == "resource", ref
    assert ref.get("synthesized") is True and ref.get("expires_at"), ref


def test_blocked_view_is_empty_for_an_unpinned_agent(monkeypatch):
    monkeypatch.setattr(gs, "AGENT_NAME", UNPINNED)
    assert gs.collect_blocked(_asps(ALL_GOALS)) == []


# ── telemetry ─────────────────────────────────────────────────────────────────

def test_ranking_filter_writes_no_gate_firings(monkeypatch):
    """The filter asks the gate's question about EVERY candidate in one pass; a
    `block` record per goal per run would flood the retirement evaluator's input
    with events that are not claim attempts."""
    logged = []
    monkeypatch.setattr(lp, "_gate_log",
                        lambda gate_id, decision, **kw: logged.append(decision))
    # positive control: the recorder is wired, and a plain evaluate() does log.
    lp.evaluate(PINNED, G_OUT, registry_text=_registry())
    assert logged == ["block"], logged
    logged.clear()

    gs.collect_candidates(_asps(ALL_GOALS), source="world")  # drops one, keeps an ambiguous one
    gs.collect_blocked(_asps(ALL_GOALS))
    assert logged == [], "the ranking-time filter must write no firing records"


def test_telemetry_switch_changes_only_the_logging(monkeypatch):
    logged = []
    monkeypatch.setattr(lp, "_gate_log",
                        lambda gate_id, decision, **kw: logged.append(decision))
    for goal, decision in ((G_OUT, "block"), (G_AMBIGUOUS, "noop")):
        logged.clear()
        loud = lp.evaluate(PINNED, goal, registry_text=_registry())
        assert logged == [decision], (goal["id"], logged)
        logged.clear()
        quiet = lp.evaluate(PINNED, goal, registry_text=_registry(), telemetry=False)
        assert logged == [], (goal["id"], logged)
        assert quiet == loud, "the verdict must be identical either way"
    logged.clear()
    lp.evaluate(PINNED, G_OUT, registry_text=_registry(),
                override_lane_pin="written justification", telemetry=False)
    assert logged == [], "the override path is silenced too"


# ── the banner ────────────────────────────────────────────────────────────────

def test_banner_is_silent_at_zero(capsys):
    assert gs.emit_lane_pin_banner(0, PINNED) == []
    assert capsys.readouterr().err == ""


def test_banner_names_the_count_and_the_backstop(capsys):
    out = gs.emit_lane_pin_banner(3, PINNED)
    err = capsys.readouterr().err
    assert len(out) == 1 and out[0].strip() == err.strip()
    assert "pinned_out_count=3" in out[0] and repr(PINNED) in out[0]
    assert "blocked" in out[0] and "backstop" in out[0]


# ── E2E: the live cmd_select path ─────────────────────────────────────────────

def _run_cmd_select(monkeypatch, world_goals, reread_goals=None, scores=None, top=None):
    """Drive cmd_select with read_jsonl + scoring stubbed (the capability filter's
    harness). `reread_goals`, when given, is what every world read AFTER the first
    returns (the all-blocked re-read); `scores` maps goal id -> score (default 1.0).
    Returns (stdout parsed, the `banners` dict handed to the sidecar writer)."""
    reads = []

    def _rj(path):
        if path == gs.WORLD_ASP_PATH:
            reads.append(path)
            late = reread_goals is not None and len(reads) > 1
            return _asps(reread_goals if late else world_goals)
        return []  # agent queue / pipeline / archive

    seen = {}
    monkeypatch.setattr(gs, "read_jsonl", _rj)
    monkeypatch.setattr(gs, "read_wm", lambda: {"slots": {}})
    monkeypatch.setattr(gs, "load_recent_class_completions", lambda window_size=20: [])
    monkeypatch.setattr(gs, "load_exploration_params", lambda: (0.0, 0.0))
    monkeypatch.setattr(gs, "score_goal", lambda c, wm, resolved, sc, **kw: {
        "goal_id": c["goal"]["id"], "aspiration_id": c["aspiration"]["id"],
        "title": c["goal"].get("title", ""),
        "score": (scores or {}).get(c["goal"]["id"], 1.0),
        "recurring": bool(c["goal"].get("recurring")), "breakdown": {}, "raw": {}})
    monkeypatch.setattr(gs, "apply_substantive_demotion", lambda scored, cfg: None)
    monkeypatch.setattr(gs, "_record_strategy_application", lambda *a, **k: None)
    monkeypatch.setattr(gs, "write_scorer_verdict_banners",
                        lambda banners, agent_dir: seen.update(banners=banners))
    monkeypatch.setattr(gs, "AGENT_DIR", None)  # skip cross-agent collection branch

    buf = io.StringIO()
    with redirect_stdout(buf):
        gs.cmd_select(argparse.Namespace(top=top) if top else argparse.Namespace())
    return json.loads(buf.getvalue()), seen.get("banners")


def test_cmd_select_omits_the_pinned_out_goal_and_reports_the_count(monkeypatch, capsys):
    parsed, banners = _run_cmd_select(monkeypatch, ALL_GOALS)
    assert isinstance(parsed, list), parsed
    assert {r["goal_id"] for r in parsed} == {"g-in", "g-neutral", "g-ambiguous"}, parsed
    err = capsys.readouterr().err
    assert "pinned_out_count=1" in err, err
    assert banners["lane_pin"] and "pinned_out_count=1" in banners["lane_pin"][0], banners
    assert banners["errors"] == [], banners


def test_cmd_select_unpinned_output_has_no_trace_of_the_feature(monkeypatch, capsys):
    monkeypatch.setattr(gs, "AGENT_NAME", UNPINNED)
    parsed, banners = _run_cmd_select(monkeypatch, ALL_GOALS)
    assert {r["goal_id"] for r in parsed} == {"g-out", "g-in", "g-neutral", "g-ambiguous"}
    assert "pinned_out_count" not in capsys.readouterr().err
    assert banners["lane_pin"] == [], "present and empty: the emitter ran and had nothing to say"


_ALL_BLOCKED_KEYS = {"candidates", "all_blocked", "blocked_count", "by_reason",
                     "blocked_goals"}


def test_cmd_select_emptied_pool_reports_why(monkeypatch, capsys):
    """Every candidate is pinned out: the all_blocked object carries the not_my_lane
    classification and stderr carries the count, so an emptied top-K is not read as
    a quiet queue. The object's KEYS are the schema aspirations-select parses (and
    test_pace_forecast pins), so the count is not one of them."""
    only_out = [G_OUT, _goal("g-out-2", "Tune analyzers for the nightly workflow files")]
    parsed, _ = _run_cmd_select(monkeypatch, only_out)
    assert isinstance(parsed, dict) and parsed.get("all_blocked") is True, parsed
    assert set(parsed) == _ALL_BLOCKED_KEYS, set(parsed)
    assert parsed["by_reason"].get("not_my_lane") == 2, parsed
    assert {b["goal_id"] for b in parsed["blocked_goals"]} == {"g-out", "g-out-2"}
    assert "pinned_out_count=2" in capsys.readouterr().err


def test_cmd_select_all_blocked_output_for_an_unpinned_agent_is_unchanged(monkeypatch, capsys):
    """Same object, same keys, and no banner: the feature leaves no trace."""
    monkeypatch.setattr(gs, "AGENT_NAME", UNPINNED)
    blocked_goal = dict(_goal("g-held", "Held item"), status="blocked",
                        defer_reason="waiting on an external signal")
    parsed, _ = _run_cmd_select(monkeypatch, [blocked_goal])
    assert isinstance(parsed, dict) and parsed.get("all_blocked") is True, parsed
    assert set(parsed) == _ALL_BLOCKED_KEYS, set(parsed)
    assert "pinned_out_count" not in capsys.readouterr().err


def test_reread_after_an_empty_first_pass_does_not_double_count(monkeypatch, capsys):
    """The all-blocked re-read re-collects the same goals; the drop set is a set
    and is cleared before the retry, so the reported count is the pass that decided."""
    _run_cmd_select(monkeypatch, [G_OUT])
    err = capsys.readouterr().err
    assert err.count("pinned_out_count=") == 1 and "pinned_out_count=1 " in err, err


def test_the_retry_pass_counts_only_its_own_drops(monkeypatch, capsys):
    """The first read holds two pinned-out goals; by the re-read one of them is gone.
    The count reported is the pass that decided (1), not the union of both passes."""
    g_out_2 = _goal("g-out-2", "Tune analyzers for the nightly workflow files")
    parsed, _ = _run_cmd_select(monkeypatch, [G_OUT, g_out_2], reread_goals=[G_OUT])
    assert parsed.get("all_blocked") is True, parsed
    assert {b["goal_id"] for b in parsed["blocked_goals"]} == {"g-out"}, parsed
    assert "pinned_out_count=1 " in capsys.readouterr().err


def test_cmd_select_counts_only_its_own_run(monkeypatch, capsys):
    """A drop recorded by an earlier collector call in the same process (a gate that
    imports the selector and collects) must not leak into this run's report."""
    gs._LANE_PINNED_OUT.add("stale-from-an-earlier-call")
    _run_cmd_select(monkeypatch, [G_IN])
    assert "pinned_out_count" not in capsys.readouterr().err


def test_a_higher_ranked_out_of_lane_goal_is_dropped_not_out_scored(monkeypatch):
    """The failure the ranking-time filter exists for: the out-of-lane goal OUTRANKS
    the in-lane one, so an additive boost on the in-lane goal cannot lift it past
    (guard-2912). The unpinned agent's #1 is the out-of-lane goal, which is the
    positive control that out-scoring was not enough; the pinned agent never sees it."""
    scores = {"g-out": 9.0, "g-in": 2.0}
    monkeypatch.setattr(gs, "AGENT_NAME", UNPINNED)
    unpinned, _ = _run_cmd_select(monkeypatch, [G_OUT, G_IN], scores=scores)
    assert [r["goal_id"] for r in unpinned] == ["g-out", "g-in"], unpinned
    monkeypatch.setattr(gs, "AGENT_NAME", PINNED)
    pinned, _ = _run_cmd_select(monkeypatch, [G_OUT, G_IN], scores=scores)
    assert [r["goal_id"] for r in pinned] == ["g-in"], pinned


# ── : the in-lane mark a worker's walk reads ──────────────────────

def test_brief_rows_mark_only_the_in_lane_goal(monkeypatch):
    """The walk reads the brief view, so the mark has to ride it. Ambiguous and
    evidence-free goals stay unmarked, and an earlier call's mark does not leak."""
    gs._LANE_IN.add("g-neutral")
    parsed, _ = _run_cmd_select(monkeypatch, ALL_GOALS, top=10)
    assert {r["goal_id"]: r.get("lane_in", False) for r in parsed} == {
        "g-in": True, "g-neutral": False, "g-ambiguous": False}, parsed


def test_brief_rows_carry_no_mark_for_an_unpinned_agent(monkeypatch):
    monkeypatch.setattr(gs, "AGENT_NAME", UNPINNED)
    parsed, _ = _run_cmd_select(monkeypatch, ALL_GOALS, top=10)
    assert len(parsed) == 4 and not any("lane_in" in r for r in parsed), parsed
