"""test_intake_pressure.py — the candidate tier's load signal (owner directive 2026-10-28).

world/conventions/goal-intake-management.md §3a. WHAT THIS SUITE PINS:

  1. CONFIG: only a literal `enabled: true` turns pressure on; a block that enables
     it but cannot be used reads OFF with one stderr line (I1, guard-424); the
     window is aspirations_eviction.age_days, never a knob of its own; pressure
     needs the candidate tier itself on.
  2. THE MEASURE on a hand-built queue: executable counts the non-recurring
     pending goals of active aspirations that the readiness predicate passes;
     completions count non-recurring goals whose terminal time lies inside the
     window, live plus archive, once per id; a zero rate is unbounded while work
     waits and zero while none does.
  3. THE STATE: hysteresis at both thresholds; between them, the previous state.
  4. THE CONTROLS: an empty live read and an undated share past 10% each fail.
  5. FAIL OPEN: current_state() answers `normal` for every problem with the
     reading, and never raises.
  6. ENSURE AND PUBLISH: a fresh shared reading is reused without measuring; a
     stale one is re-measured and its state carried into the hysteresis while it
     is still fresh enough to obey; nothing is published on a failed control, an
     error or a dry run; publish keeps a peer's newer reading and replaces an
     older, invalid or torn one.
  7. ONE FLEET, ONE READING: the reading's basename is merge-registered to the
     newest-wins handler; the CLI prints one line per `ensure` for the tick log.
  8. THE BORROWED PREDICATES are the owners' own (precheck-eval, the evictor).
  9. THE TICK asks `ensure` and nothing else, throttles itself, takes and frees a
     per-box lock, stamps even when the runner fails, never waits on the run,
     and is called from productivity-check fail-open beside its siblings.
 10. THE REPO CONFIG carries a usable block whose window is the eviction horizon.
 11. THE BURN METER: a row counts the queued and parked stocks and the window's
     filings (live over archive, one per id, HIGH case-blind), and says
     "unmeasured" rather than 0 when created_at is missing; only a measurement
     this box publishes writes a row, one per UTC day, and the check that counts
     is the in-lock read (through the real own-cloud backend too); a meter
     failure never fails the tick; the report measures its trend over the rows'
     own span, keeps a day's earliest row, and goes stale past 36 h; the read
     tells a new meter from a broken one; the store is class (b).
 12. FOCUS-LANE RELIEF (g-115-13618): the relief block reads OFF unless literally
     enabled and a bad floor leaves pressure itself on; an open lane is judged on its
     OWN queue (starved or shallow is relieved, full AND deep is held, the threshold
     exclusive); readiness still resolves across lanes; a closing lane relieves its
     closing work and nothing else; relief changes no reading.

NOT pinned here: the gate and groom consumers (test_intake_route_gate.py,
test_groom.py), the digest's rendering of the meter (test_completion_digest.py)
and a live measurement (run by hand: `intake_pressure.py measure`).

Run: py -3 -m pytest core/scripts/tests/test_intake_pressure.py -q
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import coordination_merge as cm  # noqa: E402
import intake_pressure as ip  # noqa: E402
from _dt import parse_naive_iso  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

PROJECT_ROOT = SCRIPTS.parent.parent
CONFIG = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"
TICK = SCRIPTS / "intake-pressure-tick.sh"
ITER_CLOSE = SCRIPTS / "iteration-close.sh"

NOW = dt.datetime(2026, 10, 28, 12, 0, 0)
STAMP_FMT = "%Y-%m-%dT%H:%M:%S"

BLOCK = {"enabled": True, "enter_depth_days": 21, "exit_depth_days": 14,
         "recompute_hours": 6, "stale_after_hours": 24,
         "park_origins": ["successor", "investigation"],
         "promote_cap_under_pressure": 0}
EVICTION = {"age_days": 3}
CFG = ip.parse_config({"enabled": True, "pressure": BLOCK}, EVICTION)


def _at(hours_ago):
    return (NOW - dt.timedelta(hours=hours_ago)).strftime(STAMP_FMT)


# --- stand-ins for the borrowed predicates (section 8 pins the real ones) ------

def _ready(goal, completed_ids, now):
    return all(b in completed_ids for b in goal.get("blocked_by") or [])


def _active(asps):
    return [a for a in asps if a.get("status") == "active"]


def _terminal(goal):
    return parse_naive_iso(goal.get("completed_at"))


def _borrow():
    return _ready, _active, _terminal


def _g(gid, status, *, at=None, **extra):
    goal = {"id": gid, "status": status, **extra}
    if at is not None:
        goal["completed_at"] = _at(at)
    return goal


def _asp(aid, goals, status="active"):
    return {"id": aid, "status": status, "goals": goals}


def _queue(pending, completions):
    """One active aspiration: `pending` ready goals and `completions` done inside the window."""
    return [_asp("asp-1", [_g(f"g-1-{i}", "pending") for i in range(pending)]
                 + [_g(f"g-1-{900 + i}", "completed", at=1 + i) for i in range(completions)])]


def _measure(live, archive=(), previous="normal", cfg=CFG, **kw):
    return ip.measure(list(live), list(archive), now=NOW, cfg=cfg, previous=previous,
                      ready=_ready, active=_active, terminal_dt=_terminal, agent="alpha", **kw)


def _reading(**over):
    doc = {"schema": ip.SCHEMA, "computed_at": NOW.strftime(STAMP_FMT),
           "computed_by": "alpha", "controls_pass": True, "config": ip.meaning(CFG),
           "state": "pressured", "depth_days": 40.0}
    doc.update(over)
    return doc


def _put(world, data):
    path = ip.reading_path(world)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode("utf-8"))
    return path


def _held(world):
    return json.loads(ip.reading_path(world).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. Config
# ---------------------------------------------------------------------------

def test_a_usable_block_parses_with_the_eviction_window():
    assert CFG["enabled"] is True
    assert CFG["park_origins"] == {"successor", "investigation"}
    assert (CFG["enter_depth_days"], CFG["exit_depth_days"]) == (21.0, 14.0)
    assert (CFG["recompute_hours"], CFG["stale_after_hours"]) == (6.0, 24.0)
    assert CFG["promote_cap_under_pressure"] == 0
    assert CFG["window_hours"] == 72.0


@pytest.mark.parametrize("tier", [
    None, {}, {"pressure": None}, {"pressure": {}}, {"pressure": [1]},
    {"pressure": dict(BLOCK, enabled=False)},
    {"pressure": dict(BLOCK, enabled="true")},
    {"pressure": dict(BLOCK, enabled=1)},
])
def test_pressure_reads_off_silently_unless_literally_enabled(tier, capsys):
    assert ip.parse_config(tier, EVICTION) == ip.OFF
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("over,eviction", [
    ({"park_origins": "successor"}, EVICTION),
    ({"enter_depth_days": 0}, EVICTION),
    ({"enter_depth_days": True}, EVICTION),
    ({"exit_depth_days": 21}, EVICTION),          # not below enter
    ({"exit_depth_days": 30}, EVICTION),
    ({"recompute_hours": -1}, EVICTION),
    ({"stale_after_hours": "24"}, EVICTION),
    ({"promote_cap_under_pressure": -1}, EVICTION),
    ({"promote_cap_under_pressure": 1.5}, EVICTION),
    ({"promote_cap_under_pressure": True}, EVICTION),
    ({}, {}),                                      # no window
    ({}, {"age_days": 0}),
    ({}, {"age_days": True}),
    ({}, None),
])
def test_an_enabled_block_that_cannot_be_used_reads_off_and_says_so(over, eviction, capsys):
    assert ip.parse_config({"pressure": dict(BLOCK, **over)}, eviction) == ip.OFF
    err = capsys.readouterr().err
    assert "[intake-pressure] WARN" in err and "reads OFF" in err


@pytest.mark.parametrize("key", sorted(set(BLOCK) - {"enabled"}))
def test_a_missing_key_reads_off_and_names_it(key, capsys):
    block = {k: v for k, v in BLOCK.items() if k != key}
    assert ip.parse_config({"pressure": block}, EVICTION) == ip.OFF
    assert key in capsys.readouterr().err


def _root(tmp_path, *, tier_on=True, block=BLOCK, eviction=EVICTION):
    root = tmp_path / "root"
    (root / "core" / "config").mkdir(parents=True)
    doc = {"candidate_tier": {"enabled": tier_on, "candidate_origins": ["idea"],
                              "exempt_origins": ["unblock"], "pressure": block},
           "aspirations_eviction": eviction}
    (root / "core" / "config" / "aspirations.yaml").write_text(yaml.safe_dump(doc),
                                                                encoding="utf-8")
    return root


def test_load_config_needs_the_candidate_tier_itself_on(tmp_path):
    assert ip.load_config(_root(tmp_path / "on"))["enabled"] is True
    assert ip.load_config(_root(tmp_path / "off", tier_on=False)) == ip.OFF


def test_load_config_reads_a_missing_file_as_off_silently(tmp_path, capsys):
    assert ip.load_config(tmp_path) == ip.OFF
    assert capsys.readouterr().err == ""


def test_load_config_reads_an_unreadable_file_as_off_and_says_so(tmp_path, capsys):
    (tmp_path / "core" / "config").mkdir(parents=True)
    (tmp_path / "core" / "config" / "aspirations.yaml").write_text("a: [\n", encoding="utf-8")
    assert ip.load_config(tmp_path) == ip.OFF
    assert "[intake-pressure] WARN" in capsys.readouterr().err


def test_meaning_leaves_out_the_cadences():
    """A cadence edit must not orphan a good reading; a threshold edit must."""
    assert ip.meaning(CFG) == {"enter_depth_days": 21.0, "exit_depth_days": 14.0,
                               "window_hours": 72.0}


# ---------------------------------------------------------------------------
# 2. The measure
# ---------------------------------------------------------------------------

def test_executable_counts_ready_non_recurring_pending_goals_of_active_aspirations():
    live = [_asp("asp-1", [
        _g("g-1-1", "pending"),                               # counts
        _g("g-1-2", "pending", recurring=True),               # recurring
        _g("g-1-3", "candidate"),                             # parked
        _g("g-1-4", "pending", blocked_by=["g-1-99"]),        # not ready
        _g("g-1-5", "pending", blocked_by=["g-1-6"]),         # ready: blocker done
        _g("g-1-6", "completed", at=1),
        _g("g-1-7", "in-progress"),
        "not a goal",
    ]), _asp("asp-2", [_g("g-2-1", "pending")], status="paused")]
    assert _measure(live)["executable"] == 2


def test_completions_count_the_window_live_plus_archive_once_per_goal():
    live = [_asp("asp-1", [
        _g("g-1-1", "completed", at=1),
        _g("g-1-2", "completed", at=71.9),                    # inside the edge
        _g("g-1-3", "completed", at=72.1),                    # outside
        _g("g-1-4", "completed", at=2, recurring=True),       # recurring
        _g("g-1-5", "skipped", at=2),                         # not completed
        _g("g-1-6", "pending"),
    ])]
    archive = [_asp("asp-9", [
        _g("g-9-1", "completed", at=5),                       # archive only: counts
        _g("g-1-1", "completed", at=1),                       # also live: once
    ], status="completed")]
    r = _measure(live, archive)
    assert r["completed_in_window"] == 3
    assert r["detail"]["completed_in_window_from_archive"] == 1
    assert r["completions_per_day"] == 1.0
    assert (r["executable"], r["depth_days"]) == (1, 1.0)


def test_depth_is_executable_over_the_daily_rate():
    r = _measure(_queue(pending=90, completions=6))           # 2/day
    assert (r["completions_per_day"], r["depth_days"], r["state"]) == (2.0, 45.0, "pressured")


@pytest.mark.parametrize("pending,depth,state", [(3, None, "pressured"), (0, 0.0, "normal")])
def test_a_zero_rate_is_unbounded_while_work_waits_and_zero_when_none_does(pending, depth, state):
    live = [_asp("asp-1", [_g(f"g-1-{i}", "pending") for i in range(pending)]
                 + [_g("g-1-99", "completed", at=100)])]
    r = _measure(live)
    assert (r["completed_in_window"], r["depth_days"], r["state"]) == (0, depth, state)


def test_the_reading_carries_its_provenance_and_meaning():
    r = _measure(_queue(30, 3))
    assert r["schema"] == ip.SCHEMA and r["scope"] == "world"
    assert r["computed_at"] == NOW.strftime(STAMP_FMT) and r["computed_by"] == "alpha"
    assert r["config"] == ip.meaning(CFG) and r["previous_state"] == "normal"


# ---------------------------------------------------------------------------
# 2b. The worker-claimable count (): the reading carries the narrow
# count when the predicate is borrowed, and reports it UNMEASURED when not —
# never a false 0.
# ---------------------------------------------------------------------------

def test_the_reading_reports_worker_claimable_unmeasured_when_not_borrowed():
    r = _measure(_queue(30, 3))
    assert r["worker_claimable"] is None


def test_the_reading_counts_worker_claimable_with_a_borrowed_predicate():
    goals = [_asp("asp-1", [_g("g-ok", "pending"), _g("g-held", "pending", executable_by_role="reducer")])]
    r = _measure(goals, worker_claimable=_wc_claimable, roster=lambda: ("alpha",))
    assert r["worker_claimable"] == 1          # g-ok counts; g-held is reducer-only


def test_worker_claimable_never_reads_zero_from_an_empty_roster():
    r = _measure(_queue(3, 0), worker_claimable=_wc_claimable, roster=lambda: ())
    assert r["worker_claimable"] is None       # no fleet to read is unmeasured, not idle


def test_the_borrowed_predicate_and_roster_load_from_the_snapshot():
    claimable, roster = ip._borrow_worker_claimable()
    assert callable(claimable) and callable(roster)   # one definition, borrowed (I1)


def test_the_burn_row_carries_the_reading_worker_claimable():
    reading = _reading(executable=5, worker_claimable=3,
                       completed_in_window=10, completions_per_day=3.33)
    row = ip.burn_row(reading, [], [], now=NOW, window_hours=72, active=_active)
    assert row["worker_claimable"] == 3
    # A pre-column reading (key absent) renders None, not KeyError and not 0:
    old = {k: v for k, v in reading.items() if k != "worker_claimable"}
    assert ip.burn_row(old, [], [], now=NOW, window_hours=72, active=_active)["worker_claimable"] is None


def _wc_claimable(goal, agent, completed_ids, now):
    """Stand-in for the snapshot's predicate: pending + not reducer-only + no defer."""
    return (goal.get("status") == "pending" and not goal.get("defer_reason")
            and str(goal.get("executable_by_role") or "").lower() != "reducer")


