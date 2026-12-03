"""test_compaction_primer_selector_term.py:  unit 2, the consumer of the boundary-primer flag.

Pins the raw value (routine 1.0, short 0.5, anything else 0.0, nothing at all without a flag), the role
gate (the reducer only, by the system's own role predicate: a Body, an observer and an ad-hoc run read
nothing, and neither does an absent, malformed, expiry-less or expired flag), that score_goal carries the
key and that the weight alone decides whether it counts (rb-215: an absent key is off, 0 is the
kill-switch), the entries every criterion owes (manifest, seed, registry, session manifest), and the
wiring: cmd_select feeds the term before the scoring loop, because a term nothing feeds is inert forever
(the g-306-227 shape).
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

SELECTOR_SRC = (CORE_SCRIPTS / "goal-selector.py").read_text(encoding="utf-8")
TS = "%Y-%m-%dT%H:%M:%S"
KEY = "compaction_primer_bonus"
FLAG = {"armed_at": "2026-11-30T04:00:00", "expires_at": "2026-11-30T04:45:00", "zone": "tight"}


def _live_flag(minutes_left=30):
    """A flag that is live against the real clock, which is what the selector's reader consults."""
    now = datetime.now()
    return {"armed_at": (now - timedelta(minutes=5)).strftime(TS),
            "expires_at": (now + timedelta(minutes=minutes_left)).strftime(TS), "zone": "tight"}


def _agent_dir(tmp_path, flag, running_sid="sid-run"):
    ad = tmp_path / "agent"
    (ad / "session").mkdir(parents=True)
    (ad / "session" / "running-session-id").write_text(running_sid + "\n", encoding="utf-8")
    if flag is not None:
        body = flag if isinstance(flag, str) else json.dumps(flag)
        (ad / "session" / "compaction-primer.json").write_text(body, encoding="utf-8")
    return ad


def _as_reducer(monkeypatch, sid="sid-run"):
    monkeypatch.delenv("BODY_ROLE", raising=False)
    monkeypatch.setenv("MIND_SID", sid)


# ---- the raw value ------------------------------------------------------------------------------


def test_no_flag_means_zero_for_every_goal():
    for goal in ({"outcome_class": "routine"}, {"estimated_seconds": 30}, {}):
        assert gs.compaction_primer_raw(goal, {}) == 0.0
        assert gs.compaction_primer_raw(goal, None) == 0.0


def test_a_routine_goal_reads_one_and_a_short_one_half():
    assert gs.compaction_primer_raw({"outcome_class": "routine"}, FLAG) == 1.0
    assert gs.compaction_primer_raw({"estimated_seconds": 300}, FLAG) == 0.5
    assert gs.compaction_primer_raw({"estimated_seconds": 1}, FLAG) == 0.5
    assert gs.compaction_primer_raw({"estimated_seconds": 120.5}, FLAG) == 0.5


def test_routine_outranks_short_and_the_two_do_not_add():
    assert gs.compaction_primer_raw({"outcome_class": "routine", "estimated_seconds": 60}, FLAG) == 1.0


@pytest.mark.parametrize("goal", [
    {}, {"outcome_class": "deep"}, {"outcome_class": "Routine"}, {"outcome_class": None},
    {"estimated_seconds": 301}, {"estimated_seconds": 0}, {"estimated_seconds": -5},
    {"estimated_seconds": True}, {"estimated_seconds": "120"}, {"estimated_seconds": None},
    {"outcome_class": "deep", "estimated_seconds": 1500},
])
def test_a_goal_that_is_neither_routine_nor_short_reads_zero_and_never_negative(goal):
    assert gs.compaction_primer_raw(goal, FLAG) == 0.0


# ---- the role gate ------------------------------------------------------------------------------


def test_the_reducer_reads_its_live_flag(tmp_path, monkeypatch):
    ad = _agent_dir(tmp_path, _live_flag())
    _as_reducer(monkeypatch)
    got = gs.load_compaction_primer(ad)
    assert got and got["zone"] == "tight"


def test_a_worker_body_reads_nothing_even_holding_the_running_sid(tmp_path, monkeypatch):
    ad = _agent_dir(tmp_path, _live_flag())
    monkeypatch.setenv("BODY_ROLE", "worker")
    monkeypatch.setenv("MIND_SID", "sid-run")
    assert gs.load_compaction_primer(ad) == {}


def test_an_observer_or_adhoc_run_reads_nothing(tmp_path, monkeypatch):
    ad = _agent_dir(tmp_path, _live_flag())
    monkeypatch.delenv("BODY_ROLE", raising=False)
    monkeypatch.setenv("MIND_SID", "some-other-sid")
    assert gs.load_compaction_primer(ad) == {}
    monkeypatch.delenv("MIND_SID", raising=False)
    assert gs.load_compaction_primer(ad) == {}


@pytest.mark.parametrize("flag", [
    None, "{not json", json.dumps(["a", "list"]), {"armed_at": "2026-11-30T04:00:00"}, "EXPIRED",
])
def test_an_absent_malformed_expiry_less_or_expired_flag_reads_empty(tmp_path, monkeypatch, flag):
    if flag == "EXPIRED":
        flag = _live_flag(minutes_left=-1)
    ad = _agent_dir(tmp_path, flag)
    _as_reducer(monkeypatch)
    assert gs.load_compaction_primer(ad) == {}


