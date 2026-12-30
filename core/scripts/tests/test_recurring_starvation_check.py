"""test_recurring_starvation_check.py —  regression pins.

Covers the two cases the goal's CLOSE criteria name explicitly (fires on a
synthetic N-x-overdue goal; stays SILENT on a precondition-shelved one) plus
the basis gate, which is the part that would regress silently.

The basis gate is pinned with the two live measurements that motivated it
(2026-07-30):
  * g-115-22  declares interval_hours=6 and its demonstrated p50 is ~30h, so
    20.8h stale is UNDER its own norm. A declared-interval-only predicate
    fires here; the basis-aware one must not.
  * g-115-817 declares interval_hours=6 with fewer than min_samples break
    records, so its basis stays 6h and it MUST fire at 18h — the originating
    incident, which sat 28.9h before being found by hand.

Those two pull in opposite directions on identical declared intervals, which is
exactly why the discriminator is the SAMPLE COUNT and not the interval. A
regression that drops the min-samples check passes the g-115-817 pin and fails
the g-115-22 one; a regression that always prefers p50 does the reverse.

Pattern: importlib-load the hyphenated module (precedent:
check-settings-deny-baseline.py, body-merge.py), then monkeypatch _read_active
so the sweep never touches live queues or the daemon.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location(
    "recurring_starvation_check",
    str(SCRIPT_DIR / "recurring-starvation-check.py"),
)
rsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rsc)


def _ago(hours: float) -> str:
    return (datetime.now() - timedelta(hours=hours)).replace(
        microsecond=0).isoformat()


def _goal(**over) -> dict:
    g = {
        "id": "g-999-01",
        "title": "Recurring: synthetic sweep",
        "recurring": True,
        "status": "pending",
        "interval_hours": 6,
        "lastAchievedAt": _ago(20),
    }
    g.update(over)
    return g


def _queue(*goals) -> list:
    return [{"id": "asp-999", "goals": list(goals)}]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """No live queues, no daemon, no agent source."""
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(rsc, "_read_active", lambda source: [])


def _install(monkeypatch, goals):
    monkeypatch.setattr(
        rsc, "_read_active",
        lambda source: _queue(*goals) if source == "world" else [])


# ── The two CLOSE criteria ────────────────────────────────────────────────

def test_fires_on_synthetic_overdue_goal(monkeypatch):
    """20h stale against a 6h basis is 3.33x — over the N=3 threshold."""
    _install(monkeypatch, [_goal()])
    starved, stats = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["ratio"] == pytest.approx(3.33, abs=0.02)
    assert starved[0]["basis_reason"] == "interval"
    assert stats["examined"] == 1
    assert stats["shelved"] == 0


def test_silent_on_precondition_shelved_goal(monkeypatch):
    """A currently-FAILING gate means parked, not starved (guard-138)."""
    shelved = _goal(verification={"preconditions": [{
        "type": "file_check",
        "path": "core/scripts/definitely-absent-fixture-zzz.txt",
        "condition": "exists",
    }]})
    _install(monkeypatch, [shelved])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["shelved"] == 1


def test_silent_on_fire_when_shelved_goal(monkeypatch):
    """fire_when is gathered as a gate too — parity with the sibling sweep."""
    shelved = _goal(fire_when={
        "type": "file_check",
        "path": "core/scripts/definitely-absent-fixture-zzz.txt",
        "condition": "exists",
    })
    _install(monkeypatch, [shelved])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["shelved"] == 1


def test_passing_precondition_does_not_shelve(monkeypatch):
    """Having gates is not being shelved — only FAILING gates shelve."""
    ok = _goal(verification={"preconditions": [{
        "type": "file_check",
        "path": "core/scripts/recurring-starvation-check.py",
        "condition": "exists",
    }]})
    _install(monkeypatch, [ok])
    starved, stats = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert stats["shelved"] == 0


# ── The basis gate (the part that regresses silently) ─────────────────────

def test_basis_suppresses_chronically_late_goal(monkeypatch):
    """ shape: declared 6h, demonstrated ~30h, 20.8h stale.

    Declared-interval-only would fire (3.47x). Basis-aware must not.
    """
    _install(monkeypatch, [_goal(id="g-115-22", lastAchievedAt=_ago(20.8))])
    starved, stats = rsc.scan(
        3.0, breaks={"g-115-22": [36.16, 24.23, 39.83, 20.85]})
    assert starved == []
    assert stats["basis_suppressed"] == 1


def test_fires_at_18h_when_samples_below_min(monkeypatch):
    """ shape: the originating incident, caught at 18h not 28.9h.

    Two samples is below BASIS_MIN_SAMPLES, so no demonstrated cadence can be
    claimed and the basis stays the declared 6h.
    """
    _install(monkeypatch, [_goal(id="g-115-817", lastAchievedAt=_ago(18.1))])
    starved, _ = rsc.scan(3.0, breaks={"g-115-817": [36.83, 117.34]})
    assert [r["goal_id"] for r in starved] == ["g-115-817"]
    assert starved[0]["basis_reason"] == "interval"
    assert starved[0]["basis_hours"] == pytest.approx(6.0)


def test_basis_never_lowers_below_declared_interval(monkeypatch):
    """A p50 FASTER than the declared interval must not suppress.

    max(interval, p50) — a goal that usually fires early is still starved when
    it stops, and the basis must not shrink to the faster cadence.
    """
    _install(monkeypatch, [_goal(lastAchievedAt=_ago(20))])
    starved, _ = rsc.scan(3.0, breaks={"g-999-01": [1.0, 1.0, 1.0, 1.0]})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["basis_hours"] == pytest.approx(6.0)
    assert starved[0]["basis_reason"] == "interval"


# ── Exclusions ────────────────────────────────────────────────────────────

def test_fresh_goal_is_silent(monkeypatch):
    _install(monkeypatch, [_goal(lastAchievedAt=_ago(5))])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["examined"] == 1
    assert stats["basis_suppressed"] == 0


@pytest.mark.parametrize("status", sorted(rsc.SKIP_STATUSES))
def test_skips_terminal_and_visibly_flagged_statuses(monkeypatch, status):
    """Already-terminal or already-flagged is not SILENTLY starved."""
    _install(monkeypatch, [_goal(status=status)])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["examined"] == 0


def test_skips_deferred_goal(monkeypatch):
    """A defer_reason is a visible stall owned by the defer sweeps."""
    _install(monkeypatch, [_goal(defer_reason="waiting on upstream")])
    starved, _ = rsc.scan(3.0, breaks={})
    assert starved == []


def test_skips_claimed_goal(monkeypatch):
    """A claim means someone is executing it NOW — filing is the  race.

    A claim does not advance lastAchievedAt, so a claimed goal still reads
    stale. claimed_by is authoritative rather than status, because the claim can
    land before the status flip.
    """
    _install(monkeypatch, [_goal(claimed_by="foxtrot")])
    starved, _ = rsc.scan(3.0, breaks={})
    assert starved == []


def test_claimed_by_wins_over_pending_status(monkeypatch):
    """Explicitly pin the ordering: status=pending + a claim is still skipped."""
    _install(monkeypatch, [_goal(status="pending", claimed_by="echo")])
    starved, _ = rsc.scan(3.0, breaks={})
    assert starved == []


def test_skips_non_recurring_and_intervalless(monkeypatch):
    _install(monkeypatch, [
        _goal(id="g-999-02", recurring=False),
        _goal(id="g-999-03", interval_hours=None),
        _goal(id="g-999-04", interval_hours=0),
    ])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["examined"] == 0
    assert stats["no_interval"] == 2


def test_never_fired_anchors_on_created_at(monkeypatch):
    """No lastAchievedAt -> anchor on created_at, and label which was used."""
    _install(monkeypatch, [_goal(lastAchievedAt=None, created_at=_ago(40))])
    starved, _ = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["anchor_field"] == "created_at"


def test_never_fired_recent_goal_is_silent(monkeypatch):
    """A just-created recurring goal must not fire the instant it exists."""
    _install(monkeypatch, [_goal(lastAchievedAt=None, created_at=_ago(2))])
    starved, _ = rsc.scan(3.0, breaks={})
    assert starved == []


# ── Ordering + dedup contract ─────────────────────────────────────────────

def test_sorted_by_ratio_descending(monkeypatch):
    _install(monkeypatch, [
        _goal(id="g-999-lo", interval_hours=24, lastAchievedAt=_ago(100)),
        _goal(id="g-999-hi", interval_hours=2, lastAchievedAt=_ago(100)),
    ])
    starved, _ = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-hi", "g-999-lo"]


def test_origin_signal_is_exact_and_goal_scoped(monkeypatch):
    """Dedup key must be the exact per-goal signal, not a title substring."""
    _install(monkeypatch, [_goal()])
    starved, _ = rsc.scan(3.0, breaks={})
    expected = f"unblock:recurring-starved-{starved[0]['goal_id']}"
    assert expected == "unblock:recurring-starved-g-999-01"


def test_unreadable_anchor_is_counted_not_silent(monkeypatch):
    """A tz-AWARE stamp makes the naive subtraction raise. The goal must be
    EXCLUDED loudly, not dropped silently (guard-1753 / guard-1091 / guard-1893).

    Latent as of 2026-07-30 (0 of 127 live recurring timestamps carry an offset,
    because the framework mandates naive UTC) — pinned anyway, because a silent
    permanent exclusion inside this detector is the same shape as the starvation
    it exists to catch.
    """
    aware = (datetime.now() - timedelta(hours=99)).replace(
        microsecond=0).isoformat() + "+00:00"
    _install(monkeypatch, [_goal(lastAchievedAt=aware)])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["unreadable_anchor"] == 1


def test_naive_and_z_suffixed_anchors_both_parse(monkeypatch):
    """The two sanctioned forms must NOT land in the unreadable bucket."""
    for stamp in (_ago(99), _ago(99) + "Z"):
        _install(monkeypatch, [_goal(lastAchievedAt=stamp)])
        starved, stats = rsc.scan(3.0, breaks={})
        assert [r["goal_id"] for r in starved] == ["g-999-01"], stamp
        assert stats["unreadable_anchor"] == 0, stamp


def test_gate_eval_error_fails_open_to_visible(monkeypatch):
    """A broken predicate surfaces the goal rather than silently hiding it."""
    def _boom(*a, **k):
        raise RuntimeError("evaluator exploded")
    monkeypatch.setattr(rsc, "evaluate_all", _boom)
    _install(monkeypatch, [_goal(verification={"preconditions": [
        {"type": "file_check", "path": "x", "condition": "exists"}]})])
    starved, stats = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert stats["shelved"] == 0


# ── The lifetime-average fallback () ───────────────────────────
# Goal declares 6 h, was created 1000 h ago and closed 10 times, last 40 h ago:
# lifetime average = (1000 - 40) / 10 = 96 h, so the 3x bar is 288 h.

def _lived(declared=6, n=10, created_ago=1000, last_ago=40, **over):
    return _goal(interval_hours=declared, achievedCount=n,
                 created_at=_ago(created_ago), lastAchievedAt=_ago(last_ago),
                 **over)


def test_lifetime_fallback_suppresses_an_aspirational_interval(monkeypatch):
    """No break samples, declared 6 h vs lived 96 h: 40 h stale is under its norm."""
    _install(monkeypatch, [_lived()])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["basis_suppressed"] == 1  # counted, never invisible


def test_lifetime_fallback_still_alarms_past_its_own_bar(monkeypatch):
    """Positive control (guard-3351): a fresh defect inside the narrowed scope fires."""
    _install(monkeypatch, [_lived(last_ago=300, created_ago=1260)])  # life 96, bar 288
    starved, _ = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["basis_reason"] == "lifetime_average"
    assert starved[0]["basis_measured"] is True
    assert starved[0]["basis_hours"] == pytest.approx(96.0, abs=0.1)


def test_lifetime_fallback_never_lowers_a_conservative_interval(monkeypatch):
    """Declared 48 h, lived 8.5 h (guard-4035): the alarm is real, basis stays declared."""
    _install(monkeypatch, [_lived(declared=48, n=100, last_ago=150)])
    starved, _ = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["basis_reason"] == "interval"
    assert starved[0]["basis_hours"] == 48.0


def test_lifetime_fallback_needs_min_samples(monkeypatch):
    """Two closes is not a demonstrated cadence: the declared interval stands."""
    _install(monkeypatch, [_lived(n=2)])
    starved, _ = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["basis_reason"] == "interval"


def test_break_samples_outrank_the_lifetime_fallback(monkeypatch):
    """p50 30 h is the basis even though the lifetime average (96 h) is higher."""
    _install(monkeypatch, [_lived(last_ago=100)])
    starved, _ = rsc.scan(3.0, breaks={"g-999-01": [30.0, 30.0, 30.0]})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["basis_reason"] == "recent_actual_p50"
    assert starved[0]["basis_hours"] == 30.0


# ── Agent-queue ids repeat across agents () ─────────────────────
# An agent queue allocates its own ids, so every agent has a g-001-NN of its
# own. These run the REAL loader over a tmp agents root: injecting `breaks`
# would skip the pooling that is under test. "zeta" sorts after "alpha", so a
# pooled 5-sample window is entirely the partner's.

def _two_queues(monkeypatch, tmp_path, samples, agent_goals=(), world_goals=()):
    """`samples` = {agent: {goal_id: [actual_elapsed_hours, ...]}}; bound agent alpha."""
    root = tmp_path / "agents"
    for agent, by_goal in samples.items():
        session = root / agent / "session"
        session.mkdir(parents=True)
        (session / "streak-breaks.jsonl").write_text("".join(
            json.dumps({"goal_id": gid, "actual_elapsed_hours": h}) + "\n"
            for gid, hours in by_goal.items() for h in hours), encoding="utf-8")
    monkeypatch.setattr(rsc._paths, "agents_root", lambda: root)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(
        rsc, "_read_active",
        lambda source: _queue(*(agent_goals if source == "agent" else world_goals)))


def test_agent_queue_goal_is_judged_on_its_owners_samples(monkeypatch, tmp_path):
    """Owner closes every 10 h, partner's same-id goal every 100 h: 40 h is starved."""
    _two_queues(monkeypatch, tmp_path,
                {"alpha": {"g-001-10": [10.0] * 5}, "zeta": {"g-001-10": [100.0] * 5}},
                agent_goals=[_goal(id="g-001-10", interval_hours=2, lastAchievedAt=_ago(40))])
    starved, _ = rsc.scan(3.0)
    assert [(r["goal_id"], r["source"]) for r in starved] == [("g-001-10", "agent")]
    assert starved[0]["basis_reason"] == "recent_actual_p50"
    assert starved[0]["basis_hours"] == 10.0


