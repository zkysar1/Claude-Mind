""" +  — the candidate-intake lane in precheck-eval.

Hermetic tests for cmd_candidate_intake.  The tip's ungated version (g-391-215)
is extended here with the two g-353-13754 gated tests:

  Outcome 1 (grooming-world gate): with ITERATION_OPEN_PRECHECK_SKILL unset the
  lane promotes nothing; with it set to "skip" it still promotes up to
  auto_promote_batch ids.  Two tests, each mutation-proven.

  Outcome 2 (intake pressure): while _worker_pressure_pressured() returns True
  the lane promotes no non-HIGH candidate, pinned by one test.

All other tests are carried from the tip's test file (g-391-215), adapted so
the grooming-declined env is set for tests that expect promotions.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

spec = importlib.util.spec_from_file_location(
    "precheck_eval_intake", SCRIPT_DIR / "precheck-eval.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)

APPLY = SimpleNamespace(apply=True)
DRY = SimpleNamespace(apply=False)


# ── helpers ───────────────────────────────────────────────────────────────────

def _asp(goals, asp_id="asp-901", source="world", status="active"):
    return {"id": asp_id, "source": source, "status": status, "goals": goals}


def _g(gid, status, **kw):
    return {"id": gid, "status": status, **kw}


def _rec(gid, created_at, asp_id="asp-901", source="world", **kw):
    """One live `aspirations-query.sh --goal-status candidate --full` row."""
    return {"goal_id": gid, "id": gid, "asp_id": asp_id, "source": source,
            "status": "candidate", "created_at": created_at, **kw}


def _config(enabled=True, batch=5):
    cfg = {"pipeline_low_water_mark": 3}
    if enabled is not None:
        cfg["candidate_tier"] = {"enabled": enabled, "auto_promote_batch": batch}
    return cfg


STAMP_KEY = "promoted_by"
STAMP_VAL = "starvation-failsafe"


class FakeScripts:
    """Stands in for _run_script: answers the candidate read, records writes."""

    def __init__(self, records=(), read_rc=0, fail_writes=()):
        self.records = list(records)
        self.read_rc = read_rc
        self.fail_writes = set(fail_writes)
        self.calls = []

    def __call__(self, args, input_text=None, timeout=30):
        self.calls.append(list(args))
        if args[0] == "aspirations-query.sh":
            if self.read_rc:
                return "", "daemon unreachable", self.read_rc
            return json.dumps(self.records), "", 0
        if args[0] == "aspirations-update-goal.sh":
            if args[3] in self.fail_writes:
                return "", "refused", 1
            return "{}", "", 0
        raise AssertionError(f"unexpected script call {args}")

    @property
    def writes(self):
        return [c for c in self.calls if c[0] == "aspirations-update-goal.sh"]

    @property
    def reads(self):
        return [c for c in self.calls if c[0] == "aspirations-query.sh"]


@pytest.fixture
def scripts(monkeypatch):
    def _install(**kw):
        fake = FakeScripts(**kw)
        monkeypatch.setattr(pe, "_run_script", fake)
        return fake
    return _install


@pytest.fixture(autouse=True)
def decisions(monkeypatch):
    rows = []
    monkeypatch.setattr(pe, "log_script_decision",
                        lambda name, rec: rows.append((name, rec)))
    return rows


@pytest.fixture(autouse=True)
def grooming_declined(monkeypatch):
    """Set ITERATION_OPEN_PRECHECK_SKILL=skip so the lane runs.

    Tests that specifically test the grooming gate override this with
    monkeypatch.delenv or monkeypatch.setenv.
    """
    monkeypatch.setenv("ITERATION_OPEN_PRECHECK_SKILL", "skip")


def _candidates(n, start_day=1, priority="MEDIUM"):
    """n candidates in asp-901, created one day apart (oldest first)."""
    goals = [_g(f"g-901-{10 + i}", "candidate", priority=priority)
             for i in range(n)]
    recs = [_rec(f"g-901-{10 + i}", f"2026-09-{start_day + i:02d}T00:00:00",
                 priority=priority) for i in range(n)]
    return goals, recs


def _stamp_of(call):
    """Extract promoted_by from either call shape:
    (a) --ledger-evidence <json>  (no-trigger path)
    (b) status <json-body>        (trigger path: body = {value, ledger_evidence, ...})
    """
    for i, a in enumerate(call):
        if a == "--ledger-evidence":
            try:
                return json.loads(call[i + 1]).get(STAMP_KEY)
            except (json.JSONDecodeError, IndexError):
                return None
        if a == "status":
            # trigger path: the next arg is a JSON body with ledger_evidence nested
            try:
                body = json.loads(call[i + 1])
                ev = body.get("ledger_evidence", {})
                if isinstance(ev, dict):
                    return ev.get(STAMP_KEY)
            except (json.JSONDecodeError, IndexError):
                pass
    return None


# ── kill switch OFF: no read, no write, no flag ───────────────────────────────

def test_candidate_tier_off_is_noop(scripts):
    goals, recs = _candidates(5)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(enabled=False), [_asp(goals)])
    assert r["candidate_tier"] == "off"
    assert r["flags"] == []
    assert fake.reads == [] and fake.writes == []


@pytest.mark.parametrize("cfg", [
    _config(enabled=None),
    _config(enabled="true"),
    {"pipeline_low_water_mark": 3},
])
def test_missing_or_nontrue_enabled_reads_off(cfg, scripts):
    fake = scripts(records=[])
    r = pe.cmd_candidate_intake(APPLY, cfg, [_asp([])])
    assert r["candidate_tier"] == "off"
    assert fake.reads == [] and fake.writes == []


# ── Outcome 1: grooming-world gate ────────────────────────────────────────────

def test_grooming_world_promotes_nothing(scripts, monkeypatch):
    """When ITERATION_OPEN_PRECHECK_SKILL is unset the lane promotes nothing
    (groom.py owns candidate movement in a grooming world)."""
    monkeypatch.delenv("ITERATION_OPEN_PRECHECK_SKILL", raising=False)
    goals, recs = _candidates(8)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["grooming"] == "present"
    assert r.get("would_promote", []) == []
    assert r.get("promoted", []) == []
    assert fake.writes == []


def test_grooming_declined_promotes_up_to_batch(scripts):
    """With ITERATION_OPEN_PRECHECK_SKILL=skip the lane promotes up to
    auto_promote_batch oldest candidates (the grooming_declined fixture sets this)."""
    goals, recs = _candidates(8)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["grooming"] == "declined"
    assert len(r["promoted"]) == 5
    assert len(fake.writes) == 5


# ── Outcome 2: intake-pressure check ─────────────────────────────────────────

def test_pressure_blocks_non_high_candidates(scripts, monkeypatch):
    """While _worker_pressure_pressured() returns True the lane promotes no
    non-HIGH candidate (g-353-13754 outcome 2)."""
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: True)
    goals, recs = _candidates(4, priority="MEDIUM")
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r.get("intake_pressure") == "pressured"
    assert r.get("promoted", []) == []
    assert fake.writes == []


def test_pressure_allows_high_candidates(scripts, monkeypatch):
    """HIGH-priority candidates are promoted even under intake pressure."""
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: True)
    goals, recs = _candidates(3, priority="HIGH")
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert len(r.get("promoted", [])) == 3
    assert len(fake.writes) == 3


# ── oldest-first, batch-bounded ───────────────────────────────────────────────

def test_promotes_oldest_first_bounded_by_batch(scripts):
    goals, recs = _candidates(12)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["candidate_tier"] == "on"
    assert r["candidate_count"] == 12
    assert r["promotable_count"] == 12
    assert r["promoted"] == ["g-901-10", "g-901-11", "g-901-12",
                             "g-901-13", "g-901-14"]
    assert len(fake.writes) == 5


def test_batch_caps_at_ready_count(scripts):
    goals, recs = _candidates(2)
    scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=10), [_asp(goals)])
    assert r["promote_limit"] == 2
    assert r["promoted"] == ["g-901-10", "g-901-11"]


# ── every promote carries the starvation-failsafe stamp ───────────────────────

def test_every_write_is_stamp_ledgered(scripts):
    goals, recs = _candidates(4)
    fake = scripts(records=recs)
    pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert len(fake.writes) == 4
    for call in fake.writes:
        assert _stamp_of(call) == STAMP_VAL


def test_decision_log_carries_the_stamp(scripts, decisions):
    goals, recs = _candidates(3)
    scripts(records=recs)
    pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    names = [name for name, _ in decisions]
    recs_by_name = [rec for _, rec in decisions]
    assert "precheck-eval" in names
    assert any(rec.get("promoted_by") == STAMP_VAL for rec in recs_by_name)


# ── readiness gate: not-ready candidates are skipped ──────────────────────────

def test_deferred_future_candidate_is_not_promoted(scripts):
    goals, recs = _candidates(3)
    recs[0]["deferred_until"] = "2999-01-01T00:00:00"
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert "g-901-10" not in r["promoted"]
    assert r["promoted"][0] == "g-901-11"


def test_blocked_candidate_is_not_promoted(scripts):
    goals, recs = _candidates(3)
    recs[0]["blocked_by"] = ["g-901-99"]
    scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert "g-901-10" not in r["promoted"]


def test_blocked_by_completed_is_promoted(scripts):
    goals = [_g("g-901-10", "candidate", blocked_by=["g-901-01"]),
             _g("g-901-01", "completed")]
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", blocked_by=["g-901-01"])]
    scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["promoted"] == ["g-901-10"]


# ── scope: only candidates of ACTIVE aspirations ──────────────────────────────

def test_candidate_of_other_aspiration_is_ignored(scripts):
    goals = [_g("g-901-10", "candidate")]
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", asp_id="asp-OTHER")]
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["candidate_count"] == 0
    assert r["promote_limit"] == 0
    assert fake.writes == []


def test_no_promotable_reports_clean(scripts):
    goals, recs = _candidates(3)
    for r_ in recs:
        r_["deferred_until"] = "2999-01-01T00:00:00"
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["promotable_count"] == 0
    assert r["flags"] == []
    assert fake.writes == []


# ── dry run: flag + would_promote, no write ───────────────────────────────────

def test_dry_run_does_not_write(scripts):
    goals, recs = _candidates(6)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(DRY, _config(batch=5), [_asp(goals)])
    assert r["flags"] == ["candidate_intake_promoted"]
    assert r["would_promote"] == ["g-901-10", "g-901-11", "g-901-12",
                                  "g-901-13", "g-901-14"]
    assert fake.writes == []


# ── I1: fail-open toward life ─────────────────────────────────────────────────

def test_unreadable_candidate_read_fails_open(scripts):
    fake = scripts(records=[], read_rc=3)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp([])])
    assert r.get("failsafe_error")
    assert r["flags"] == []
    assert fake.writes == []


def test_partial_failure_promotes_what_it_can(scripts):
    goals, recs = _candidates(4)
    fake = scripts(records=recs, fail_writes={"g-901-11"})
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["promoted"] == ["g-901-10", "g-901-12", "g-901-13"]
    assert [f["goal_id"] for f in r["promote_failed"]] == ["g-901-11"]
    assert r["flags"] == ["candidate_intake_promoted"]


def test_all_writes_fail_reports_no_flag(scripts):
    goals, recs = _candidates(3)
    scripts(records=recs, fail_writes={"g-901-10", "g-901-11", "g-901-12"})
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r.get("failsafe_error")
    assert r["flags"] == []


# ── bad batch config ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("batch", [0, -1, "five", True, None])
def test_bad_batch_raises_keyerror(batch):
    cfg = _config(batch=5)
    cfg["candidate_tier"]["auto_promote_batch"] = batch
    with pytest.raises(KeyError):
        pe.cmd_candidate_intake(APPLY, cfg, [_asp([])])
