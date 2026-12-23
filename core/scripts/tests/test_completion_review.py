"""Unit tests for completion-review.py — the mechanical half of
/aspirations-complete-review.

`_run` is replaced with a FakeStore so no live store is read or written. The
load-bearing properties: one route per aspiration shape (recurring, zombie
gates, review), the Phase 7.4 stale-blocker gate reads the config value,
signals are cancelled by a resolution word in the same sentence, the title /
priority / origin_signal mapping follows the skill, an exact live-store title
match marks a finding a duplicate, and emit-learning builds its entry only for
an intent-satisfied record.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)
CFG = {"min_blocked_hours": 24, "min_evidence_by_scope": {"sprint": 2, "project": 3, "initiative": 5}}


def _load():
    spec = importlib.util.spec_from_file_location("completion_review", str(SCRIPT_DIR / "completion-review.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod():
    return _load()


def goal(gid, status="completed", **kw):
    g = {"id": gid, "title": f"title {gid}", "status": status, "category": "infra",
         "verification": {"outcomes": [f"outcome of {gid}"]}}
    g.update(kw)
    return g


def asp(goals, **kw):
    a = {"id": "asp-9", "title": "Ship X", "motivation": "make X reliable", "scope": "project",
         "sessions_active": 3, "goals": goals}
    a.update(kw)
    return a


class FakeStore:
    def __init__(self, aspiration, exps=None, query=None, traj=None, fail=()):
        self.asp = aspiration
        self.exps = exps or {}
        self.query = query or []
        self.traj = traj if traj is not None else {"current_velocity": 0.1, "plateau_detected": False}
        self.fail = set(fail)
        self.calls = []

    def run(self, name, *argv, stdin=None):
        self.calls.append((name, argv, stdin))
        if name in self.fail:
            return 1, "", "down"
        if name == "aspirations-read.sh":
            return 0, json.dumps(self.asp), ""
        if name == "experience-read.sh":
            return 0, json.dumps(self.exps.get(argv[1], [])), ""
        if name == "aspirations-query.sh":
            return 0, json.dumps(self.query), ""
        if name == "aspiration-trajectory.sh":
            return 0, json.dumps(self.traj), ""
        if name == "reasoning-bank-add.sh":
            return 0, '{"id": "rb-1"}', ""
        raise AssertionError(name)


def scan(mod, monkeypatch, store, **kw):
    monkeypatch.setattr(mod, "_run", store.run)
    return mod.scan("asp-9", "world", now=NOW, cfg=CFG, **kw)


# --- routes -----------------------------------------------------------------

def test_recurring_with_open_work(mod, monkeypatch):
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1", recurring=True), goal("g-2", "pending")])))
    assert r["route"] == "recurring_open"


def test_functionally_complete_fires_once(mod, monkeypatch):
    goals = [goal("g-1", recurring=True, status="pending"), goal("g-2"), goal("g-3", "skipped")]
    assert scan(mod, monkeypatch, FakeStore(asp(goals)))["route"] == "functionally_complete"
    r = scan(mod, monkeypatch, FakeStore(asp(goals, functionally_complete_at="2026-12-01T00:00:00")))
    assert r["route"] == "already_processed"


def test_pending_work_is_not_a_zombie(mod, monkeypatch):
    goals = [goal("g-1"), goal("g-2", "blocked", blocked_since="2026-12-01T00:00:00"), goal("g-3", "pending")]
    r = scan(mod, monkeypatch, FakeStore(asp(goals)))
    assert r["route"] == "work_remains" and r["not_blocked_ids"] == ["g-3"]


def test_fresh_or_unstamped_blocker_holds_the_gate(mod, monkeypatch):
    goals = [goal("g-1"), goal("g-2", "blocked", blocked_since="2026-12-18T00:00:00"),
             goal("g-3", "blocked", blocked_since=None)]
    r = scan(mod, monkeypatch, FakeStore(asp(goals)))
    assert r["route"] == "blockers_fresh"
    assert {f["id"] for f in r["fresh"]} == {"g-2", "g-3"}


def test_stale_blockers_make_an_intent_candidate(mod, monkeypatch):
    goals = [goal("g-1"), goal("g-2"), goal("g-3", "blocked", blocked_since="2026-12-10T00:00:00")]
    r = scan(mod, monkeypatch, FakeStore(asp(goals)))
    assert r["route"] == "intent_candidate"
    assert r["superseded_goal_ids"] == ["g-3"] and r["min_evidence"] == 3
    assert [g["id"] for g in r["completed_goals"]] == ["g-1", "g-2"]
    assert r["completed_goals"][0]["outcomes"] == ["outcome of g-1"]


def test_gate_reads_the_configured_hours(mod, monkeypatch):
    goals = [goal("g-1"), goal("g-3", "blocked", blocked_since="2026-12-17T00:00:00")]  # 36h
    monkeypatch.setattr(mod, "_run", FakeStore(asp(goals)).run)
    assert mod.scan("asp-9", now=NOW, cfg=dict(CFG, min_blocked_hours=24))["route"] == "intent_candidate"
    assert mod.scan("asp-9", now=NOW, cfg=dict(CFG, min_blocked_hours=48))["route"] == "blockers_fresh"


def test_unreadable_aspiration_is_a_failure(mod, monkeypatch):
    r = scan(mod, monkeypatch, FakeStore(asp([]), fail={"aspirations-read.sh"}))
    assert r["route"] is None and r["failures"]


# --- review findings ----------------------------------------------------------

def test_abandoned_goal_keeps_its_title(mod, monkeypatch):
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1"), goal("g-2", "expired", priority="LOW")])))
    f = [x for x in r["findings"] if x["type"] == "abandoned_goal"][0]
    assert f["proposed_title"] == "title g-2" and f["priority"] == "LOW"
    assert f["origin_signal"] == "parent_aspiration:asp-9"


def test_partial_outcome_without_experience(mod, monkeypatch):
    g = goal("g-1", verification={"outcomes": ["schema done; migration not yet run"]})
    r = scan(mod, monkeypatch, FakeStore(asp([g])))
    f = r["findings"][0]
    assert f["type"] == "partial_completion" and f["proposed_title"] == "Idea: Complete title g-1"
    assert f["origin_signal"] == "idea:completion-review-asp-9"


def test_resolution_word_in_the_same_sentence_cancels_a_signal(mod):
    assert mod.signals_in("The bug in the parser was fixed.") == []
    hits = mod.signals_in("The bug in the parser was fixed. A mismatch remains in the loader.")
    assert [h["signal"] for h in hits] == ["unfixed_bug"]
    assert "loader" in hits[0]["match"]


def test_signal_maps_to_unblock_or_idea(mod, monkeypatch):
    exps = {"g-1": [{"id": "exp-1", "summary": "Failure caused by a stale cache. Worth exploring a TTL."}]}
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1")]), exps=exps))
    by = {f["type"]: f for f in r["findings"]}
    assert by["unresolved_root_cause"]["proposed_title"].startswith("Unblock: Fix ")
    assert by["unresolved_root_cause"]["priority"] == "HIGH"
    assert by["unresolved_root_cause"]["origin_signal"] == "unblock:completion-review-asp-9"
    assert by["unacted_idea"]["proposed_title"].startswith("Idea: ")
    assert by["unacted_idea"]["source_experience"] == "exp-1"


def test_exact_live_title_match_is_a_duplicate(mod, monkeypatch):
    query = [{"goal_id": "g-77", "asp_id": "asp-2", "title": "title g-2", "status": "pending"}]
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1"), goal("g-2", "skipped")]), query=query))
    assert r["findings"] == [] and r["duplicates"][0]["goal_id"] == "g-2"


def test_the_finding_never_dedups_against_itself(mod, monkeypatch):
    query = [{"goal_id": "g-2", "asp_id": "asp-9", "title": "title g-2", "status": "skipped"}]
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1"), goal("g-2", "skipped")]), query=query))
    assert len(r["findings"]) == 1 and r["findings"][0]["dedup_hits"] == []


def test_near_hits_are_shown_not_decided(mod, monkeypatch):
    query = [{"goal_id": "g-80", "asp_id": "asp-3", "title": "something close", "status": "completed"}]
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1"), goal("g-2", "skipped")]), query=query))
    assert r["findings"][0]["dedup_hits"][0]["goal_id"] == "g-80"


def test_review_carries_motivation_needle_and_followup_cap(mod, monkeypatch):
    goals = [goal(f"g-{i}") for i in range(10)]
    r = scan(mod, monkeypatch, FakeStore(asp(goals, supply_evidence={"needle": "p95 < 200ms"})))
    assert r["needle"] == "p95 < 200ms" and r["completed_count"] == 10
    assert r["followups_allowed"] is False


def test_failed_experience_read_is_reported(mod, monkeypatch):
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1")]), fail={"experience-read.sh"}))
    assert r["route"] == "review" and any("experience-read.sh" in f for f in r["failures"])


# --- maturity -----------------------------------------------------------------

@pytest.mark.parametrize("traj,scope,sessions,verdict", [
    ({"current_velocity": 0.9}, "project", 5, "deepen_velocity"),
    ({"current_velocity": 0.9}, "sprint", 5, "archive"),
    ({"current_velocity": None}, "initiative", 2, "deepen_sessions"),
    ({"current_velocity": 0.1, "plateau_detected": True}, "project", 3, "plateau_archive"),
    ({"current_velocity": 0.1}, "project", 3, "archive"),
])
def test_maturity_verdicts(mod, traj, scope, sessions, verdict):
    assert mod.maturity(asp([], scope=scope, sessions_active=sessions), traj)["verdict"] == verdict


def test_trajectory_failure_leaves_maturity_unset(mod, monkeypatch):
    r = scan(mod, monkeypatch, FakeStore(asp([goal("g-1")]), fail={"aspiration-trajectory.sh"}))
    assert r["maturity_if_no_new_goals"] is None and r["failures"]


# --- emit-learning ------------------------------------------------------------

def test_learning_entry_counts_and_tags(mod):
    goals = [goal("g-1"), goal("g-2", category="data"), goal("g-3", "superseded", category="ops"), goal("g-4")]
    a = asp(goals, intent_satisfaction={"evidence_goal_ids": ["g-1", "g-2"], "superseded_goal_ids": ["g-3"],
                                        "rationale": "make X reliable was met by g-1 and g-2"})
    e = mod.learning_entry(a)
    assert e["applies_to"] == "any" and e["category"] == "meta-strategy" and e["type"] == "success"
    assert "Evidence: 2 completed goals (50% of planned)" in e["content"]
    assert "Effective/planned scope ratio: 2 / 4" in e["content"]
    assert e["tags"][:3] == ["intent-satisfaction", "meta-strategy", "project"]
    assert set(e["tags"][3:]) == {"infra", "data"}
    assert e["title"] == "Intent satisfaction pattern: make X reliable"


def test_emit_learning_refuses_a_plain_closure(mod, monkeypatch):
    store = FakeStore(asp([goal("g-1")]))
    monkeypatch.setattr(mod, "_run", store.run)
    r = mod.emit_learning("asp-9")
    assert r["written"] is False and r["failures"]
    assert not [c for c in store.calls if c[0] == "reasoning-bank-add.sh"]


def test_emit_learning_writes_one_entry(mod, monkeypatch):
    a = asp([goal("g-1"), goal("g-2", "superseded")],
            intent_satisfaction={"evidence_goal_ids": ["g-1"], "superseded_goal_ids": ["g-2"], "rationale": "r"})
    store = FakeStore(a)
    monkeypatch.setattr(mod, "_run", store.run)
    r = mod.emit_learning("asp-9")
    writes = [c for c in store.calls if c[0] == "reasoning-bank-add.sh"]
    assert r["written"] is True and len(writes) == 1
    assert json.loads(writes[0][2])["applies_to"] == "any"


def test_dry_run_writes_nothing(mod, monkeypatch):
    a = asp([goal("g-1")], intent_satisfaction={"evidence_goal_ids": ["g-1"], "rationale": "r"})
    store = FakeStore(a)
    monkeypatch.setattr(mod, "_run", store.run)
    assert mod.emit_learning("asp-9", dry_run=True)["entry"]
    assert not [c for c in store.calls if c[0] == "reasoning-bank-add.sh"]


def test_live_config_has_the_keys(mod):
    cfg = mod.load_config()
    assert cfg["min_blocked_hours"] > 0 and "project" in cfg["min_evidence_by_scope"]