# ---------------------------------------------------------------------------
# 3. The state
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("depth,previous,state", [
    (21.0, "normal", "pressured"), (60, "normal", "pressured"), (None, "normal", "pressured"),
    (14.0, "pressured", "normal"), (3, "pressured", "normal"), (0.0, "pressured", "normal"),
    (20.9, "pressured", "pressured"), (14.1, "pressured", "pressured"),
    (20.9, "normal", "normal"), (17, None, "normal"), (17, "bogus", "normal"),
])
def test_hysteresis(depth, previous, state):
    assert ip.next_state(depth, previous, CFG) == state


def test_the_measure_carries_the_previous_state_between_the_thresholds():
    queue = _queue(pending=51, completions=9)                 # 3/day -> 17 days
    assert _measure(queue, previous="pressured")["state"] == "pressured"
    assert _measure(queue, previous="normal")["state"] == "normal"


# ---------------------------------------------------------------------------
# 4. The controls
# ---------------------------------------------------------------------------

def test_an_empty_live_read_fails_its_control():
    r = _measure([])
    assert r["controls"]["read_live"] is False and r["controls_pass"] is False


def test_an_undated_share_past_ten_percent_fails_its_control():
    goals = [_g(f"g-1-{i}", "completed", at=1) for i in range(9)] + [_g("g-1-90", "completed")]
    assert _measure([_asp("asp-1", goals)])["controls_pass"] is True        # 1 in 10
    goals.append(_g("g-1-91", "completed"))
    r = _measure([_asp("asp-1", goals)])                                     # 2 in 11
    assert r["controls"]["undated_share"] is False and r["controls_pass"] is False


