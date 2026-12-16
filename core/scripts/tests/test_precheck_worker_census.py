""" — the per-worker park-time supply promote in precheck-eval
cmd_pipeline_depth (_pipeline_depth_tiered with --worker-census/--agent).

A parked worker Body drives the section-4 starvation fail-safe from its OWN
select census: the census's kept rows (eligible + undetermined) replace the
fleet-wide executable count, and the promote is scoped to candidates this
agent's worker Bodies can take. A stale, unreadable or malformed census falls
back to the fleet-wide count and reports worker_census_error.

Hermetic: _run_script is replaced by a fake (neither the daemon nor any store is
touched), log_script_decision is captured, and intake_pressure is faked so the
§3a pressure branch is driven without a live reading.
"""

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

spec = importlib.util.spec_from_file_location("precheck_eval_wc", SCRIPT_DIR / "precheck-eval.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)

LWM = 3
APPLY = SimpleNamespace(apply=True)
DRY = SimpleNamespace(apply=False)


def _asp(goals, asp_id="asp-901", source="world", status="active"):
    return {"id": asp_id, "source": source, "status": status, "goals": goals}


def _g(gid, status, **kw):
    return {"id": gid, "status": status, **kw}


def _rec(gid, created_at, asp_id="asp-901", source="world", **kw):
    """One live `aspirations-query.sh --goal-status candidate --full` row."""
    return {"goal_id": gid, "id": gid, "asp_id": asp_id, "source": source,
            "status": "candidate", "created_at": created_at, **kw}


def _config(enabled=True, batch=5, lwm=LWM):
    cfg = {"pipeline_low_water_mark": lwm}
    if enabled is not None:
        cfg["candidate_tier"] = {"enabled": enabled, "auto_promote_batch": batch}
    return cfg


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


def _census(tmp_path, eligible=0, undetermined=0, age_s=0, ts=None, sid="b3sid"):
    """Write a select-census.json at `age_s` seconds before now (naive UTC)."""
    if ts is None:
        ts = (datetime.now(timezone.utc).replace(tzinfo=None)
              - timedelta(seconds=age_s)).isoformat(timespec="seconds")
    doc = {"top": 40, "ranked_total": eligible + undetermined,
           "walked": eligible + undetermined, "eligible": eligible,
           "undetermined": undetermined, "ts": ts, "sid": sid}
    p = tmp_path / "select-census.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return str(p)


def _args(worker_census=None, agent=None, apply=True):
    return SimpleNamespace(apply=apply, worker_census=worker_census, agent=agent)


def _takeable(gid, created_at, **kw):
    """A candidate this agent's workers can take: intended_agent either, not reducer."""
    return _rec(gid, created_at, intended_agent="either",
                executable_by_role="worker", priority="MEDIUM", **kw)


def _candidates(n, start_day=1, **kw):
    goals = [_g(f"g-901-{10 + i}", "candidate") for i in range(n)]
    recs = [_takeable(f"g-901-{10 + i}", f"2026-09-{start_day + i:02d}T00:00:00", **kw)
            for i in range(n)]
    return goals, recs


# ── the census replaces the fleet-wide count ────────────────────────────────

def test_census_eligible_zero_plus_two_takeable_promotes_two(tmp_path, scripts):
    """Census kept 0 (eligible 0 + undetermined 0) -> starving; the two
    takeable candidates promote, stamped starvation-failsafe with the trigger."""
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp(goals)])
    assert out["executable_source"] == "worker-census"
    assert out["executable_count"] == 0
    assert out["flags"] == ["starvation_promoted"]
    assert out["promoted"] == ["g-901-10", "g-901-11"]
    # the write carries the stamp AND the trigger companion
    assert len(fake.writes) == 2
    for call in fake.writes:
        body = json.loads(call[5])
        assert body["ledger_evidence"]["promoted_by"] == "starvation-failsafe"
        assert body["progress_note"].startswith("STARVATION worker-census")
        assert "agent: alpha" in body["progress_note"]


def test_census_kept_three_is_healthy_and_promotes_nothing(tmp_path, scripts):
    """Census kept 3 (>= lwm) -> healthy, no live read, no promote."""
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=2, undetermined=1)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp(goals)])
    assert out["executable_source"] == "worker-census"
    assert out["executable_count"] == 3
    assert "healthy" in out["summary"]
    assert "starvation_promoted" not in out["flags"]
    assert fake.reads == []  # healthy never reaches the live candidate read
    assert fake.writes == []