def test_the_loader_fails_open(tmp_path, monkeypatch):
    assert gs.load_compaction_primer(None) == {}
    ad = _agent_dir(tmp_path, _live_flag())
    _as_reducer(monkeypatch)

    def boom(*_a, **_k):
        raise RuntimeError("the reader broke")

    monkeypatch.setattr(gs.compaction_primer, "live_flag", boom)
    assert gs.load_compaction_primer(ad) == {}


# ---- score_goal ---------------------------------------------------------------------------------


def _cand(goal_extra):
    goal = {"id": "g-t-cp", "title": "t", "status": "pending", "participants": ["agent"],
            "priority": "MEDIUM"}
    goal.update(goal_extra)
    return {"goal": goal, "aspiration": {"id": "asp-t"}, "source": "world"}


def _score(monkeypatch, goal_extra, primer, weights, epsilon=0.85):
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    monkeypatch.setattr(gs, "_COMPACTION_PRIMER", primer)
    monkeypatch.setattr(gs, "WEIGHTS", weights)
    return gs.score_goal(_cand(goal_extra), {}, [], [], epsilon=epsilon)


def test_score_goal_carries_the_raw_key_and_the_weight_sets_the_contribution(monkeypatch):
    w = dict(gs.WEIGHTS, **{KEY: 2.0})
    on = _score(monkeypatch, {"outcome_class": "routine"}, FLAG, w)
    assert on["raw"][KEY] == 1.0 and on["breakdown"][KEY] == 2.0
    off = _score(monkeypatch, {"outcome_class": "routine"}, {}, w)
    assert off["raw"][KEY] == 0.0 and off["breakdown"][KEY] == 0.0


def test_a_live_meta_without_the_weight_leaves_the_term_off_but_still_computed(monkeypatch):
    w = {k: v for k, v in gs.WEIGHTS.items() if k != KEY}
    r = _score(monkeypatch, {"outcome_class": "routine"}, FLAG, w)
    assert KEY not in r["breakdown"], "absent from meta means it does not count (rb-215)"
    assert r["raw"][KEY] == 1.0, "raw is set for every candidate whatever the weights say (guard-760)"


def test_weight_zero_is_the_kill_switch(monkeypatch):
    w = dict(gs.WEIGHTS, **{KEY: 0.0})
    r = _score(monkeypatch, {"outcome_class": "routine"}, FLAG, w)
    assert r["breakdown"][KEY] == 0.0


def test_the_bonus_moves_the_total_by_weight_times_raw_and_nothing_else(monkeypatch):
    w = dict(gs.WEIGHTS, **{KEY: 1.5})
    armed = _score(monkeypatch, {"outcome_class": "routine"}, FLAG, w, epsilon=0.0)["score"]
    unarmed = _score(monkeypatch, {"outcome_class": "routine"}, {}, w, epsilon=0.0)["score"]
    assert abs((armed - unarmed) - 1.5) < 0.011


def test_a_goal_that_is_neither_routine_nor_short_scores_what_it_scored_before(monkeypatch):
    w = dict(gs.WEIGHTS, **{KEY: 1.5})
    armed = _score(monkeypatch, {}, FLAG, w, epsilon=0.0)["score"]
    unarmed = _score(monkeypatch, {}, {}, w, epsilon=0.0)["score"]
    assert armed == unarmed


# ---- the entries every criterion owes -----------------------------------------------------------


def test_the_term_is_in_the_manifest_the_seed_the_registry_and_the_session_manifest():
    assert KEY in gs.KNOWN_CRITERIA
    seed = yaml.safe_load((REPO_ROOT / "core/config/meta.yaml").read_text(encoding="utf-8"))
    assert seed["initial_state"]["goal_selection_strategy"]["weights"][KEY] == 1.0
    reg = yaml.safe_load((REPO_ROOT / "core/config/scoring-criteria.yaml").read_text(encoding="utf-8"))
    assert KEY in {c["id"] for c in reg["criteria"]}
    man = yaml.safe_load((REPO_ROOT / "core/config/session-manifest.yaml").read_text(encoding="utf-8"))
    tiers = {f["file"]: f["sync_tier"] for f in man["files"]}
    assert tiers["compaction-primer.json"] == "machine_local", "a per-box flag must never sync"
    assert tiers["compaction-placement.jsonl"] == "continuity"


# ---- the wiring ---------------------------------------------------------------------------------


def test_cmd_select_feeds_the_term_before_the_scoring_loop():
    body = re.search(r"def cmd_select\(.*?(?=\ndef )", SELECTOR_SRC, re.S).group(0)
    fed = body.find("_COMPACTION_PRIMER = load_compaction_primer(AGENT_DIR)")
    scored = body.find("scored = [score_goal(")
    assert 0 <= fed < scored, "a term nothing feeds is inert forever"
    assert "global _COMPACTION_PRIMER" in body


def test_the_default_is_inert_for_every_importer_that_skips_cmd_select():
    assert re.search(r"^_COMPACTION_PRIMER: dict = \{\}$", SELECTOR_SRC, re.M)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