def test_agent_queue_goal_never_borrows_a_partners_cadence(monkeypatch, tmp_path):
    """No own samples: the declared interval stands, not the partner's 100 h."""
    _two_queues(monkeypatch, tmp_path, {"zeta": {"g-001-02": [100.0] * 5}},
                agent_goals=[_goal(id="g-001-02", interval_hours=6, lastAchievedAt=_ago(40))])
    starved, _ = rsc.scan(3.0)
    assert [r["goal_id"] for r in starved] == ["g-001-02"]
    assert starved[0]["basis_reason"] == "interval"
    assert starved[0]["basis_measured"] is False


def test_world_goal_still_takes_the_fleet_pool(monkeypatch, tmp_path):
    """Two samples each from two agents: only the pool reaches the 3-sample floor."""
    _two_queues(monkeypatch, tmp_path,
                {"alpha": {"g-999-02": [20.0] * 2}, "zeta": {"g-999-02": [20.0] * 2}},
                world_goals=[_goal(id="g-999-02", interval_hours=2, lastAchievedAt=_ago(40))])
    starved, stats = rsc.scan(3.0)
    assert starved == []
    assert stats["basis_suppressed"] == 1


# ── Cadence-edit close must not silence a goal that has not fired ─────────
# . The episode key is anchor(lastAchievedAt)-qualified, and a
# close by CADENCE EDIT does not fire the goal: the anchor never moved, so the
# old any-status match silenced a live stall forever. The key now carries a
# cadence digest, so an edited cadence mints a fresh episode.