def test_stale_census_falls_back_to_the_fleet_wide_count(tmp_path, scripts):
    """A census older than CENSUS_MAX_AGE_S reports worker_census_error and the
    fleet-wide count decides (today's behaviour), NOT the census's kept count."""
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0, age_s=pe.WORKER_CENSUS_MAX_AGE_S + 60)
    args = _args(worker_census=census, agent="alpha")
    # compact carries one ready pending -> fleet executable 1 < lwm 3 -> starving
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-01", "pending")])])
    assert out["worker_census_error"]
    assert "executable_source" not in out  # fell back, no worker scope
    assert out["executable_count"] == 1  # fleet-wide count, not the census's 0
    assert out["flags"] == ["starvation_promoted"]


def test_unreadable_census_falls_back_and_reports_error(tmp_path, scripts):
    goals, recs = _candidates(1)
    scripts(records=recs)
    missing = str(tmp_path / "no-such-census.json")
    args = _args(worker_census=missing, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-01", "pending")])])
    assert out["worker_census_error"]
    assert "executable_source" not in out


def test_worker_census_without_agent_is_an_error(tmp_path, scripts):
    scripts(records=[])
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent=None)
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-01", "pending")])])
    assert out["worker_census_error"]
    assert "--agent" in out["worker_census_error"]


# ── the promote is scoped to candidates this agent's workers can take ────────

def test_a_reducer_stamped_candidate_is_never_promoted(tmp_path, scripts, monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", intended_agent="either",
                 executable_by_role="reducer", priority="MEDIUM")]
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-10", "candidate")])])
    assert out["groomable_count"] == 0  # the reducer candidate is filtered out
    assert out["flags"] == ["thin_pipeline"]
    assert fake.writes == []


def test_a_candidate_routed_to_another_agent_is_never_promoted(tmp_path, scripts, monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", intended_agent="bravo",
                 executable_by_role="worker", priority="MEDIUM")]
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-10", "candidate")])])
    assert out["groomable_count"] == 0
    assert fake.writes == []


def test_a_candidate_for_this_agent_is_promoted(tmp_path, scripts, monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", intended_agent="alpha",
                 executable_by_role="worker", priority="MEDIUM")]
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-10", "candidate")])])
    assert out["promoted"] == ["g-901-10"]


# ── §3a: pressured intake promotes nothing non-HIGH ──────────────────────────

def test_pressured_intake_promotes_nothing_non_high(tmp_path, scripts, monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: True)
    goals, recs = _candidates(2)  # both MEDIUM
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp(goals)])
    assert out["intake_pressure"] == "pressured"
    assert out["flags"] == ["thin_pipeline"]
    assert fake.writes == []


def test_pressured_intake_still_promotes_a_high_candidate(tmp_path, scripts, monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: True)
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", intended_agent="either",
                 executable_by_role="worker", priority="HIGH")]
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-10", "candidate")])])
    assert out["promoted"] == ["g-901-10"]
    assert out["flags"] == ["starvation_promoted"]


# ── the fleet-wide path is untouched by the new flags ────────────────────────

def test_no_census_keeps_the_fleet_wide_path(tmp_path, scripts):
    """Without --worker-census the tiered path runs exactly as  did."""
    goals, recs = _candidates(2)
    scripts(records=recs)
    args = _args(worker_census=None, agent=None)
    out = pe.cmd_pipeline_depth(args, _config(), [_asp([_g("g-901-01", "pending")])])
    assert "executable_source" not in out
    assert "worker_census_error" not in out
    assert out["flags"] == ["starvation_promoted"]


# ── the bound holds on the worker path ───────────────────────────────────────

def test_worker_path_bound_is_min_batch_minus_kept(tmp_path, scripts, monkeypatch):
    """kept 1, lwm 3 -> deficit 2; batch 5 -> promote at most 2."""
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)
    goals, recs = _candidates(4)
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=1, undetermined=0)  # kept 1
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(batch=5, lwm=3), [_asp(goals)])
    assert out["executable_count"] == 1
    assert out["promote_limit"] == 2  # min(5, 3 - 1)
    assert len(out["promoted"]) == 2