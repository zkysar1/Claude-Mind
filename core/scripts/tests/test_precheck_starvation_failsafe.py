"""B3 () — the §4 starvation fail-safe in precheck-eval cmd_pipeline_depth.

world/conventions/goal-intake-management.md §4: with candidate_tier ON, an agent
below pipeline_low_water_mark that has groomable candidates gets the OLDEST of
them promoted to pending deterministically (no LLM, I4) instead of generating
new work. Generation (thin_pipeline) fires only when no groomable candidate
exists. With the flag OFF the subcommand's output is byte-identical to the
legacy path.

Hermetic: _run_script is replaced by a fake, so neither the daemon nor any
store is touched, and log_script_decision is captured, never written. The real
candidate -> pending write path (§2 table + §5 ledger row) is pinned by
test_candidate_transition_gate.py; here we pin that every promotion goes
THROUGH that path.

g-353-13767 (owner 2026-12-18): a promote names its reason. Only a candidate
_promote_reasons names a need for (HIGH, waited on by a needed-now goal, the closing
tail of its aspiration) is promoted, and its write carries the lane and the
reason on the progress_note companion. The autouse `reasons` fixture gives
every candidate a reason so the ordering and cap tests read as before; the
seam's own tests at the end run the real function over a patched groom.py read.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

spec = importlib.util.spec_from_file_location("precheck_eval_b3", SCRIPT_DIR / "precheck-eval.py")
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


# : every starvation promote stamps its §5 ledger row through the
# status write's ledger channel; groom.py's promote cap excludes exactly this key.
# : the companion names the lane and the reason.
REASON = "NECESSITY blocker cites g-901-99"
REAL_PROMOTE_REASONS = pe._promote_reasons


def _write(gid, source, note):
    body = {"value": "pending", "ledger_evidence": {"promoted_by": "starvation-failsafe"},
            "progress_note": note}
    return ["aspirations-update-goal.sh", "--source", source, gid, "status", json.dumps(body)]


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
def reasons(monkeypatch):
    """Every candidate names a need unless a test narrows `only` (a set of ids);
    `text` gives an id its own reason line."""
    state = SimpleNamespace(only=None, error=None, text={})

    def fake(candidates):
        keys = [pe._candidate_key(g) for g in candidates]
        if state.only is not None:
            keys = [k for k in keys if k[1] in state.only]
        return {k: state.text.get(k[1], REASON) for k in keys}, state.error
    monkeypatch.setattr(pe, "_promote_reasons", fake)
    return state


def _candidates(n, start_day=1):
    """n candidates in asp-901, created one day apart (oldest first)."""
    goals = [_g(f"g-901-{10 + i}", "candidate") for i in range(n)]
    recs = [_rec(f"g-901-{10 + i}", f"2026-09-{start_day + i:02d}T00:00:00")
            for i in range(n)]
    return goals, recs


# ── flag OFF: byte-identical to the legacy output ──────────────────────────

LEGACY_COMPACT = [_asp([
    _g("g-901-01", "pending"),
    _g("g-901-02", "candidate"),
    _g("g-901-03", "pending", deferred_until="2999-01-01T00:00:00"),
    _g("g-901-04", "pending", blocked_by=["g-901-09"]),
    _g("g-901-05", "completed"),
    _g("g-901-06", "pending", blocked_by="g-901-05"),
])]


@pytest.mark.parametrize("cfg", [
    {"pipeline_low_water_mark": LWM},                                     # no block
    _config(enabled=False),                                               # shipped OFF
    {"pipeline_low_water_mark": LWM, "candidate_tier": {"enabled": "true"}},  # not literally True
    {"pipeline_low_water_mark": LWM, "candidate_tier": ["enabled"]},      # not a mapping
], ids=["no-block", "enabled-false", "enabled-string", "non-mapping"])
@pytest.mark.parametrize("args", [APPLY, DRY], ids=["apply", "dry"])
def test_flag_off_is_byte_identical_to_the_legacy_output(scripts, cfg, args):
    fake = scripts()
    out = pe.cmd_pipeline_depth(args, cfg, LEGACY_COMPACT)
    expected = {"subcommand": "pipeline-depth",
                "summary": "pipeline-depth: healthy (3 executable)",
                "flags": [], "executable_count": 3, "threshold": LWM}
    assert json.dumps(out) == json.dumps(expected)
    assert fake.calls == []


def test_flag_off_thin_pipeline_is_unchanged(scripts):
    fake = scripts()
    out = pe.cmd_pipeline_depth(APPLY, {"pipeline_low_water_mark": 4}, LEGACY_COMPACT)
    expected = {"subcommand": "pipeline-depth",
                "summary": "pipeline-depth: thin (3 executable < 4)",
                "flags": ["thin_pipeline"], "executable_count": 3, "threshold": 4}
    assert json.dumps(out) == json.dumps(expected)
    assert fake.calls == []


# ── flag ON ────────────────────────────────────────────────────────────────

def test_healthy_counts_pending_only_and_reads_nothing_live(scripts):
    goals, _ = _candidates(2)
    compact = [_asp([_g(f"g-901-0{i}", "pending") for i in range(1, 4)] + goals)]
    fake = scripts()
    out = pe.cmd_pipeline_depth(APPLY, _config(), compact)
    assert out["flags"] == []
    assert out["executable_count"] == 3
    assert out["groomable_count"] == 2
    assert fake.calls == []


def test_candidates_are_not_executable_so_starvation_is_visible(scripts):
    """The flag-OFF count includes candidates (). With the flag ON it
    must not, or 0 pending + N candidates would read as healthy."""
    goals, recs = _candidates(4)
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(DRY, _config(), [_asp(goals)])
    assert out["executable_count"] == 0
    assert out["flags"] == ["starvation_promoted"]


def test_boundary_one_below_the_mark_promotes_exactly_the_deficit(scripts):
    pending = [_g("g-901-01", "pending"), _g("g-901-02", "pending")]
    goals = [_g("g-901-11", "candidate"), _g("g-901-12", "candidate"),
             _g("g-901-13", "candidate")]
    recs = [_rec("g-901-11", "2026-09-03T00:00:00"),
            _rec("g-901-12", "2026-09-01T00:00:00"),   # oldest
            _rec("g-901-13", "2026-09-02T00:00:00")]
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(pending + goals)])
    assert out["flags"] == ["starvation_promoted"]
    assert out["promote_limit"] == 1
    assert out["promoted"] == ["g-901-12"]
    assert fake.writes == [_write("g-901-12", "world",
                                  f"STARVATION fleet-wide: 2 executable < 3\n{REASON}")]


def test_at_the_mark_nothing_fires(scripts):
    goals, recs = _candidates(3)
    pending = [_g(f"g-901-0{i}", "pending") for i in range(1, 4)]
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(pending + goals)])
    assert out["flags"] == []
    assert fake.calls == []


def test_batch_cap_bounds_a_deep_deficit(scripts):
    goals, recs = _candidates(8)
    fake = scripts(records=list(reversed(recs)))   # read order must not matter
    out = pe.cmd_pipeline_depth(APPLY, _config(batch=5, lwm=10), [_asp(goals)])
    assert out["promote_limit"] == 5
    assert out["promoted"] == [f"g-901-{10 + i}" for i in range(5)]   # five oldest
    assert len(fake.writes) == 5


def test_deficit_caps_below_the_batch(scripts):
    goals, recs = _candidates(6)
    pending = [_g("g-901-01", "pending")]
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(batch=5), [_asp(pending + goals)])
    assert out["promote_limit"] == 2
    assert out["promoted"] == ["g-901-10", "g-901-11"]


def test_ties_on_created_at_break_by_goal_id(scripts):
    goals = [_g("g-901-21", "candidate"), _g("g-901-20", "candidate")]
    recs = [_rec("g-901-21", "2026-09-01T00:00:00"),
            _rec("g-901-20", "2026-09-01T00:00:00")]
    scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(lwm=1), [_asp(goals)])
    assert out["promoted"] == ["g-901-20"]


def test_a_candidate_that_would_stay_unexecutable_is_not_promoted(scripts):
    goals = [_g("g-901-30", "candidate"), _g("g-901-31", "candidate"),
             _g("g-901-32", "candidate")]
    recs = [_rec("g-901-30", "2026-09-01T00:00:00", deferred_until="2999-01-01T00:00:00"),
            _rec("g-901-31", "2026-09-02T00:00:00", blocked_by=["g-901-99"]),
            _rec("g-901-32", "2026-09-03T00:00:00")]
    scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["groomable_count"] == 3
    assert out["promotable_count"] == 1
    assert out["promoted"] == ["g-901-32"]
    assert out["flags"] == ["starvation_promoted"]


def test_dry_run_reports_and_writes_nothing(scripts):
    goals, recs = _candidates(4)
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(DRY, _config(), [_asp(goals)])
    assert out["flags"] == ["starvation_promoted"]
    assert out["would_promote"] == ["g-901-10", "g-901-11", "g-901-12"]
    assert fake.writes == []
    assert "promoted" not in out


# ── the no-spin property (§4: generation only when groomable == 0) ─────────

@pytest.mark.parametrize("shape", ["ready", "all-deferred", "all-blocked"])
def test_zero_executable_with_candidates_never_reaches_generation(scripts, shape):
    goals, recs = _candidates(4)
    for r in recs:
        if shape == "all-deferred":
            r["deferred_until"] = "2999-01-01T00:00:00"
        elif shape == "all-blocked":
            r["blocked_by"] = ["g-901-99"]
    scripts(records=recs)
    for args in (APPLY, DRY):
        out = pe.cmd_pipeline_depth(args, _config(), [_asp(goals)])
        assert "thin_pipeline" not in out["flags"], (shape, out)
        assert out["flags"] == ["starvation_promoted"]


def test_simulated_starving_agent_gets_promoted_work_before_any_generation(scripts):
    """Iterate precheck the way the loop does: promotions land as pending, and
    the agent climbs back to the mark without thin_pipeline ever firing."""
    goals, recs = _candidates(5)
    compact = [_asp(goals)]
    by_id = {g["id"]: g for g in goals}
    seen_flags = []
    for _iteration in range(4):
        live = [r for r in recs if by_id[r["goal_id"]]["status"] == "candidate"]
        scripts(records=live)
        out = pe.cmd_pipeline_depth(APPLY, _config(), compact)
        seen_flags.append(out["flags"])
        for gid in out.get("promoted", []):
            by_id[gid]["status"] = "pending"      # the write landed
    assert all("thin_pipeline" not in f for f in seen_flags), seen_flags
    assert seen_flags[0] == ["starvation_promoted"]
    assert seen_flags[1] == []                    # back at the mark
    assert [g["id"] for g in goals if g["status"] == "pending"] == \
        ["g-901-10", "g-901-11", "g-901-12"]      # the three oldest


def test_no_groomable_candidate_keeps_the_legacy_generation_path(scripts):
    fake = scripts(records=[])
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp([_g("g-901-01", "pending")])])
    assert out["flags"] == ["thin_pipeline"]
    assert out["groomable_count"] == 0
    assert fake.writes == []


def test_the_live_read_decides_over_a_stale_compact(scripts):
    _goals, recs = _candidates(2)
    scripts(records=recs)        # compact shows 0 candidates, the store has 2
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp([])])
    assert out["groomable_count"] == 2
    assert out["flags"] == ["starvation_promoted"]
    assert out["promoted"] == ["g-901-10", "g-901-11"]


# ── fail open toward life (I1) ─────────────────────────────────────────────

def test_unreadable_candidates_fall_back_to_generation(scripts):
    goals, _ = _candidates(3)
    scripts(read_rc=1)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["flags"] == ["thin_pipeline"]
    assert "rc=1" in out["failsafe_error"]


def test_every_promotion_failing_falls_back_to_generation(scripts):
    goals, recs = _candidates(3)
    scripts(records=recs, fail_writes={r["goal_id"] for r in recs})
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["flags"] == ["thin_pipeline"]
    assert out["promoted"] == []
    assert [f["goal_id"] for f in out["promote_failed"]] == ["g-901-10", "g-901-11", "g-901-12"]
    assert "failed" in out["failsafe_error"]


def test_a_partial_failure_still_counts_as_promoted_and_reports_the_rest(scripts):
    goals, recs = _candidates(3)
    scripts(records=recs, fail_writes={"g-901-11"})
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["flags"] == ["starvation_promoted"]
    assert out["promoted"] == ["g-901-10", "g-901-12"]
    assert out["promote_failed"][0]["goal_id"] == "g-901-11"


# ── the ledgered write path and the audit record ───────────────────────────

def test_promotions_go_through_the_status_update_path_with_their_own_source(scripts, decisions):
    world_goals = [_g("g-901-40", "candidate")]
    agent_goals = [_g("g-001-41", "candidate")]
    recs = [_rec("g-901-40", "2026-09-02T00:00:00"),
            _rec("g-001-41", "2026-09-01T00:00:00", asp_id="asp-001", source="agent")]
    compact = [_asp(world_goals), _asp(agent_goals, asp_id="asp-001", source="agent")]
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), compact)
    note = f"STARVATION fleet-wide: 0 executable < 3\n{REASON}"
    assert fake.writes == [_write("g-001-41", "agent", note), _write("g-901-40", "world", note)]
    assert out["promoted_by"] == "starvation-failsafe"
    (name, row), = decisions
    assert name == "precheck-eval"
    assert row["promoted_by"] == "starvation-failsafe"
    assert row["promoted"] == ["g-001-41", "g-901-40"]


def test_the_stamp_is_the_key_groom_excludes_from_the_promote_cap(tmp_path, monkeypatch):
    """ / rb-2036: the stamp written here and the key groom.py's promote cap
    excludes are two literals in two files. If they drift, a starvation promote counts
    against a grooming budget again and nothing errors (zeta's contract point (a)).
    Pin the real row the write path builds for this stamp to the real cap predicate,
    with the unstamped row as the control."""
    import datetime

    import groom
    from gates import candidate_transition as ct

    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    assert pe.STARVATION_PROMOTED_BY == groom.STARVATION_PROMOTER
    _verdict, evidence, err = ct.caller_channel(
        "pending", {"promoted_by": pe.STARVATION_PROMOTED_BY})
    assert err is None, err
    assert ct.append_ledger(tmp_path, goal_id="g-901-60", new_status="pending",
                            agent="agent-a", evidence=evidence) is True
    (segment,) = ct.ledger_paths(tmp_path)
    row = json.loads(segment.read_text(encoding="utf-8").splitlines()[0])
    row["ts"] = "2026-10-01T11:00:00"   # inside the window below; the clock-stamped ts is not the point
    since = datetime.datetime(2026, 9, 30, 16, 0, 0)
    assert groom.promotes_in_window([row], "agent-a", since) == 0, (
        "a starvation promote must not count against the grooming budget")
    plain = dict(row, evidence={k: v for k, v in row["evidence"].items() if k != "promoted_by"})
    assert groom.promotes_in_window([plain], "agent-a", since) == 1, (
        "control: the same row without the stamp is a grooming promote")


def test_candidates_outside_an_active_aspiration_are_not_promoted(scripts):
    goals = [_g("g-901-50", "candidate")]
    recs = [_rec("g-901-50", "2026-09-02T00:00:00"),
            _rec("g-902-51", "2026-09-01T00:00:00", asp_id="asp-902"),      # not active here
            _rec("g-901-52", "2026-09-01T00:00:00", source="agent")]        # agent asp-901 not active
    scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["groomable_count"] == 1
    assert out["promoted"] == ["g-901-50"]


def test_the_shipped_config_arms_cleanly_when_switched_on(scripts):
    """B6 flips only `enabled`, so the rest of the shipped §8 block must already
    satisfy the fail-safe. Deliberately does NOT pin the flag's shipped value
    (g-353-164: a test pinning it turns red at activation)."""
    import yaml
    cfg = yaml.safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml")
                         .read_text(encoding="utf-8"))
    cfg["candidate_tier"] = {**cfg["candidate_tier"], "enabled": True}
    goals, recs = _candidates(2)
    scripts(records=recs)
    out = pe.cmd_pipeline_depth(DRY, cfg, [_asp(goals)])
    assert out["candidate_tier"] == "on"
    assert out["flags"] == ["starvation_promoted"]
    assert out["would_promote"] == ["g-901-10", "g-901-11"]


@pytest.mark.parametrize("batch", [0, -1, None, True, "5"])
def test_a_bad_batch_size_fails_loud_when_armed(scripts, batch):
    scripts()
    cfg = {"pipeline_low_water_mark": LWM,
           "candidate_tier": {"enabled": True, "auto_promote_batch": batch}}
    with pytest.raises(KeyError):
        pe.cmd_pipeline_depth(APPLY, cfg, [_asp([])])


def test_loop_entry_runs_precheck_eval_with_apply():
    """The fail-safe's promote only fires under --apply; the medium battery is
    what runs precheck-eval at loop entry, so its lane must pass it."""
    bspec = importlib.util.spec_from_file_location(
        "precheck_medium_battery_b3", SCRIPT_DIR / "precheck-medium-battery.py")
    battery = importlib.util.module_from_spec(bspec)
    bspec.loader.exec_module(battery)
    lane, = [ln for ln in battery.LANES if ln["name"] == "precheck-eval"]
    assert lane["apply_flag"] is True


# ── a promote names its reason (, owner 2026-12-18) ─────────────

def test_only_a_candidate_that_names_a_need_is_promoted(scripts, reasons):
    goals, recs = _candidates(4)
    reasons.only = {"g-901-12"}
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["flags"] == ["starvation_promoted"]
    assert out["promoted"] == ["g-901-12"]      # not the oldest: the older three name no need
    assert out["promotable_count"] == 1
    assert out["unreasoned_count"] == 3
    assert out["promote_reasons"] == {"g-901-12": REASON}
    assert fake.writes == [_write("g-901-12", "world",
                                  f"STARVATION fleet-wide: 0 executable < 3\n{REASON}")]
    assert "3 ready candidate(s) name no need" in out["summary"]


@pytest.mark.parametrize("args", [APPLY, DRY], ids=["apply", "dry"])
def test_no_candidate_naming_a_need_promotes_nothing_and_never_generates(scripts, reasons, args):
    """A set where none names a need reads like one with no ready candidate:
    nothing is written and generation still waits for the groomer (§4 no-spin)."""
    goals, recs = _candidates(4)
    reasons.only = set()
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(args, _config(), [_asp(goals)])
    assert out["flags"] == ["starvation_promoted"]
    assert out["unreasoned_count"] == 4
    assert out["promotable_count"] == 0
    assert out.get("promoted", out.get("would_promote")) == []
    assert "failsafe_error" not in out
    assert fake.writes == []
    assert "so the groomer judges them" in out["summary"]


def test_each_write_carries_its_own_goals_reason(scripts, reasons, decisions):
    goals, recs = _candidates(3)
    reasons.text = {"g-901-10": "NECESSITY closing cites asp-901",
                    "g-901-11": "PRIORITY HIGH",
                    "g-901-12": "NECESSITY blocker cites g-901-90,g-901-91"}
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    lead = "STARVATION fleet-wide: 0 executable < 3"
    assert fake.writes == [_write(gid, "world", f"{lead}\n{reasons.text[gid]}")
                           for gid in ("g-901-10", "g-901-11", "g-901-12")]
    assert out["promote_reasons"] == reasons.text
    (_name, row), = decisions
    assert row["reasons"] == reasons.text
    assert row["unreasoned"] == 0


def test_a_failed_necessity_read_is_reported_and_promotes_only_what_was_named(scripts, reasons):
    goals, recs = _candidates(3)
    reasons.only = {"g-901-11"}
    reasons.error = "necessity read raised GroomError: world aspirations read failed"
    scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["necessity_error"] == reasons.error
    assert out["promoted"] == ["g-901-11"]


def test_the_writer_and_both_readers_agree_on_the_note_literals():
    """precheck-eval writes the note; promote_check and goal-flow-report read it.
    Three files, one vocabulary: a drift here is silent (guard-5647)."""
    from gates import candidate_transition as ct
    gspec = importlib.util.spec_from_file_location(
        "goal_flow_report_b3", SCRIPT_DIR / "goal-flow-report.py")
    gfr = importlib.util.module_from_spec(gspec)
    gspec.loader.exec_module(gfr)
    assert pe.INTAKE_TRIGGER_PREFIX == ct.INTAKE_NOTE_PREFIX
    assert gfr.INTAKE_NOTE_RE.match(f"{pe.INTAKE_TRIGGER_PREFIX}: grooming declined, batch 5")
    assert gfr.STARVATION_HIGH_RE.search(
        f"{pe.FLEET_TRIGGER_PREFIX}: 0 executable < 3\n{pe.HIGH_REASON}")
    assert pe.STARVATION_PROMOTED_BY == ct.STARVATION_PROMOTER
    assert set(ct.STARVATION_CLASSES) <= set(ct.NECESSITY_CLASSES)


# ── the seam: the real _promote_reasons over a patched groom.py read ───────

@pytest.fixture
def holding_lane(monkeypatch):
    """groom.py's store and config reads, patched: `asps` per source, `ratio` per
    aspiration id (the closing-tail ratio), `fail` the sources whose read raises.
    hold_reasons and waiters run for real: the fail-safe reads the bite's own
    holding lane, so the two cannot disagree on what holds other work."""
    import groom
    state = SimpleNamespace(asps={}, ratio={}, fail=set(), reads=[])

    def read(source):
        state.reads.append(source)
        if source in state.fail:
            raise groom.GroomError(groom.RC_ERROR, f"{source} aspirations read failed")
        return state.asps.get(source, [])
    monkeypatch.setattr(groom, "read_aspirations", read)
    monkeypatch.setattr(groom, "load_config", lambda: ({"closing_tail_max_open": 80}, "test"))
    monkeypatch.setattr(groom, "closing_tail_knobs", lambda cfg: {
        "enabled": True, "threshold": 0.9, "max_open": cfg["closing_tail_max_open"],
        "ratio": lambda asp: state.ratio.get(asp.get("id"), 0.0)})
    return state


def _waiter(gid, on, status="pending", priority="HIGH"):
    """An open goal that waits on `on`. HIGH by default: a wait names a need only
    when the waiter is HIGH or in progress (groom.needed_now)."""
    return _g(gid, status, priority=priority, blocked_by=[on])


@pytest.mark.parametrize("priority", ["HIGH", "high"])
def test_seam_a_high_candidate_needs_no_read(holding_lane, priority):
    reasons, err = REAL_PROMOTE_REASONS(
        [_rec("g-901-70", "2026-09-01T00:00:00", priority=priority)])
    assert (reasons, err) == ({("world", "g-901-70"): "PRIORITY HIGH"}, None)
    assert holding_lane.reads == []


def test_seam_a_waited_on_candidate_cites_its_waiters(holding_lane):
    """Sorted, only ids the gate accepts ("bad-1" sorts first and is dropped),
    at most BLOCKER_CITE_MAX of them."""
    waits = [_waiter(f"g-901-8{i}", "g-901-70") for i in range(1, 8)]
    holding_lane.asps["world"] = [_asp([_g("g-901-70", "candidate"),
                                        _waiter("bad-1", "g-901-70")] + waits)]
    reasons, err = REAL_PROMOTE_REASONS([_rec("g-901-70", "2026-09-01T00:00:00")])
    assert err is None
    assert reasons == {("world", "g-901-70"):
                       "NECESSITY blocker cites g-901-81,g-901-82,g-901-83,g-901-84,g-901-85"}
    assert holding_lane.reads == ["world"]


def test_seam_only_a_waiter_that_is_needed_now_names_a_need(holding_lane):
    """An idle fleet promotes what a HIGH or in-progress goal waits on. A MEDIUM goal
    that waits, itself not started, is no reason to commit another one."""
    holding_lane.asps["world"] = [_asp([
        _g("g-901-70", "candidate"), _waiter("g-901-80", "g-901-70", priority="MEDIUM"),
        _g("g-901-71", "candidate"),
        _waiter("g-901-81", "g-901-71", status="in-progress", priority="MEDIUM")])]
    reasons, err = REAL_PROMOTE_REASONS([_rec("g-901-70", "2026-09-01T00:00:00"),
                                         _rec("g-901-71", "2026-09-01T00:00:00")])
    assert err is None
    assert reasons == {("world", "g-901-71"): "NECESSITY blocker cites g-901-81"}


def test_seam_a_closing_tail_candidate_cites_its_aspiration(holding_lane):
    holding_lane.asps["world"] = [_asp([_g("g-902-70", "candidate")], asp_id="asp-902"),
                                  _asp([_g("g-903-70", "candidate")], asp_id="asp-903")]
    holding_lane.ratio = {"asp-902": 0.95, "asp-903": 0.5}    # only asp-902 is nearly done
    reasons, err = REAL_PROMOTE_REASONS([
        _rec("g-902-70", "2026-09-01T00:00:00", asp_id="asp-902"),
        _rec("g-903-70", "2026-09-01T00:00:00", asp_id="asp-903")])
    assert err is None
    assert reasons == {("world", "g-902-70"): "NECESSITY closing cites asp-902"}


def test_seam_reads_each_source_once_and_keys_by_source(holding_lane):
    """Goal and aspiration ids repeat across the world and agent queues: a wait in
    the world queue gives no reason to the agent-queue goal with the same id."""
    holding_lane.asps["world"] = [_asp([_g("g-901-70", "candidate"),
                                        _waiter("g-901-71", "g-901-70")])]
    holding_lane.asps["agent"] = [_asp([_g("g-901-70", "candidate")], source="agent")]
    reasons, err = REAL_PROMOTE_REASONS([
        _rec("g-901-70", "2026-09-01T00:00:00"),
        _rec("g-901-70", "2026-09-01T00:00:00", source="agent")])
    assert err is None
    assert reasons == {("world", "g-901-70"): "NECESSITY blocker cites g-901-71"}
    assert holding_lane.reads == ["agent", "world"]


def test_seam_names_reasons_only_for_the_candidates_it_was_given(holding_lane):
    holding_lane.asps["world"] = [_asp([_g("g-901-70", "candidate"), _g("g-901-72", "candidate"),
                                        _waiter("g-901-71", "g-901-70"),
                                        _waiter("g-901-73", "g-901-72")])]
    reasons, _err = REAL_PROMOTE_REASONS([_rec("g-901-70", "2026-09-01T00:00:00")])
    assert list(reasons) == [("world", "g-901-70")]


def test_seam_a_failed_read_keeps_the_reasons_already_found(holding_lane):
    """Fewer promotes, never more: the error is reported and the reasons found stand."""
    holding_lane.asps["agent"] = [_asp([_g("g-001-72", "candidate"),
                                        _waiter("g-001-73", "g-001-72")],
                                       asp_id="asp-001", source="agent")]
    holding_lane.fail = {"world"}
    reasons, err = REAL_PROMOTE_REASONS([
        _rec("g-901-70", "2026-09-01T00:00:00", priority="HIGH"),
        _rec("g-901-71", "2026-09-01T00:00:00"),
        _rec("g-001-72", "2026-09-01T00:00:00", asp_id="asp-001", source="agent")])
    assert reasons == {("world", "g-901-70"): "PRIORITY HIGH",
                       ("agent", "g-001-72"): "NECESSITY blocker cites g-001-73"}
    assert err.startswith("necessity read raised GroomError: world aspirations read failed")


@pytest.mark.parametrize("lead", [
    "STARVATION fleet-wide: 0 executable < 3",
    "STARVATION worker-census: worker-census, agent: agent-a"], ids=["fleet", "worker"])
def test_seam_every_note_the_failsafe_writes_passes_the_promote_gate(holding_lane, lead):
    """The reasons this module writes are ones promote_check accepts, and the bare
    lane line (what the 301 promotes of 2026-12-18 carried) is refused."""
    from gates import candidate_transition as ct
    holding_lane.asps["world"] = [
        _asp([_g("g-901-70", "candidate"), _waiter("g-901-71", "g-901-70")]),
        _asp([_g("g-902-70", "candidate")], asp_id="asp-902")]
    holding_lane.ratio = {"asp-902": 0.95}
    recs = [_rec("g-901-70", "2026-09-01T00:00:00", priority="MEDIUM"),
            _rec("g-902-70", "2026-09-01T00:00:00", asp_id="asp-902", priority="MEDIUM"),
            _rec("g-903-70", "2026-09-01T00:00:00", asp_id="asp-903", priority="HIGH")]
    reasons, err = REAL_PROMOTE_REASONS(recs)
    assert err is None and len(reasons) == 3
    stamp = {"promoted_by": pe.STARVATION_PROMOTED_BY}
    for (_src, gid), reason in reasons.items():
        rec, = [r for r in recs if r["goal_id"] == gid]
        goal = {"id": gid, "priority": rec["priority"]}
        assert ct.promote_check(goal, stamp, f"{lead}\n{reason}", False) == (stamp, None)
    refused, why = ct.promote_check({"id": "g-901-70", "priority": "MEDIUM"}, stamp, lead, False)
    assert refused is None and "g-353-13767" in why


def test_end_to_end_the_waited_on_candidate_is_promoted_with_its_citation(
        scripts, holding_lane, monkeypatch):
    monkeypatch.setattr(pe, "_promote_reasons", REAL_PROMOTE_REASONS)
    goals = [_g("g-901-10", "candidate"), _g("g-901-11", "candidate"),
             _waiter("g-901-20", "g-901-11")]
    holding_lane.asps["world"] = [_asp(goals)]
    recs = [_rec("g-901-10", "2026-09-01T00:00:00"),     # older, and nothing waits on it
            _rec("g-901-11", "2026-09-02T00:00:00")]
    fake = scripts(records=recs)
    out = pe.cmd_pipeline_depth(APPLY, _config(), [_asp(goals)])
    assert out["promoted"] == ["g-901-11"]
    assert out["unreasoned_count"] == 1
    assert fake.writes == [_write("g-901-11", "world", "STARVATION fleet-wide: 0 executable < 3\n"
                                                       "NECESSITY blocker cites g-901-20")]
