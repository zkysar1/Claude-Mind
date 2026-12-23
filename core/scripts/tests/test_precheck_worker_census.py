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

g-353-13767: a promote names its reason. The fail-safe's reasons seam
(_promote_reasons, which reads groom.py's holding lane live) is faked by the
autouse `reasons` fixture so every candidate names one;
test_precheck_starvation_failsafe pins the seam itself.

g-353-13772: a parked worker with no reasoned candidate pulls ONE, citing its own
park post (the park-post.json the park writes beside the census), and spends the
post on that pull. The shelf read (groom's promote ledger) is faked by the autouse
`shelf` fixture; the real seam is pinned through REAL_SHELVED.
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


REASON = "NECESSITY blocker cites g-901-99"


@pytest.fixture(autouse=True)
def reasons(monkeypatch):
    monkeypatch.setattr(pe, "_promote_reasons", lambda candidates: (
        {pe._candidate_key(g): REASON for g in candidates}, None))


REAL_SHELVED = pe._shelved_goal_ids


@pytest.fixture(autouse=True)
def shelf(monkeypatch):
    """The goals the groomer shelved, as the supply pull reads them; no live ledger read."""
    shelved = set()
    monkeypatch.setattr(pe, "_shelved_goal_ids", lambda: (set(shelved), None))
    return shelved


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
    # the write carries the stamp AND the trigger companion, then its reason
    assert len(fake.writes) == 2
    for call in fake.writes:
        body = json.loads(call[5])
        assert body["ledger_evidence"]["promoted_by"] == "starvation-failsafe"
        assert body["progress_note"] == (
            f"STARVATION worker-census: worker-census, agent: alpha\n{REASON}")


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


def test_a_park_whose_candidates_name_no_need_promotes_nothing(tmp_path, scripts, monkeypatch):
    """: a park promotes only a candidate with a measured need. With
    none, nothing is written, and the worker parks and posts."""
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)
    monkeypatch.setattr(pe, "_promote_reasons", lambda candidates: ({}, None))
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    census = _census(tmp_path, eligible=0, undetermined=0)
    args = _args(worker_census=census, agent="alpha")
    out = pe.cmd_pipeline_depth(args, _config(), [_asp(goals)])
    assert out["promoted"] == []
    assert out["unreasoned_count"] == 2
    assert fake.writes == []
    assert out["supply_pull"] == {"why": "no park post recorded beside the census"}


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


# ── : a parked worker pulls ONE candidate, citing its own park post ──

def _park_post(tmp_path, agent="alpha", hours_ago=1.0):
    """Record a park post beside the census, as body-manifest's park does; returns its id."""
    at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours_ago)
    msg = f"msg-{at:%Y%m%d-%H%M%S}-{agent}-001"
    (tmp_path / pe.PARK_POST_FILENAME).write_text(
        json.dumps({"msg_id": msg, "recorded_at": "2026-12-18T19:00:00"}), encoding="utf-8")
    return msg


def _post_record(tmp_path):
    return json.loads((tmp_path / pe.PARK_POST_FILENAME).read_text(encoding="utf-8"))


@pytest.fixture
def unreasoned(monkeypatch):
    """No candidate names a need the fail-safe can measure, and intake reads clear."""
    monkeypatch.setattr(pe, "_promote_reasons", lambda candidates: ({}, None))
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)


def _depth(tmp_path, goals, apply=True):
    return pe.cmd_pipeline_depth(_args(_census(tmp_path), "alpha", apply=apply), _config(),
                                 [_asp(goals)])


def test_a_parked_worker_with_no_reasoned_candidate_pulls_one_citing_its_park_post(
        tmp_path, scripts, unreasoned, decisions):
    from gates import candidate_transition as ct
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    post = _park_post(tmp_path)
    out = _depth(tmp_path, goals)
    line = f"NECESSITY supply cites {post}"
    assert out["promoted"] == ["g-901-10"], out  # ONE, though the deficit is 3
    assert out["flags"] == ["starvation_promoted"] and out["unreasoned_count"] == 2
    assert out["supply_pull"] == {"cites": post, "goal_id": "g-901-10", "reason": line}
    assert out["promote_reasons"] == {"g-901-10": line}
    (call,) = fake.writes
    note = json.loads(call[5])["progress_note"]
    assert note == f"STARVATION worker-census: worker-census, agent: alpha\n{line}"
    # the gate admits the very line the fail-safe wrote
    got, err = ct.promote_check(recs[0], {"promoted_by": "starvation-failsafe"}, note, False)
    assert err is None and got == {"promoted_by": "starvation-failsafe"}, err
    assert _post_record(tmp_path)["pulled"]["goal_id"] == "g-901-10"
    assert decisions[-1][1]["supply"]["cites"] == post