# ---------------------------------------------------------------------------
# 5. Fail open
# ---------------------------------------------------------------------------

def test_a_fresh_valid_reading_is_obeyed(tmp_path):
    _put(tmp_path, _reading())
    st = ip.current_state(tmp_path, CFG, NOW + dt.timedelta(hours=23))
    assert (st["state"], st["depth_days"]) == ("pressured", 40.0)


def test_a_stamp_inside_the_skew_tolerance_is_obeyed(tmp_path):
    _put(tmp_path, _reading(computed_at=_at(-0.05)))          # 3 minutes ahead
    assert ip.current_state(tmp_path, CFG, NOW)["state"] == "pressured"


@pytest.mark.parametrize("data,why", [
    (None, "no reading"),
    (b"{", "not valid JSON"),
    (b"\xff\xfe\x00", "not valid JSON"),
    (b"[]", "not a JSON object"),
    (_reading(schema=2), "schema"),
    (_reading(computed_at="yesterday"), "computed_at"),
    (_reading(computed_at=None), "computed_at"),
    (_reading(controls_pass=False), "controls"),
    (_reading(controls_pass="true"), "controls"),
    (_reading(config=dict(ip.meaning(CFG), enter_depth_days=30.0)), "other thresholds"),
    (_reading(config=None), "other thresholds"),
    (_reading(state="overloaded"), "not a state"),
    (_reading(computed_at=_at(-0.2)), "future"),               # 12 minutes ahead
    (_reading(computed_at=_at(24)), "stale"),
])
def test_every_problem_with_the_reading_reads_normal(tmp_path, data, why):
    if data is not None:
        _put(tmp_path, data)
    st = ip.current_state(tmp_path, CFG, NOW)
    assert st["state"] == "normal" and why in st["reason"], st


def test_pressure_off_reads_normal_without_reading_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(ip, "read_reading", lambda w: pytest.fail("read while off"))
    assert ip.current_state(tmp_path, ip.OFF, NOW) == {"state": "normal",
                                                       "reason": "pressure is off"}


def test_current_state_never_raises(tmp_path, monkeypatch):
    def boom(_world):
        raise RuntimeError("x")
    monkeypatch.setattr(ip, "read_reading", boom)
    assert ip.current_state(tmp_path, CFG, NOW) == {
        "state": "normal", "reason": "pressure read raised RuntimeError"}


def test_a_valid_reading_hands_its_completion_rate_to_the_consumer(tmp_path):
    """groom.flow_cap sizes the promote budget from this rate (owner 2026-12-09)."""
    _put(tmp_path, _reading(state="normal", completions_per_day=70.0))
    assert ip.current_state(tmp_path, CFG, NOW)["completions_per_day"] == 70.0


def test_a_failed_refresh_still_reads_the_local_copy_and_says_so(tmp_path, monkeypatch):
    """The copy's own computed_at still bounds how old a reading can be obeyed."""
    import storage_backend

    class Unreachable:
        def refresh(self, path):
            raise ConnectionError("store down")
    monkeypatch.setattr(storage_backend, "get_backend", lambda: Unreachable())
    _put(tmp_path, _reading())
    st = ip.current_state(tmp_path, CFG, NOW)
    assert st["state"] == "pressured" and "refresh failed (ConnectionError)" in st["reason"]


# ---------------------------------------------------------------------------
# 6. Ensure and publish
# ---------------------------------------------------------------------------

def _ensure(root, world, **kw):
    kw.setdefault("now", NOW)
    kw.setdefault("fetch", lambda: (_queue(60, 3), []))      # 1/day -> 60 days
    kw.setdefault("borrow", _borrow)
    # A published measurement also writes the burn meter's row from the FULL live
    # read; the default would read the live daemon (section 11 pins the meter).
    kw.setdefault("fetch_full", lambda: _queue(60, 3))
    return ip.ensure(root, world, agent="alpha", **kw)


def test_ensure_publishes_a_first_reading(tmp_path):
    world = tmp_path / "world"
    out, rc = _ensure(_root(tmp_path), world)
    assert (rc, out["outcome"]) == (0, "COMPUTED")
    held = _held(world)
    assert (held["state"], held["depth_days"], held["computed_by"]) == ("pressured", 60.0, "alpha")
    assert held["computed_at"] == NOW.strftime(STAMP_FMT)


def test_ensure_reuses_a_fresh_shared_reading_without_measuring(tmp_path):
    world = tmp_path / "world"
    path = _put(world, _reading(computed_at=_at(5.9), state="normal", depth_days=9.0))
    before = path.read_bytes()
    out, rc = _ensure(_root(tmp_path), world, fetch=lambda: pytest.fail("measured anyway"))
    assert (rc, out["outcome"], out["state"], out["depth_days"]) == (0, "REUSED", "normal", 9.0)
    assert "reading" not in out, "a reused reading is summarised, not copied into the tick log"
    assert path.read_bytes() == before


def test_ensure_carries_a_still_fresh_state_into_the_hysteresis(tmp_path):
    """Older than recompute_hours, so it is re-measured; younger than stale_after_hours,
    so its state is the `previous` a between-thresholds depth keeps."""
    world = tmp_path / "world"
    _put(world, _reading(computed_at=_at(7), state="pressured"))
    out, rc = _ensure(_root(tmp_path), world, fetch=lambda: (_queue(51, 9), []))   # 17 days
    assert (rc, out["outcome"]) == (0, "COMPUTED")
    held = _held(world)
    assert (held["depth_days"], held["previous_state"], held["state"]) == (17.0, "pressured", "pressured")


def test_ensure_does_not_carry_a_stale_state(tmp_path):
    world = tmp_path / "world"
    _put(world, _reading(computed_at=_at(25), state="pressured"))
    _ensure(_root(tmp_path), world, fetch=lambda: (_queue(51, 9), []))
    held = _held(world)
    assert (held["previous_state"], held["state"]) == ("normal", "normal")


def test_force_measures_a_fresh_reading_anyway(tmp_path):
    world = tmp_path / "world"
    _put(world, _reading(computed_at=_at(1), state="normal", depth_days=9.0))
    out, rc = _ensure(_root(tmp_path), world, force=True)
    assert (rc, out["outcome"]) == (0, "COMPUTED") and _held(world)["depth_days"] == 60.0


def test_failed_controls_publish_nothing(tmp_path):
    world = tmp_path / "world"
    out, rc = _ensure(_root(tmp_path), world, fetch=lambda: ([], []))
    assert (rc, out["outcome"]) == (2, "NOT-PUBLISHED") and "read_live" in out["reason"]
    assert not ip.reading_path(world).exists()


@pytest.mark.parametrize("exc", [RuntimeError("daemon down"), SystemExit(1)])
def test_an_error_publishes_nothing(tmp_path, exc):
    def fetch():
        raise exc
    world = tmp_path / "world"
    out, rc = _ensure(_root(tmp_path), world, fetch=fetch)
    assert (rc, out["outcome"]) == (2, "ERROR")
    assert not ip.reading_path(world).exists()


def test_a_dry_run_measures_past_a_fresh_reading_and_publishes_nothing(tmp_path):
    world = tmp_path / "world"
    path = _put(world, _reading(computed_at=_at(1), state="normal", depth_days=9.0))
    before = path.read_bytes()
    out, rc = _ensure(_root(tmp_path), world, dry_run=True)
    assert (rc, out["outcome"], out["reading"]["depth_days"]) == (0, "MEASURED", 60.0)
    assert path.read_bytes() == before


def test_disabled_is_a_quiet_zero_that_reads_nothing(tmp_path):
    out, rc = _ensure(_root(tmp_path, tier_on=False), tmp_path / "world",
                      fetch=lambda: pytest.fail("measured while off"))
    assert (rc, out["outcome"]) == (0, "DISABLED")


