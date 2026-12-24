""" — the candidate-intake lane in precheck-eval cmd_candidate_intake.

goal-intake-management.md §4's starvation fail-safe promotes candidates ONLY
while `executable < low_water_mark`; a Mind (or an embedded Mind) holding at
least lwm executable goals reads `healthy` and its candidate tier never moves,
even with hundreds of groomable candidates — because the only other mover,
groom.py, is loaded by the grooming skill phase that an embedded Mind declines
with ITERATION_OPEN_PRECHECK_SKILL=skip. cmd_candidate_intake is the
deterministic intake that path leaves: while candidate_tier is ON it promotes
the OLDEST READY candidates to pending, bounded by auto_promote_batch, no LLM
verdict (I4). Verification criterion: an embedded Mind with candidates shows
promoted pending goals over iterations.

Hermetic, matching test_precheck_starvation_failsafe.py: _run_script is replaced
by a fake so neither the daemon nor any store is touched, and
log_script_decision is captured, never written. The real candidate -> pending
write path (§2 table + §5 ledger row) is pinned by
test_candidate_transition_gate.py; here we pin that every promotion goes
THROUGH that path and carries the starvation-failsafe stamp (the only
deterministic promoter promote_check accepts).

The gate (g-353-13754, carried onto main by content in g-353-13767): the lane
runs only where the grooming skill is declined (ITERATION_OPEN_PRECHECK_SKILL=
skip); in a grooming world it promotes nothing. Ungated, it promoted 301
candidates with no reason in the 24 h to 2026-12-18. Where it runs, §3a intake
pressure holds it to HIGH, and every write opens its progress_note companion
"INTAKE candidate-intake: " so promote_check and goal-flow-report can tell it
from the §4 fail-safe. The autouse fixtures below declare grooming declined and
pressure normal; the gate tests override them. Pressure is patched for every
test so none reads the live world (guard-708).
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

spec = importlib.util.spec_from_file_location("precheck_eval_intake", SCRIPT_DIR / "precheck-eval.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)

APPLY = SimpleNamespace(apply=True)
DRY = SimpleNamespace(apply=False)
# candidate-intake never reads the worker census; only apply matters.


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


#  / candidate_transition.STATUS_PROMOTERS: the intake rides the SAME
# promoter as §4, stamped through the status write's ledger channel; groom.py's
# cap excludes exactly this key (UNCAPPED_PROMOTERS).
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
    """The lane runs only where grooming is declined; the gate tests override this."""
    monkeypatch.setenv("ITERATION_OPEN_PRECHECK_SKILL", "skip")


@pytest.fixture(autouse=True)
def pressure_normal(monkeypatch):
    """Intake pressure reads normal unless a test says otherwise (no live read)."""
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)


def _candidates(n, start_day=1, priority="MEDIUM"):
    """n candidates in asp-901, created one day apart (oldest first)."""
    goals = [_g(f"g-901-{10 + i}", "candidate", priority=priority) for i in range(n)]
    recs = [_rec(f"g-901-{10 + i}", f"2026-09-{start_day + i:02d}T00:00:00",
                 priority=priority) for i in range(n)]
    return goals, recs


def _body_of(call):
    """The JSON body a status write carried: {value, ledger_evidence, progress_note}."""
    i = call.index("status")
    return json.loads(call[i + 1])


def _stamp_of(call):
    """The promoted_by value a write carried, or None."""
    ev = _body_of(call).get("ledger_evidence")
    return ev.get(STAMP_KEY) if isinstance(ev, dict) else None


# ── kill switch OFF: no read, no write, no flag ──────────────────────────────

def test_candidate_tier_off_is_noop(scripts):
    goals, recs = _candidates(5)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(enabled=False), [_asp(goals)])
    assert r["candidate_tier"] == "off"
    assert r["flags"] == []
    assert fake.reads == [] and fake.writes == []


@pytest.mark.parametrize("cfg", [
    _config(enabled=None),                       # block absent -> OFF
    _config(enabled="true"),                    # not literally True -> OFF
    {"pipeline_low_water_mark": 3},             # no candidate_tier -> OFF
])
def test_missing_or_nontrue_enabled_reads_off(cfg, scripts):
    fake = scripts(records=[])
    r = pe.cmd_candidate_intake(APPLY, cfg, [_asp([])])
    assert r["candidate_tier"] == "off"
    assert fake.reads == [] and fake.writes == []


# ── the gate (): no intake in a world that grooms ──────────────────

@pytest.mark.parametrize("policy", [None, "", "run", "SKIPPED"])
def test_grooming_world_promotes_nothing(scripts, monkeypatch, policy):
    """Unset or any value but skip is a grooming world: no read, no write."""
    if policy is None:
        monkeypatch.delenv("ITERATION_OPEN_PRECHECK_SKILL", raising=False)
    else:
        monkeypatch.setenv("ITERATION_OPEN_PRECHECK_SKILL", policy)
    goals, recs = _candidates(8)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["grooming"] == "present"
    assert r["flags"] == []
    assert r.get("promoted", []) == [] and r["would_promote"] == []
    assert fake.reads == [] and fake.writes == []


def test_grooming_declined_promotes_up_to_batch(scripts, monkeypatch):
    monkeypatch.setenv("ITERATION_OPEN_PRECHECK_SKILL", " Skip ")
    goals, recs = _candidates(8)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["grooming"] == "declined"
    assert len(r["promoted"]) == 5
    assert len(fake.writes) == 5


def test_every_intake_write_names_the_lane(scripts):
    """The companion is what promote_check and goal-flow-report read ()."""
    goals, recs = _candidates(3)
    fake = scripts(records=recs)
    pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert [_body_of(c)["progress_note"] for c in fake.writes] == [
        "INTAKE candidate-intake: grooming declined, batch 5"] * 3


# ── §3a: intake pressure binds the lane ──────────────────────────────────────

def test_pressure_blocks_non_high_candidates(scripts, monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: True)
    goals, recs = _candidates(4, priority="MEDIUM")
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["intake_pressure"] == "pressured"
    assert r.get("promoted", []) == []
    assert fake.writes == []


def test_pressure_allows_high_candidates(scripts, monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: True)
    goals, recs = _candidates(3, priority="HIGH")
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert len(r["promoted"]) == 3
    assert len(fake.writes) == 3


# ── oldest-first, batch-bounded ──────────────────────────────────────────────

def test_promotes_oldest_first_bounded_by_batch(scripts):
    goals, recs = _candidates(12)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r["candidate_tier"] == "on"
    assert r["candidate_count"] == 12
    assert r["promotable_count"] == 12
    # oldest five (day 01..05), not the newest
    assert r["promoted"] == ["g-901-10", "g-901-11", "g-901-12",
                             "g-901-13", "g-901-14"]
    assert len(fake.writes) == 5


def test_batch_caps_at_ready_count(scripts):
    goals, recs = _candidates(2)
    scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=10), [_asp(goals)])
    assert r["promote_limit"] == 2
    assert r["promoted"] == ["g-901-10", "g-901-11"]


# ── every promote carries the starvation-failsafe stamp through the ledger ───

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


# ── readiness gate: not-ready candidates are skipped ─────────────────────────

def test_deferred_future_candidate_is_not_promoted(scripts):
    goals, recs = _candidates(3)
    recs[0]["deferred_until"] = "2999-01-01T00:00:00"  # oldest but deferred
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert "g-901-10" not in r["promoted"]
    assert r["promoted"][0] == "g-901-11"  # next oldest ready


def test_blocked_candidate_is_not_promoted(scripts):
    goals, recs = _candidates(3)
    recs[0]["blocked_by"] = ["g-901-99"]  # dependency not in completed set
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


# ── scope: only candidates of ACTIVE aspirations ─────────────────────────────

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


# ── dry run: flag + would_promote, no write ──────────────────────────────────

def test_dry_run_does_not_write(scripts):
    goals, recs = _candidates(6)
    fake = scripts(records=recs)
    r = pe.cmd_candidate_intake(DRY, _config(batch=5), [_asp(goals)])
    assert r["flags"] == ["candidate_intake_promoted"]
    assert r["would_promote"] == ["g-901-10", "g-901-11", "g-901-12",
                                  "g-901-13", "g-901-14"]
    assert fake.writes == []


# ── I1: fail-open toward life ────────────────────────────────────────────────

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
    assert r["flags"] == ["candidate_intake_promoted"]  # partial success still flags


def test_all_writes_fail_reports_no_flag(scripts):
    goals, recs = _candidates(3)
    scripts(records=recs, fail_writes={"g-901-10", "g-901-11", "g-901-12"})
    r = pe.cmd_candidate_intake(APPLY, _config(batch=5), [_asp(goals)])
    assert r.get("failsafe_error")
    assert r["flags"] == []  # every write failed -> no success flag


# ── bad batch config ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("batch", [0, -1, "five", True, None])
def test_bad_batch_raises_keyerror(batch):
    cfg = _config(batch=5)
    cfg["candidate_tier"]["auto_promote_batch"] = batch
    with pytest.raises(KeyError):
        pe.cmd_candidate_intake(APPLY, cfg, [_asp([])])