def test_a_park_post_licenses_one_pull_and_a_second_call_pulls_nothing(
        tmp_path, scripts, unreasoned):
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    post = _park_post(tmp_path)
    _depth(tmp_path, goals)
    out = _depth(tmp_path, goals)
    assert out["promoted"] == [] and len(fake.writes) == 1
    assert out["supply_pull"] == {"why": f"park post {post} already pulled g-901-10"}
    assert "no supply pull: park post" in out["summary"]


@pytest.mark.parametrize("kw, why", [
    ({"hours_ago": 7}, "h old (a supply pull cites one from the last 6 h)"),
    ({"hours_ago": -1}, "h old (a supply pull cites one from the last 6 h)"),   # future-dated
    ({"agent": "bravo"}, "is not a board message by alpha"),
])
def test_a_stale_future_or_foreign_park_post_pulls_nothing(tmp_path, scripts, unreasoned, kw, why):
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    _park_post(tmp_path, **kw)
    out = _depth(tmp_path, goals)
    assert out["promoted"] == [] and fake.writes == []
    assert why in out["supply_pull"]["why"], out["supply_pull"]
    assert "pulled" not in _post_record(tmp_path)


@pytest.mark.parametrize("text, why", [
    ("not json", "park post record unreadable"),
    ("[]", "park post record names no msg_id"),
    ('{"msg_id": 7}', "park post record names no msg_id"),
])
def test_an_unreadable_park_post_record_pulls_nothing(tmp_path, scripts, unreasoned, text, why):
    goals, recs = _candidates(1)
    fake = scripts(records=recs)
    (tmp_path / pe.PARK_POST_FILENAME).write_text(text, encoding="utf-8")
    out = _depth(tmp_path, goals)
    assert fake.writes == [] and out["supply_pull"]["why"].startswith(why)


def test_a_reasoned_candidate_wins_and_leaves_the_park_post_unspent(tmp_path, scripts,
                                                                     monkeypatch):
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: False)
    goals, recs = _candidates(2)
    scripts(records=recs)
    _park_post(tmp_path)
    out = _depth(tmp_path, goals)
    assert out["promoted"] == ["g-901-10", "g-901-11"]
    assert set(out["promote_reasons"].values()) == {REASON}
    assert "supply_pull" not in out and "pulled" not in _post_record(tmp_path)


@pytest.mark.parametrize("shelved, expected", [
    (set(), "g-901-12"),                      # MEDIUM before LOW, then the older MEDIUM
    ({"g-901-12"}, "g-901-10"),               # a shelved one goes last
    ({"g-901-10", "g-901-12"}, "g-901-11"),   # an unshelved LOW before a shelved MEDIUM
])
def test_the_pull_takes_unshelved_then_priority_then_oldest(tmp_path, scripts, unreasoned, shelf,
                                                            shelved, expected):
    # creation order differs from id order, so age is a key of its own
    recs = [_takeable("g-901-10", "2026-09-03T00:00:00"),
            _rec("g-901-11", "2026-09-01T00:00:00", intended_agent="either",
                 executable_by_role="worker", priority="LOW"),
            _takeable("g-901-12", "2026-09-02T00:00:00")]
    scripts(records=recs)
    shelf.update(shelved)
    _park_post(tmp_path)
    out = _depth(tmp_path, [_g(r["id"], "candidate") for r in recs])
    assert out["promoted"] == [expected]


def test_a_candidate_routed_to_the_parked_agent_is_pulled(tmp_path, scripts, unreasoned):
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", intended_agent="alpha",
                 executable_by_role="worker", priority="MEDIUM")]
    scripts(records=recs)
    _park_post(tmp_path)
    assert _depth(tmp_path, [_g("g-901-10", "candidate")])["promoted"] == ["g-901-10"]


def test_the_pull_skips_a_candidate_the_groomers_supply_test_refuses(tmp_path):
    post = _park_post(tmp_path)
    census = _census(tmp_path)
    reducer = _rec("g-901-10", "2026-09-01T00:00:00", intended_agent="either",
                   executable_by_role="reducer", priority="MEDIUM")
    routed = _rec("g-901-11", "2026-09-02T00:00:00", intended_agent="bravo",
                  executable_by_role="worker", priority="MEDIUM")
    ok = _takeable("g-901-12", "2026-09-03T00:00:00")
    g, info, doc = pe._supply_pull([reducer, routed, ok], census, "alpha")
    assert g is ok and info["goal_id"] == "g-901-12" and doc["msg_id"] == post
    g, info, doc = pe._supply_pull([reducer, routed], census, "alpha")
    assert (g, doc) == (None, None)
    assert info == {"cites": post,
                    "why": f"no takeable candidate passes the supply test for {post}"}