def test_a_failed_publish_publishes_nothing_and_says_so(tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(ip, "publish", refuse)
    out, rc = _ensure(_root(tmp_path), tmp_path / "world")
    assert (rc, out["outcome"]) == (2, "NOT-PUBLISHED") and "disk full" in out["reason"]


def _ours():
    return _reading(computed_at=NOW.strftime(STAMP_FMT), state="normal", depth_days=12.0)


def test_publish_keeps_a_peers_newer_valid_reading(tmp_path):
    peer = _reading(computed_at=_at(-1 / 60), state="pressured", computed_by="zeta")
    path = _put(tmp_path, peer)
    outcome, winner = ip.publish(path, _ours(), CFG, clock=lambda: NOW)
    assert outcome == "REUSED-PEER" and winner["computed_by"] == "zeta"
    assert _held(tmp_path)["computed_by"] == "zeta"


@pytest.mark.parametrize("peer", [
    _reading(computed_at=_at(1), computed_by="zeta"),                                 # older
    _reading(computed_at=_at(-1 / 60), computed_by="zeta", config={"other": 1}),      # newer, invalid
    _reading(computed_at=_at(-1), computed_by="zeta"),                                # past the skew
])
def test_publish_replaces_an_older_or_unusable_reading(tmp_path, peer):
    path = _put(tmp_path, peer)
    outcome, winner = ip.publish(path, _ours(), CFG, clock=lambda: NOW)
    assert outcome == "COMPUTED" and _held(tmp_path) == _ours() == winner


@pytest.mark.parametrize("raw", [b"{", b"", b"not json"])
def test_publish_replaces_a_torn_file(tmp_path, raw):
    path = _put(tmp_path, raw)
    outcome, _winner = ip.publish(path, _ours(), CFG, clock=lambda: NOW)
    assert outcome == "COMPUTED" and _held(tmp_path) == _ours()


# ---------------------------------------------------------------------------
# 7. One fleet, one reading
# ---------------------------------------------------------------------------

def test_the_reading_is_merge_registered_to_the_newest_wins_handler():
    assert ip.READING_RELPATH == ("readings", "intake-pressure.json")
    for path in ("world/readings/intake-pressure.json",
                 r"C:\x\world\readings\intake-pressure.json",
                 "/opt/mind/.mind-data/world/readings/intake-pressure.json",
                 "intake-pressure.json"):
        assert cm.merge_handler_for(path) is cm.merge_strategic_scan_world_snapshot, path
    for name in ("intake-pressure.json.bak", "intake-pressure.yaml", "old-intake-pressure.json"):
        assert cm.merge_handler_for(f"world/readings/{name}") is None, name


def test_the_merge_keeps_the_newest_reading_in_both_orders():
    handler = cm.merge_handler_for("world/readings/intake-pressure.json")
    older = json.dumps(_reading(computed_at=_at(6))).encode("utf-8")
    newer = json.dumps(_reading(state="normal")).encode("utf-8")
    assert handler(older, newer) == newer and handler(newer, older) == newer


def test_the_starvation_failsafe_and_the_drain_never_read_pressure(tmp_path, monkeypatch):
    """I1: the two ways out of a parked queue must not depend on the signal that parks it.

    precheck-eval.py does read pressure, on one path: a worker Body's park, which is not a way out of a
    parked queue (g-353-13743 constraint 4). So the fail-safe is pinned by what it answers under each
    reading, and the park is the control that the reading reached the code."""
    pe = ip._load("precheck-eval.py", "precheck_eval_for_i1")
    waiting = {"goal_id": "g-901-02", "id": "g-901-02", "asp_id": "asp-901", "source": "world",
               "status": "candidate", "priority": "MEDIUM", "created_at": _at(48)}
    monkeypatch.setattr(pe, "_live_candidates", lambda: ([dict(waiting)], None))
    # : the fail-safe promotes a candidate that names a need; its reasons
    # seam reads groom.py's holding lane live, so it is faked (it reads no pressure).
    monkeypatch.setattr(pe, "_promote_reasons", lambda cands: (
        {pe._candidate_key(g): "NECESSITY blocker cites g-901-03" for g in cands}, None))
    monkeypatch.setattr(ip, "load_config", lambda root: {"enabled": True})
    census = tmp_path / "select-census.json"
    stamp = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).strftime(STAMP_FMT)
    census.write_text(json.dumps({"eligible": 0, "undetermined": 0, "ts": stamp}), encoding="utf-8")
    config = {"pipeline_low_water_mark": 3, "candidate_tier": {"enabled": True, "auto_promote_batch": 5}}
    queue = [_asp("asp-901", [_g("g-901-02", "candidate")])]

    def depth(state, **worker):
        monkeypatch.setattr(ip, "current_state", lambda *a, **k: {"state": state})
        args = SimpleNamespace(apply=False, worker_census=None, agent=None)
        vars(args).update(worker)
        return pe.cmd_pipeline_depth(args, config, queue)

    assert depth(ip.PRESSURED) == depth(ip.NORMAL)
    assert depth(ip.PRESSURED)["would_promote"] == ["g-901-02"]
    park = {"worker_census": str(census), "agent": "agent-a"}
    assert depth(ip.NORMAL, **park)["would_promote"] == ["g-901-02"]
    assert depth(ip.PRESSURED, **park).get("intake_pressure") == "pressured"
    src = (SCRIPTS / "groom.py").read_text(encoding="utf-8")
    drain = src[src.index("def cmd_drain("):]
    drain = drain[:drain.index("\ndef ", 1)]
    assert "pressure" not in drain