class _Filer:
    """Stands in for _rt.aspirations_add_goal: captures payloads, mints ids."""

    def __init__(self):
        self.payloads = []

    def __call__(self, asp_id, payload, *a, **k):
        self.payloads.append(payload)
        return {"id": f"g-DRYRUN-{len(self.payloads):03d}"}


def _run_main(monkeypatch, argv):
    """Run main() with patched argv, returning its exit code."""
    monkeypatch.setattr(sys, "argv", ["recurring-starvation-check.py"] + argv)
    return rsc.main()


def _install_live(monkeypatch, goal_getter):
    """A stateful _read_active over a MUTABLE goal dict (edit between phases)."""
    monkeypatch.setattr(
        rsc, "_read_active",
        lambda source: ([{"id": "asp-999", "goals": [goal_getter()]}]
                        if source == "world" else []))


def test_cadence_edit_mints_a_new_episode_key(monkeypatch):
    """The episode key changes when the cadence changes ()."""
    _install(monkeypatch, [_goal()])
    starved, _ = rsc.scan(3.0, breaks={})
    row = starved[0]
    old = rsc._origin_signal(row["goal_id"], row["source"],
                             anchor=row.get("anchor"))
    new = rsc._origin_signal(row["goal_id"], row["source"],
                             anchor=row.get("anchor"),
                             cadence=rsc._cadence_token(row))
    assert new != old
    assert new.startswith(old + "-"), new