def test_a_dry_run_names_the_pull_and_spends_nothing(tmp_path, scripts, unreasoned):
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    _park_post(tmp_path)
    out = _depth(tmp_path, goals, apply=False)
    assert out["would_promote"] == ["g-901-10"] and fake.writes == []
    assert "pulled" not in _post_record(tmp_path)


def test_a_failed_promote_write_still_spends_the_park_post(tmp_path, scripts, unreasoned):
    goals, recs = _candidates(2)
    fake = scripts(records=recs, fail_writes={"g-901-10"})
    _park_post(tmp_path)
    out = _depth(tmp_path, goals)
    assert out["promoted"] == [] and out["promote_failed"][0]["goal_id"] == "g-901-10"
    assert _post_record(tmp_path)["pulled"]["goal_id"] == "g-901-10"
    _depth(tmp_path, goals)
    assert len(fake.writes) == 1, "a spent post never pulls again, even after a failed write"


def test_a_park_post_that_cannot_be_spent_pulls_nothing(tmp_path, scripts, unreasoned,
                                                        monkeypatch):
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    _park_post(tmp_path)
    monkeypatch.setattr(pe, "_mark_park_post_pulled", lambda *a: "OSError: read-only")
    out = _depth(tmp_path, goals)
    assert out["promoted"] == [] and fake.writes == [] and out["promote_reasons"] == {}
    assert out["supply_pull"]["mark_error"] == "OSError: read-only"


def test_a_failed_shelf_read_changes_the_order_never_the_bound(tmp_path, scripts, unreasoned,
                                                               monkeypatch):
    monkeypatch.setattr(pe, "_shelved_goal_ids", lambda: (set(), "OSError: ledger gone"))
    goals, recs = _candidates(2)
    scripts(records=recs)
    _park_post(tmp_path)
    out = _depth(tmp_path, goals)
    assert out["promoted"] == ["g-901-10"]
    assert out["supply_pull"]["shelf_error"] == "OSError: ledger gone"


def test_the_fleet_wide_path_never_pulls_on_supply(tmp_path, scripts, unreasoned):
    goals, recs = _candidates(2)
    fake = scripts(records=recs)
    _park_post(tmp_path)
    out = pe.cmd_pipeline_depth(_args(None, None), _config(), [_asp(goals)])
    assert fake.writes == [] and "supply_pull" not in out


def test_pressured_intake_never_pulls_on_supply(tmp_path, scripts, monkeypatch):
    """§3a: nothing non-HIGH while pressured, and a HIGH the reasons seam leaves
    unreasoned is not pulled on supply either."""
    monkeypatch.setattr(pe, "_worker_pressure_pressured", lambda now: True)
    monkeypatch.setattr(pe, "_promote_reasons", lambda candidates: ({}, None))
    recs = [_rec("g-901-10", "2026-09-01T00:00:00", intended_agent="either",
                 executable_by_role="worker", priority="HIGH")]
    fake = scripts(records=recs)
    _park_post(tmp_path)
    out = _depth(tmp_path, [_g("g-901-10", "candidate")])
    assert fake.writes == [] and "supply_pull" not in out


def test_the_shelf_seam_reads_the_groomers_tier_three(monkeypatch):
    import groom
    rows = [{"goal_id": "g-901-10", "verdict": "shelve", "ts": "2026-12-18T10:00:00"},
            {"goal_id": "g-901-11", "verdict": "keep", "ts": "2026-12-18T10:00:00"}]
    monkeypatch.setattr(groom, "read_promote_ledger", lambda: (rows, 0))
    assert REAL_SHELVED() == ({"g-901-10"}, None)

    def broken():
        raise OSError("ledger gone")
    monkeypatch.setattr(groom, "read_promote_ledger", broken)
    assert REAL_SHELVED() == (set(), "OSError: ledger gone")


def test_the_park_post_file_is_the_one_the_park_writes():
    bspec = importlib.util.spec_from_file_location("body_manifest_wc",
                                                   SCRIPT_DIR / "body-manifest.py")
    bm = importlib.util.module_from_spec(bspec)
    bspec.loader.exec_module(bm)
    assert bm.PARK_POST_FILENAME == pe.PARK_POST_FILENAME