def test_ensure_prints_one_line_and_the_others_print_for_people(tmp_path, monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(ip, "ensure", lambda root, world, **kw: (
        {"outcome": "REUSED", "dry_run": kw["dry_run"], "force": kw["force"]}, 0))
    assert ip.main(["ensure", "--force"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and json.loads(out) == {"outcome": "REUSED", "dry_run": False,
                                                       "force": True}
    assert ip.main(["measure"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") > 1 and json.loads(out)["dry_run"] is True


def test_no_world_is_an_error_not_a_reading(monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", None)
    assert ip.main(["status"]) == 2
    assert json.loads(capsys.readouterr().out)["outcome"] == "ERROR"


# ---------------------------------------------------------------------------
# 8. The borrowed predicates are the owners' own
# ---------------------------------------------------------------------------

def test_the_borrowed_predicates_are_precheck_evals_and_the_evictors():
    ready, active, terminal = ip.predicates()
    assert (ready.__name__, active.__name__, terminal.__name__) == (
        "_ready", "_active_aspirations", "_terminal_dt")
    assert Path(ready.__code__.co_filename).name == "precheck-eval.py"
    assert Path(terminal.__code__.co_filename).name == "aspirations-evict-completed.py"
    # One behaviour each, so a renamed-but-different function is noticed.
    assert ready({"blocked_by": ["g-1"]}, {"g-1"}, NOW) is True
    assert ready({"blocked_by": ["g-1"]}, set(), NOW) is False
    assert ready({"deferred_until": _at(-1)}, set(), NOW) is False
    assert [a["id"] for a in active({"aspirations": [_asp("a", []), _asp("b", [], "paused")]})] == ["a"]
    assert terminal({"completed_date": "2026-10-27"}) == dt.datetime(2026, 10, 27)


# ---------------------------------------------------------------------------
# 9. The tick
# ---------------------------------------------------------------------------

STUB = '''\
import json, os, sys, time
with open(os.environ["STUB_OUT"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "world": os.environ.get("MIND_WORLD")}) + "\\n")
gate = os.environ.get("STUB_WAIT_FOR")
if gate:
    end = time.time() + 12
    while not os.path.exists(gate) and time.time() < end:
        time.sleep(0.05)
print(json.dumps({"outcome": "REUSED", "state": "normal"}))
sys.exit(int(os.environ.get("STUB_RC", "0")))
'''

_SCRUB = ("INTAKE_PRESSURE_TICK_RUNNER", "INTAKE_PRESSURE_TICK_STATE_DIR",
          "INTAKE_PRESSURE_TICK_SYNC", "MIND_AGENT", "MIND_AGENT_DIR", "MIND_SID",
          "STUB_OUT", "STUB_RC", "STUB_WAIT_FOR")
LOCK_RECLAIM_S = 2 * 3600


class Box:
    """One staged root and every seam. The script and `_paths.sh` are COPIED
    (guard-2534); world and meta are tmp dirs and the backend is local (guard-955)."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "root"
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        for name in ("intake-pressure-tick.sh", "_paths.sh", "_platform.sh"):
            shutil.copy2(SCRIPTS / name, scripts / name)
        self.tick = scripts / "intake-pressure-tick.sh"
        self.world, self.meta = self.root / "world", self.root / "meta"
        self.world.mkdir()
        self.meta.mkdir()
        self.stub = tmp_path / "stub-runner.py"
        self.stub.write_text(STUB, encoding="utf-8")
        self.out = tmp_path / "stub-calls.jsonl"
        self.state = tmp_path / "state"
        self.stamp = self.state / ".intake-pressure-tick-last-run"
        self.lock = self.state / ".intake-pressure-tick-lock"
        self.log = self.state / "intake-pressure-tick.log"

    def run(self, *, sync=True, timeout=60, **extra):
        env = os.environ.copy()
        for name in _SCRUB:
            env.pop(name, None)
        env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(self.world),
                    "MIND_META": str(self.meta), "STUB_OUT": str(self.out),
                    "INTAKE_PRESSURE_TICK_RUNNER": str(self.stub),
                    "INTAKE_PRESSURE_TICK_STATE_DIR": str(self.state)})
        if sync:
            env["INTAKE_PRESSURE_TICK_SYNC"] = "1"
        env.update({k: str(v) for k, v in extra.items()})
        return subprocess.run(bash_cmd(self.tick), cwd=str(self.root), env=env,
                              capture_output=True, text=True, timeout=timeout)

    def calls(self):
        if not self.out.exists():
            return []
        return [json.loads(line) for line in self.out.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def age(self, path, seconds):
        t = time.time() - seconds
        os.utime(path, (t, t))


def test_the_tick_asks_ensure_and_logs_one_pass(tmp_path):
    box = Box(tmp_path)
    r = box.run()
    assert r.returncode == 0, r.stderr
    calls = box.calls()
    assert [c["argv"] for c in calls] == [["ensure"]]
    assert calls[0]["world"] and calls[0]["world"].replace("\\", "/").endswith("/world")
    log = box.log.read_text(encoding="utf-8")
    assert "intake-pressure tick rc=0 " in log and '"outcome": "REUSED"' in log, log
    assert box.stamp.exists() and not box.lock.exists()


def test_a_second_call_inside_thirty_minutes_is_throttled(tmp_path):
    box = Box(tmp_path)
    assert box.run().returncode == 0 and box.run().returncode == 0
    assert len(box.calls()) == 1


def test_the_throttle_boundary_holds_on_both_sides(tmp_path):
    box = Box(tmp_path)
    box.state.mkdir()
    box.stamp.write_text("")
    box.age(box.stamp, 29 * 60)
    assert box.run().returncode == 0 and box.calls() == []
    box.age(box.stamp, 31 * 60)
    assert box.run().returncode == 0 and len(box.calls()) == 1


def test_a_stamp_dated_in_the_future_is_due(tmp_path):
    box = Box(tmp_path)
    box.state.mkdir()
    box.stamp.write_text("")
    box.age(box.stamp, -3600)
    assert box.run().returncode == 0 and len(box.calls()) == 1


def test_a_fresh_lock_blocks_the_run_and_is_left_alone(tmp_path):
    box = Box(tmp_path)
    box.lock.mkdir(parents=True)
    box.age(box.lock, LOCK_RECLAIM_S - 100)
    assert box.run().returncode == 0 and box.calls() == []
    assert box.lock.is_dir() and not box.stamp.exists()


def test_a_stale_lock_is_reclaimed_and_the_run_proceeds(tmp_path):
    box = Box(tmp_path)
    box.lock.mkdir(parents=True)
    box.age(box.lock, LOCK_RECLAIM_S + 100)
    r = box.run()
    assert r.returncode == 0 and len(box.calls()) == 1, r.stderr
    assert not box.lock.exists() and box.stamp.exists()


def test_a_failing_runner_is_logged_and_still_stamps(tmp_path):
    """Retried once per interval, not once per iteration; the tick itself stays rc 0."""
    box = Box(tmp_path)
    r = box.run(STUB_RC=2)
    assert r.returncode == 0
    assert "intake-pressure tick rc=2 " in box.log.read_text(encoding="utf-8")
    assert box.stamp.exists() and not box.lock.exists()


def test_the_run_is_backgrounded_and_holds_the_lock_while_in_flight(tmp_path):
    box = Box(tmp_path)
    gate = tmp_path / "release"
    # Both bounds cap only a FAILING run: a tick that did not background would block until the
    # gate opens, and the gate opens only after run() returns. 8 s was exceeded under suite load
    # on Windows (2026-10-28), so both use the class default.
    r = box.run(sync=False, STUB_WAIT_FOR=gate)
    assert r.returncode == 0, r.stderr
    assert box.lock.is_dir() and not box.stamp.exists(), "the tick returned before the run ended"
    gate.write_text("go")
    deadline = time.time() + 60
    while time.time() < deadline and (box.lock.exists() or not box.stamp.exists()):
        time.sleep(0.1)
    assert box.stamp.exists() and not box.lock.exists()


def _code_lines(path):
    return [(i, ln) for i, ln in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if ln.strip() and not ln.lstrip().startswith("#")]


def test_the_runner_line_asks_ensure_and_nothing_else():
    starts = [ln for _n, ln in _code_lines(TICK) if '"$RUNNER"' in ln]
    assert len(starts) == 1, starts
    assert re.fullmatch(r'\s*out="\$\(python3 "\$RUNNER" ensure 2>&1\)"; rc=\$\?', starts[0]), starts[0]
    assert 'RUNNER="${INTAKE_PRESSURE_TICK_RUNNER:-$SCRIPT_DIR/intake_pressure.py}"' in TICK.read_text(
        encoding="utf-8")


def _enclosing_function(lines, index):
    for i in range(index, -1, -1):
        m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{", lines[i])
        if m:
            return m.group(1)
    return None


def test_iteration_close_calls_the_tick_fail_open_beside_its_siblings():
    text = ITER_CLOSE.read_text(encoding="utf-8")
    lines = text.splitlines()
    ours = [i for i, ln in enumerate(lines)
            if 'intake-pressure-tick.sh"' in ln and not ln.lstrip().startswith("#")]
    sib = [i for i, ln in enumerate(lines)
           if 'aspirations-evict-tick.sh"' in ln and not ln.lstrip().startswith("#")]
    assert len(ours) == 1 and len(sib) == 1, (ours, sib)
    assert lines[ours[0]].strip() == 'bash "$SCRIPT_DIR/intake-pressure-tick.sh" \\'
    assert lines[ours[0] + 1].strip() == '>>"$CORE_ROOT/logs/iteration-close-stderr.log" 2>&1 || true'
    assert _enclosing_function(lines, ours[0]) == _enclosing_function(lines, sib[0]) is not None
    assert "INTAKE_PRESSURE_TICK" not in text, "the test seams must not reach the call site"


# ---------------------------------------------------------------------------
# 10. The repo config
# ---------------------------------------------------------------------------

def test_the_repo_pressure_block_is_usable_with_the_eviction_window():
    """The shipped `enabled` VALUE is not pinned (): only that it is a literal
    bool and that the loader agrees with it."""
    doc = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    tier, block = doc["candidate_tier"], doc["candidate_tier"]["pressure"]
    assert isinstance(block["enabled"], bool)
    cfg = ip.parse_config(dict(tier, pressure=dict(block, enabled=True)),
                          doc["aspirations_eviction"])
    assert cfg["enabled"] is True, "the shipped block cannot be used"
    assert cfg["window_hours"] == doc["aspirations_eviction"]["age_days"] * 24
    assert ip.load_config(PROJECT_ROOT)["enabled"] is (tier["enabled"] is True and block["enabled"])


def test_the_repo_relief_block_is_usable_and_the_loader_agrees_with_it():
    """Like the block above, the shipped `enabled` VALUE is not pinned: only that it is a
    literal bool, that a floor is shipped beside it, and that the loader agrees."""
    doc = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    tier = doc["candidate_tier"]
    block = tier["pressure"]["focus_lane_relief"]
    assert isinstance(block["enabled"], bool)
    relief = ip.parse_relief(dict(block, enabled=True))
    assert relief["enabled"] is True, "the shipped relief block cannot be used"
    cfg = ip.parse_config(dict(tier, pressure=dict(tier["pressure"], enabled=True)),
                          doc["aspirations_eviction"])
    assert cfg["focus_lane_relief"] == (relief if block["enabled"] else {"enabled": False})


# ---------------------------------------------------------------------------
# 11. The burn meter
# ---------------------------------------------------------------------------

def _c(gid, status, *, created_h=None, priority="MEDIUM", **extra):
    """A goal created `created_h` hours before NOW (None: no created_at, as in the compact read)."""
    goal = {"id": gid, "status": status, "priority": priority, **extra}
    if created_h is not None:
        goal["created_at"] = _at(created_h)
    return goal


def _published(**over):
    return _reading(executable=60, completions_per_day=1.0, **over)


def _row(t, queued, parked, **over):
    row = {"schema": ip.BURN_SCHEMA, "date": t.strftime("%Y-%m-%d"), "computed_at": t.strftime(STAMP_FMT),
           "computed_by": "alpha", "window_hours": 72.0, "queued": queued, "parked": parked,
           "executable": queued, "filed_per_day": 10.0, "filed_high_per_day": 2.0,
           "filed_still_parked_per_day": 3.0, "completions_per_day": 40.0, "depth_days": 30.0,
           "state": "pressured"}
    row.update(over)
    return row


T0 = dt.datetime(2026, 10, 20, 1, 0, 0)
DAY = dt.timedelta(days=1)


def test_a_row_counts_the_stocks_and_the_windows_filings_once_per_goal():
    live = [_asp("asp-1", [
        _c("g-1-1", "pending", created_h=1),
        _c("g-1-2", "in-progress", created_h=100),
        _c("g-1-3", "blocked", created_h=200),
        _c("g-1-4", "candidate", created_h=2),
        _c("g-1-5", "candidate", created_h=500),
        _c("g-1-6", "completed", created_h=3, priority="HIGH"),
        _c("g-1-7", "skipped", created_h=4),
        _c("g-1-8", "pending", created_h=5, recurring=True),
        _c("g-1-9", "pending", created_h=6, priority="high"),
    ]), _asp("asp-2", [_c("g-2-1", "pending", created_h=1)], status="paused")]
    archive = [_asp("asp-9", [
        _c("g-9-1", "completed", created_h=10),
        _c("g-1-1", "pending", created_h=1, priority="HIGH"),   # an older copy: the live record wins
        _c("g-9-2", "completed", created_h=80),
    ])]
    row = ip.burn_row(_published(), live, archive, now=NOW, window_hours=72.0, active=_active)
    # open: 1-1, 1-2, 1-3, 1-9 queued and 1-4, 1-5 parked; terminal, recurring and paused are out
    assert (row["queued"], row["parked"]) == (4, 2)
    # filed in 72 h: 1-1, 1-4, 1-6, 1-7, 1-9 and the archived 9-1; HIGH: 1-6 and 1-9; parked: 1-4
    assert row["detail"] == {"live_goals": 8, "undated_live": 0, "filed_in_window": 6}
    assert (row["filed_per_day"], row["filed_high_per_day"], row["filed_still_parked_per_day"]) == (
        2.0, 0.67, 0.33)
    assert (row["date"], row["computed_at"], row["executable"], row["completions_per_day"],
            row["depth_days"], row["state"]) == ("2026-10-28", NOW.strftime(STAMP_FMT), 60, 1.0,
                                                 40.0, "pressured")
    assert set(ip.BURN_KEYS) <= set(row), "the reader would drop the writer's own row"


def test_a_read_without_created_at_leaves_the_filings_unmeasured_not_zero():
    """The compact read drops created_at: a quiet queue would be invented (guard-2298)."""
    row = ip.burn_row(_published(), _queue(10, 2), [], now=NOW, window_hours=72.0, active=_active)
    assert (row["queued"], row["parked"]) == (10, 0)
    assert (row["filed_per_day"], row["filed_high_per_day"], row["filed_still_parked_per_day"]) == (
        None, None, None)
    assert row["detail"] == {"live_goals": 12, "undated_live": 12, "filed_in_window": None}


def test_a_published_measurement_gives_the_meter_one_row_per_day(tmp_path):
    world, root = tmp_path / "world", _root(tmp_path)
    full = lambda: _queue(60, 3)  # noqa: E731
    out, rc = _ensure(root, world, fetch_full=full)
    assert (rc, out["outcome"], out["burn_meter"]) == (0, "COMPUTED", "RECORDED")
    out, rc = _ensure(root, world, force=True, now=NOW + dt.timedelta(hours=7),
                      fetch_full=lambda: pytest.fail("a full read for a day that has its row"))
    assert (rc, out["outcome"], out["burn_meter"]) == (0, "COMPUTED", "EXISTS")
    out, rc = _ensure(root, world, force=True, now=NOW + DAY, fetch_full=full)
    assert out["burn_meter"] == "RECORDED"
    rows, problem, read_ok = ip.read_burn(world)
    assert (read_ok, problem) == (True, None)
    assert [(r["date"], r["computed_at"]) for r in rows] == [
        ("2026-10-28", "2026-10-28T12:00:00"), ("2026-10-29", "2026-10-29T12:00:00")]


def test_only_a_measurement_this_box_publishes_writes_a_row(tmp_path, monkeypatch):
    world, root = tmp_path / "world", _root(tmp_path)
    never = lambda: pytest.fail("the meter read the queue")  # noqa: E731
    _put(world, _reading(computed_at=_at(1)))
    out, _rc = _ensure(root, world, fetch_full=never)
    assert out["outcome"] == "REUSED" and "burn_meter" not in out
    out, _rc = _ensure(root, world, dry_run=True, fetch_full=never)
    assert out["outcome"] == "MEASURED" and "burn_meter" not in out
    monkeypatch.setattr(ip, "publish", lambda *a, **k: ("REUSED-PEER", _reading(computed_by="zeta")))
    out, _rc = _ensure(root, world, force=True, fetch_full=never)
    assert out["outcome"] == "REUSED-PEER" and "burn_meter" not in out
    assert not ip.burn_path(world).exists()


def test_the_in_lock_read_refuses_a_day_a_peer_wrote_after_the_local_check(tmp_path, monkeypatch):
    """The local check read before the peer wrote; the allocator's in-lock read is the check
    that counts. Moving the date check out of the builder turns this red."""
    world = tmp_path / "world"
    path = ip.burn_path(world)
    path.parent.mkdir(parents=True)
    peer = ip.burn_row(_published(computed_by="zeta"), _queue(5, 0), [], now=NOW,
                       window_hours=72.0, active=_active)
    path.write_text(json.dumps(peer) + "\n", encoding="utf-8")
    monkeypatch.setattr(ip, "read_burn", lambda w: ([], "no rows yet", True))
    got = ip.record_day(world, _published(), archive=[], now=NOW, window_hours=72.0,
                        active=_active, fetch_full=lambda: _queue(60, 3))
    assert got == "EXISTS"
    assert [json.loads(ln)["computed_by"] for ln in path.read_text(encoding="utf-8").splitlines()] == ["zeta"]


def test_the_in_lock_check_reads_the_store_not_the_local_copy(tmp_path, monkeypatch):
    """Through the REAL own-cloud backend under moto (the seam of test_owncloud_integration.py):
    a peer's row that reached the store after this box's local check, and never reached this
    box's local copy, still stops a second row for the day."""
    pytest.importorskip("moto")
    boto3 = pytest.importorskip("boto3")
    from moto import mock_aws
    from storage_backend import reset_backend_for_tests

    world = tmp_path / "world"
    for d in (world, tmp_path / "meta", tmp_path / "agents"):
        d.mkdir()
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    for name, value in (("AWS_DEFAULT_REGION", "us-east-2"), ("MIND_AWS_ALLOW_DEFAULT_CHAIN", "1"),
                        ("STORAGE_BACKEND", "own-cloud"), ("STORAGE_S3_BUCKET", "test-bucket"),
                        ("STORAGE_DDB_LOCK_TABLE", "test-locks"),
                        ("STORAGE_DDB_SESSIONS_TABLE", "test-sessions"),
                        ("ENVIRONMENT_ID", "test-env"), ("MACHINE_ID", "test-machine"),
                        ("MIND_WORLD", str(world)), ("MIND_META", str(tmp_path / "meta")),
                        ("AGENTS_ROOT", str(tmp_path / "agents"))):
        monkeypatch.setenv(name, value)
    # A box that exports the S3 endpoint override sends this client past moto to the live store,
    # which answers HeadObject 403 (rb-12743): the test owns its environment, not the box.
    monkeypatch.delenv("STORAGE_S3_ENDPOINT_URL", raising=False)
    reset_backend_for_tests()
    try:
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-2")
            s3.create_bucket(Bucket="test-bucket",
                             CreateBucketConfiguration={"LocationConstraint": "us-east-2"})
            ddb = boto3.client("dynamodb", region_name="us-east-2")
            for table, key in (("test-locks", "lock_key"), ("test-sessions", "session_key")):
                ddb.create_table(TableName=table,
                                 KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                                 AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                                 BillingMode="PAY_PER_REQUEST")
            store_key = "test-env/world/readings/burn-meter.jsonl"
            peer = ip.burn_row(_published(computed_by="zeta"), _queue(5, 0), [], now=NOW,
                               window_hours=72.0, active=_active)
            real_read = ip.read_burn

            def local_check_then_peer_lands(w):
                seen = real_read(w)
                s3.put_object(Bucket="test-bucket", Key=store_key,
                              Body=(json.dumps(peer) + "\n").encode("utf-8"))
                return seen

            monkeypatch.setattr(ip, "read_burn", local_check_then_peer_lands)
            got = ip.record_day(world, _published(), archive=[], now=NOW, window_hours=72.0,
                                active=_active, fetch_full=lambda: _queue(60, 3))
            body = s3.get_object(Bucket="test-bucket", Key=store_key)["Body"].read().decode("utf-8")
    finally:
        reset_backend_for_tests()
    assert got == "EXISTS"
    assert [json.loads(ln)["computed_by"] for ln in body.splitlines() if ln.strip()] == ["zeta"]


def test_a_meter_failure_is_reported_and_never_fails_the_tick(tmp_path):
    world = tmp_path / "world"

    def down():
        raise RuntimeError("daemon down")
    out, rc = _ensure(_root(tmp_path), world, fetch_full=down)
    assert (rc, out["outcome"]) == (0, "COMPUTED")
    assert out["burn_meter"] == "ERROR: RuntimeError: daemon down"
    assert _held(world)["computed_by"] == "alpha" and not ip.burn_path(world).exists()


def test_the_report_measures_the_trend_over_the_rows_own_span():
    rows = [_row(T0, 300, 50), _row(T0 + DAY + dt.timedelta(hours=4), 270, 52),
            _row(T0 + 2 * DAY, 240, 56),
            _row(T0 + DAY + dt.timedelta(hours=8), 999, 0)]   # a later second row of day 2: ignored
    rep = ip.burn_report(rows, T0 + 2 * DAY + dt.timedelta(hours=11))
    assert [r["date"] for r in rep["rows"]] == ["2026-10-20", "2026-10-21", "2026-10-22"]
    assert rep["rows"][1]["queued"] == 270, "a day's earliest row stands"
    assert (rep["span_days"], rep["queued_change_per_day"], rep["parked_change_per_day"]) == (2.0, -30.0, 3.0)
    assert (rep["eta_days"], rep["age_hours"], rep["stale"]) == (8.0, 11.0, False)
    assert rep["latest"]["date"] == "2026-10-22"


def test_a_queue_that_does_not_shrink_has_no_eta_and_one_row_has_no_trend():
    now = T0 + 2 * DAY + dt.timedelta(hours=11)
    rep = ip.burn_report([_row(T0, 300, 50), _row(T0 + 2 * DAY, 310, 50)], now)
    assert (rep["queued_change_per_day"], rep["eta_days"]) == (5.0, None)
    rep = ip.burn_report([_row(T0 + 2 * DAY, 310, 50)], now)
    assert rep["latest"]["queued"] == 310
    assert (rep["span_days"], rep["queued_change_per_day"], rep["eta_days"]) == (None, None, None)
    assert ip.burn_report([], now)["latest"] is None


@pytest.mark.parametrize("hours,stale", [(35.9, False), (36.1, True)])
def test_the_newest_row_goes_stale_past_36_hours(hours, stale):
    rep = ip.burn_report([_row(T0, 300, 50)], T0 + dt.timedelta(hours=hours))
    assert rep["stale"] is stale


def test_a_meter_that_stopped_writing_keeps_its_newest_row_but_no_trend():
    rep = ip.burn_report([_row(T0, 300, 50), _row(T0 + 2 * DAY, 240, 56)], T0 + 10 * DAY)
    assert rep["stale"] is True and rep["latest"]["date"] == "2026-10-22"
    assert rep["rows"] == [] and rep["queued_change_per_day"] is None


def test_the_meter_read_tells_a_new_meter_from_a_broken_one(tmp_path):
    assert ip.read_burn(tmp_path) == ([], "no rows yet", True)
    path = ip.burn_path(tmp_path)
    path.parent.mkdir(parents=True)
    good = _row(T0, 300, 50)
    lacking = {k: v for k, v in _row(T0 + DAY, 1, 1).items() if k != "parked"}
    path.write_text("\n".join([json.dumps(good), "{torn", json.dumps(lacking),
                               json.dumps(dict(good, schema=2)), ""]), encoding="utf-8")
    assert ip.read_burn(tmp_path) == ([good], "3 unusable line(s)", False)


def test_the_meter_is_fence_only_class_b():
    """governed-store-write-classes.md, Decision: world/readings/burn-meter.jsonl."""
    assert ip.BURN_RELPATH == ("readings", "burn-meter.jsonl")
    assert cm.merge_handler_for("world/readings/burn-meter.jsonl") is None


def test_report_prints_the_rows_and_the_trend_and_fails_on_a_broken_meter(tmp_path, monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", str(tmp_path))
    now = dt.datetime.now().replace(microsecond=0)
    path = ip.burn_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_row(now - dt.timedelta(hours=26), 300, 50)) + "\n"
                    + json.dumps(_row(now - dt.timedelta(hours=2), 288, 51)) + "\n", encoding="utf-8")
    assert ip.main(["report"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert (len(rep["rows"]), rep["queued_change_per_day"], rep["read_ok"], rep["problem"]) == (
        2, -12.0, True, None)
    with open(path, "a", encoding="utf-8") as f:
        f.write("{torn\n")
    assert ip.main(["report"]) == 2
    assert json.loads(capsys.readouterr().out)["read_ok"] is False


# ---------------------------------------------------------------------------
# 12. Focus-lane relief ()
# ---------------------------------------------------------------------------

RELIEF = {"enabled": True, "lane_floor": 3}
RCFG = ip.parse_config({"pressure": dict(BLOCK, focus_lane_relief=RELIEF)}, EVICTION)
ESCAPE = "WHICH CLOSING-SET OUTCOME THIS UNBLOCKS: g-1-7 outcome 2"


def _lane(aid, pending, completions, **extra):
    """An active aspiration with `pending` ready goals and `completions` done inside the window."""
    lane = _asp(aid, [_g(f"g-{aid}-p{i}", "pending") for i in range(pending)]
                + [_g(f"g-{aid}-c{i}", "completed", at=1 + i) for i in range(completions)])
    lane.update(extra)
    return lane


def _verdicts(live, lanes, cfg=RCFG):
    return ip.focus_verdicts(lanes, live, now=NOW, cfg=cfg, ready=_ready, active=_active,
                             terminal_dt=_terminal)


@pytest.mark.parametrize("block", [None, {}, [1], "true", {"lane_floor": 6},
                                   {"enabled": False, "lane_floor": 6},
                                   {"enabled": "true", "lane_floor": 6},
                                   {"enabled": 1, "lane_floor": 6}])
def test_relief_reads_off_silently_unless_literally_enabled(block, capsys):
    assert ip.parse_relief(block) == {"enabled": False}
    assert capsys.readouterr().err == ""


def test_a_usable_relief_block_parses_and_a_pressure_block_without_one_has_it_off():
    assert ip.parse_relief(RELIEF) == RELIEF
    assert RCFG["focus_lane_relief"] == RELIEF
    assert CFG["focus_lane_relief"] == {"enabled": False}


@pytest.mark.parametrize("floor", [None, 0, -1, True, 2.5, "6"])
def test_an_enabled_relief_with_an_unusable_floor_reads_off_and_says_so(floor, capsys):
    block = {"enabled": True} if floor is None else {"enabled": True, "lane_floor": floor}
    assert ip.parse_relief(block) == {"enabled": False}
    err = capsys.readouterr().err
    assert "[intake-pressure] WARN" in err and "lane_floor" in err and "reads OFF" in err


def test_an_unusable_relief_block_leaves_pressure_itself_on(capsys):
    block = dict(BLOCK, focus_lane_relief={"enabled": True, "lane_floor": 0})
    cfg = ip.parse_config({"pressure": block}, EVICTION)
    assert cfg["enabled"] is True and cfg["focus_lane_relief"] == {"enabled": False}
    assert "lane_floor" in capsys.readouterr().err


def test_relief_does_not_change_what_a_reading_means():
    """A relief edit must not orphan a good reading: it changes what groom does with one."""
    assert ip.meaning(RCFG) == ip.meaning(CFG)


def test_there_are_no_verdicts_while_relief_is_off():
    assert _verdicts([_lane("asp-1", 1, 0)], ["asp-1"], cfg=CFG) == {}


def test_an_open_lane_below_the_floor_is_relieved_whatever_its_rate():
    """Starved: depth is unbounded at a zero rate, and a lane that completes nothing while it
    holds fewer than lane_floor executable goals is not overloaded."""
    v = _verdicts([_lane("asp-1", 2, 0)], ["asp-1"])["asp-1"]
    assert (v["kind"], v["relieved"], v["executable"], v["depth_days"], v["lane_floor"]) == (
        "open", True, 2, None, 3)
    assert "starved: 2 executable goals, under lane_floor 3" in v["why"]


def test_an_open_lane_at_the_floor_is_judged_on_its_depth():
    held = _verdicts([_lane("asp-1", 3, 0)], ["asp-1"])["asp-1"]            # full, nothing done
    assert (held["relieved"], held["depth_days"]) == (False, None)
    shallow = _verdicts([_lane("asp-1", 3, 30)], ["asp-1"])["asp-1"]        # 10 a day
    assert (shallow["relieved"], shallow["depth_days"]) == (True, 0.3)
    assert "0.3 days deep, under 21 days" in shallow["why"]


def test_the_depth_threshold_is_the_worlds_own_and_exclusive():
    at = _verdicts([_lane("asp-1", 21, 3)], ["asp-1"])["asp-1"]             # 1 a day: 21.0 days
    under = _verdicts([_lane("asp-1", 20, 3)], ["asp-1"])["asp-1"]
    assert (at["depth_days"], at["relieved"]) == (21.0, False)
    assert (under["depth_days"], under["relieved"]) == (20.0, True)
    assert "its own queue is deep" in at["why"]


@pytest.mark.parametrize("pending", [488, 489, 490])
def test_a_verdict_and_what_it_says_cannot_disagree_at_the_threshold(pending):
    """The verdict, depth_days and the sentence that lands in a goal's note read ONE number: 489
    ready over 70 completions in 3 days is 20.957 days, published as 21.0, which is not under 21."""
    v = _verdicts([_lane("asp-1", pending, 70)], ["asp-1"])["asp-1"]
    assert v["relieved"] is (v["depth_days"] < 21)
    assert f"{v['depth_days']:.1f} days" in v["why"]


def test_a_lane_is_judged_on_its_own_queue_not_the_worlds():
    live = [_lane("asp-1", 40, 3), _lane("asp-2", 4, 12)]
    got = _verdicts(live, ["asp-1", "asp-2"])
    assert (got["asp-1"]["relieved"], got["asp-2"]["relieved"]) == (False, True)


def test_a_dependency_in_another_lane_still_counts_as_done():
    elsewhere = _asp("asp-9", [_g("g-9-1", "completed", at=1)])
    lane = _asp("asp-1", [_g(f"g-1-{i}", "pending", blocked_by=["g-9-1"]) for i in range(4)])
    assert _verdicts([lane, elsewhere], ["asp-1"])["asp-1"]["executable"] == 4
    assert _verdicts([lane], ["asp-1"])["asp-1"]["executable"] == 0


def test_parked_and_recurring_goals_do_not_fill_a_lane():
    lane = _asp("asp-1", [_g("g-1-1", "pending"), _g("g-1-2", "pending", recurring=True)]
                + [_g(f"g-1-{10 + i}", "candidate") for i in range(20)])
    v = _verdicts([lane], ["asp-1"])["asp-1"]
    assert (v["executable"], v["relieved"]) == (1, True)


def test_only_active_aspirations_of_the_live_read_get_a_verdict():
    live = [_lane("asp-1", 1, 0), _asp("asp-2", [_g("g-2-1", "pending")], status="paused")]
    assert sorted(_verdicts(live, ["asp-1", "asp-2", "asp-404"])) == ["asp-1"]


def test_a_closing_lane_is_relieved_for_its_closing_work_and_is_not_measured():
    live = [_lane("asp-1", 90, 0, closing_set=["g-asp-1-p0", "g-asp-1-p1"])]
    v = _verdicts(live, ["asp-1"])["asp-1"]
    assert (v["kind"], v["relieved"]) == ("closing", True) and "executable" not in v
    assert "closing lane (2 in its frozen set)" in v["why"]


@pytest.mark.parametrize("closing", [None, [], "g-1-1"])
def test_a_lane_without_a_frozen_set_is_open(closing):
    lane = _lane("asp-1", 1, 0)
    if closing is not None:
        lane["closing_set"] = closing
    assert _verdicts([lane], ["asp-1"])["asp-1"]["kind"] == "open"


@pytest.mark.parametrize("goal,expected", [
    ({"id": "g-1-7"}, True),                                                  # a member
    ({"id": "g-1-8"}, False),                                                 # not a member
    ({"id": "g-1-8", "description": f"fixes the thing.\n{ESCAPE}"}, True),    # unblocks a member
    ({"id": "g-1-8", "title": ESCAPE.lower()}, True),                         # the phrase is case-blind, either field
    ({"id": "g-1-8", "description": ESCAPE.replace("g-1-7", "G-1-7")}, True),   # so is the id (the daemon's re.I)
    ({"id": "g-1-8", "description": ESCAPE.replace("g-1-7", "g-1-99")}, False),   # names a non-member
    ({"id": "g-1-8", "description": "WHICH CLOSING-SET OUTCOME THIS UNBLOCKS: g-1-7"}, False),
    ({"id": "g-1-8", "description": "unblocks g-1-7"}, False),
])
def test_closing_work_is_a_member_or_the_work_that_unblocks_one(goal, expected):
    assert ip.closing_work({"closing_set": ["g-1-7"]}, goal) is expected


@pytest.mark.parametrize("closing_set", [None, [], "g-1-7", {"g-1-7": 1}])
def test_a_goal_of_a_lane_with_no_frozen_set_is_never_closing_work(closing_set):
    asp = {} if closing_set is None else {"closing_set": closing_set}
    assert ip.closing_work(asp, {"id": "g-1-7", "description": ESCAPE}) is False


def test_relieves_passes_an_open_lanes_candidates_and_a_closing_lanes_closing_work_only():
    asp, plain = {"closing_set": ["g-1-7"]}, {"id": "g-1-8"}
    assert ip.relieves({"kind": "open", "relieved": True}, {}, plain) is True
    assert ip.relieves({"kind": "open", "relieved": False}, {}, plain) is False
    assert ip.relieves(None, {}, plain) is False
    closing = {"kind": "closing", "relieved": True}
    assert ip.relieves(closing, asp, plain) is False
    assert ip.relieves(closing, asp, {"id": "g-1-7"}) is True
    high = {"id": "g-1-7", "priority": "high"}                    # never capped: nothing to relieve
    assert ip.relieves({"kind": "open", "relieved": True}, {}, high) is False
    assert ip.relieves(closing, asp, high) is False