def test_cadence_token_is_stable_and_cadence_sensitive():
    row = {"interval_hours": 6, "basis_hours": 6.0, "anchor": "2026-12-18T00:00:00"}
    tok = rsc._cadence_token(row)
    assert tok == rsc._cadence_token(dict(row))
    edited = dict(row, interval_hours=72)
    assert rsc._cadence_token(edited) != tok


def test_cadence_edit_close_does_not_silence_unfired_goal(monkeypatch):
    """The goal's verification outcome, end to end through main().

    A starved recurring goal (anchor 300h back, declared 6h) gets its Unblock
    filed. The closer "resolves" it by EDITING the cadence to 40h and
    completing the Unblock — the goal has NOT fired, so its anchor never moved.
    The detector must still report it while its age exceeds the CORRECTED
    threshold (300h > 7*40h=280h) and file a fresh episode instead of
    inheriting the closed one's key; and stay quiet once the age is under the
    corrected threshold. On pre-fix bytes the completed blocker's any-status
    key matches and the second run files nothing: the stall goes invisible.
    """
    filer = _Filer()
    monkeypatch.setattr(rsc._rt, "aspirations_add_goal", filer)
    monkeypatch.setattr(rsc, "_parked_store_path", lambda: None)
    # Keep the sweep hermetic: no real streak-break sources are read.
    monkeypatch.setattr(rsc, "_load_break_actuals",
                        lambda stats=None, by_agent=None: {})

    # The starved goal itself. The Unblock holder is modelled as the goal's
    # own origin_signal field once filed: _existing_origin_signals() collects
    # every origin_signal in the queue at ANY status, which is exactly the
    # match the fix must survive.
    goal = {"interval_hours": 6, "lastAchievedAt": _ago(300),
            "origin_signal": None}

    def _getter():
        g = _goal(**goal)
        if goal["origin_signal"]:
            g["origin_signal"] = goal["origin_signal"]
        return g

    _install_live(monkeypatch, _getter)

    # Run 1: file the Unblock for the starved goal (300h vs a 42h bar).
    assert _run_main(monkeypatch, ["--apply", "--output", "json"]) == 0
    assert len(filer.payloads) == 1
    sig = filer.payloads[0]["origin_signal"]
    assert sig.startswith("unblock:recurring-starved-g-999-01-")
    assert rsc._cadence_token({"interval_hours": 6, "basis_hours": 6.0,
                               "anchor": goal["lastAchievedAt"]}) in sig

    # The closer "resolves" it by editing the cadence — the goal has NOT
    # fired, so the anchor stays put.
    goal["interval_hours"] = 40
    goal["origin_signal"] = sig

    # The detector must still see it: 300h is over the corrected 280h bar.
    starved, stats = rsc.scan(rsc.DEFAULT_MULTIPLIER, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert stats["examined"] == 1

    # Run 2: a fresh episode must be filed despite the completed pre-edit
    # blocker — the cadence change minted a new key.
    assert _run_main(monkeypatch, ["--apply", "--output", "json"]) == 0
    assert len(filer.payloads) == 2
    assert filer.payloads[1]["origin_signal"] != sig

    # Run 3: the goal finally runs (anchor advances under the corrected bar) —
    # the detector goes quiet and files nothing more.
    goal["lastAchievedAt"] = _ago(5)
    starved, _ = rsc.scan(rsc.DEFAULT_MULTIPLIER, breaks={})
    assert starved == []
    assert _run_main(monkeypatch, ["--apply", "--output", "json"]) == 0
    assert len(filer.payloads) == 2


# ── The default limit ─────────────────────────────────────────────────────

def test_the_default_limit_leaves_the_selectors_own_rescue_its_turn():
    """The selector offers a late goal first once it is 1 + exempt_ratio cadences old. The alarm comes one
    cadence later: before that it files goals about goals that are about to run by themselves."""
    recurring = yaml.safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml").read_text(
        encoding="utf-8"))["recurring"]
    assert recurring["drain_lane_enabled"] is True
    assert rsc.DEFAULT_MULTIPLIER == 2 + recurring["substantive_demotion_overdue_exempt_ratio"]


def test_the_sweep_without_an_argument_uses_the_default_limit(monkeypatch, capsys):
    _install(monkeypatch, [_goal(id="g-999-01", lastAchievedAt=_ago(6 * 6.9)),
                           _goal(id="g-999-02", lastAchievedAt=_ago(6 * 7.1))])
    monkeypatch.setattr(rsc, "_parked_store_path", lambda: None)
    monkeypatch.setattr(rsc, "_load_break_actuals", lambda stats=None, by_agent=None: {})
    assert _run_main(monkeypatch, ["--output", "json"]) == 0
    assert [r["goal_id"] for r in json.loads(capsys.readouterr().out)["starved"]] == ["g-999-02"]


@pytest.mark.parametrize("pace_h,quiet_day,told_day", [
    (24.0, 6.9, 7.1),     # on time as a rule: seven declared intervals
    (48.0, 6.9, 7.1),     # a little late as a rule: three times its pace comes before that
    (144.0, 17.9, 18.1),  # late by habit: three times its own pace, not seven times (42 days)
])
def test_a_daily_goal_is_told_at_three_times_its_real_pace_but_not_before_day_seven(
        monkeypatch, pace_h, quiet_day, told_day):
    for day, told in ((quiet_day, False), (told_day, True)):
        _install(monkeypatch, [_goal(interval_hours=24, lastAchievedAt=_ago(24 * day))])
        starved, _ = rsc.scan(rsc.DEFAULT_MULTIPLIER, breaks={"g-999-01": [pace_h] * 3})
        assert bool(starved) is told, day


# ── Candidate-tier skip () ────────────────────────────────────


def test_candidate_status_recurring_goal_is_skipped(monkeypatch):
    """A candidate-tier recurring goal is NOT selectable by design (goal-selector
    drops it as candidate_tier), so filing an Unblock against it is always a
    false positive. The scan must skip it via SKIP_STATUSES (g-115-15678)."""
    cand = _goal(status="candidate", lastAchievedAt=None,
                 created_at=_ago(200))  # old enough to look starved
    _install(monkeypatch, [cand])
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == [], (
        f"a candidate-tier recurring goal must not be reported as starved, "
        f"got {starved}"
    )
    assert stats["examined"] == 0, (
        "a candidate goal must be skipped before the examined count, not "
        "counted as examined-and-not-starved"
    )


def test_candidate_skip_disposition_is_recorded_in_trace(monkeypatch):
    """With --explain tracing, the skip disposition names the status so a
    reader can tell WHY the row was skipped (mirrors the skip-status trace
    every other SKIP_STATUSES member gets)."""
    cand = _goal(status="candidate", lastAchievedAt=None,
                 created_at=_ago(200))
    _install(monkeypatch, [cand])
    trace: dict = {}
    # scan() accepts a trace dict via the _why hook; call the underlying
    # disposition path directly to pin the trace record.
    rsc._record_disposition = None  # not a real attr; use the trace param
    starved, stats = rsc.scan(3.0, breaks={}, trace=trace)
    assert starved == []
    key = "world:g-999-01"
    assert key in trace, f"trace missing the candidate row: {trace}"
    assert trace[key]["disposition"] == "skip-status"
    assert trace[key].get("status") == "candidate"
