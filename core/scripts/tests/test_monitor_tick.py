"""Tests for FW-1b monitor-tick (): monitor-tick.py + monitor-finding-convert.py.

Hermetic -- no live daemon, no real probe scripts. monitor-tick.run_tick exposes
`probe_runner` (canned rc/output) and `on_trip_fn` (recorder) injection seams;
monitor-finding-convert.convert_finding exposes `goals` (fake open-goal corpus) and
`filer` (fake daemon) seams. Proves the design's three mandated cases:
  (a) clean probe files nothing,
  (b) tripped probe files exactly one deduped goal,
  (c) allowlist-empty = inert,
plus the per-probe interval gate and the converter origin_signal dedup.
"""
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("monitor_tick", "monitor-tick.py")
CONV = _load("monitor_finding_convert", "monitor-finding-convert.py")


@pytest.fixture(autouse=True)
def _scratch_deployment(tmp_path_factory, monkeypatch):
    """convert_finding checks a probe's target_asp against the deployment's live aspirations
    (g-374-1157). Point it at a scratch world holding the aspiration these tests name, so no
    test reads (or depends on) the box's real queue."""
    root = tmp_path_factory.mktemp("deployment")
    (root / "world").mkdir()
    (root / "world" / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-115", "title": "t", "status": "active", "goals": []}) + "\n",
        encoding="utf-8")
    for name, value in (("CORE_ROOT", root / "core"), ("WORLD_DIR", root / "world"),
                        ("AGENT_DIR", root / "agent")):
        monkeypatch.setattr(CONV, name, value)


# ---- registry helpers ------------------------------------------------------

def _write_registry(tmp_path, enabled, probes):
    import yaml
    p = tmp_path / "monitor-probes.yaml"
    p.write_text(yaml.safe_dump({"enabled_probes": enabled, "probes": probes}),
                 encoding="utf-8")
    return p


PROBE_P1 = {
    "id": "p1", "script": "core/scripts/does-not-exist.sh", "interval_hours": 24,
    "on_trip": "file_goal", "target_asp": "asp-115",
    "origin_signal_prefix": "monitor-probe",
}


# ---- (c) allowlist-empty = inert -------------------------------------------

def test_empty_allowlist_is_inert(tmp_path):
    reg = _write_registry(tmp_path, enabled=[], probes=[PROBE_P1])
    state = tmp_path / "state.json"
    calls = []
    res = TICK.run_tick(str(reg), str(state),
                        probe_runner=lambda *a: calls.append("ran") or (0, ""),
                        on_trip_fn=lambda *a: calls.append("trip") or {})
    assert res["inert"] is True
    assert calls == []            # no probe ran, no conversion
    assert not state.exists()     # nothing written


# ---- (a) clean probe files nothing -----------------------------------------

def test_clean_probe_files_nothing(tmp_path):
    reg = _write_registry(tmp_path, enabled=["p1"], probes=[PROBE_P1])
    state = tmp_path / "state.json"
    trips = []
    res = TICK.run_tick(str(reg), str(state),
                        probe_runner=lambda script, args: (0, "ok"),
                        on_trip_fn=lambda probe, ev: trips.append((probe, ev)) or {})
    assert res["clean"] == ["p1"]
    assert res["tripped"] == []
    assert res["filed"] == []
    assert trips == []            # converter NEVER called on a clean probe
    # last-run recorded so the interval gate advances.
    st = json.loads(state.read_text(encoding="utf-8"))
    assert st["probes"]["p1"]["last_outcome"] == "clean"
    assert st["probes"]["p1"]["last_run"]


# ---- (b) tripped probe calls the converter exactly once --------------------

def test_tripped_probe_converts_once(tmp_path):
    reg = _write_registry(tmp_path, enabled=["p1"], probes=[PROBE_P1])
    state = tmp_path / "state.json"
    trips = []

    def on_trip(probe, evidence):
        trips.append((probe["id"], evidence))
        return {"filed": True, "goal_id": "g-115-9001", "deduped": False}

    res = TICK.run_tick(str(reg), str(state),
                        probe_runner=lambda script, args: (1, "DRIFT DETECTED: 3 nodes"),
                        on_trip_fn=on_trip)
    assert res["tripped"] == ["p1"]
    assert res["clean"] == []
    assert len(trips) == 1                      # exactly once
    assert trips[0][0] == "p1"
    assert "DRIFT DETECTED" in trips[0][1]      # evidence forwarded
    assert res["filed"] == [{"probe": "p1", "goal_id": "g-115-9001"}]
    st = json.loads(state.read_text(encoding="utf-8"))
    assert st["probes"]["p1"]["last_outcome"] == "tripped"
    assert st["probes"]["p1"]["last_goal_id"] == "g-115-9001"


# ---- per-probe interval gate -----------------------------------------------

def test_interval_gate_skips_not_due(tmp_path):
    reg = _write_registry(tmp_path, enabled=["p1"], probes=[PROBE_P1])
    state = tmp_path / "state.json"
    now = dt.datetime(2026, 6, 22, 12, 0, 0)
    # last run 1h ago, interval 24h -> NOT due.
    state.write_text(json.dumps({"probes": {"p1": {
        "last_run": (now - dt.timedelta(hours=1)).isoformat()}}}), encoding="utf-8")
    ran = []
    res = TICK.run_tick(str(reg), str(state), now=now,
                        probe_runner=lambda *a: ran.append(1) or (0, ""),
                        on_trip_fn=lambda *a: {})
    assert res["skipped_not_due"] == ["p1"]
    assert res["ran"] == []
    assert ran == []


def test_interval_gate_runs_when_due(tmp_path):
    reg = _write_registry(tmp_path, enabled=["p1"], probes=[PROBE_P1])
    state = tmp_path / "state.json"
    now = dt.datetime(2026, 6, 22, 12, 0, 0)
    # last run 25h ago, interval 24h -> due.
    state.write_text(json.dumps({"probes": {"p1": {
        "last_run": (now - dt.timedelta(hours=25)).isoformat()}}}), encoding="utf-8")
    res = TICK.run_tick(str(reg), str(state), now=now,
                        probe_runner=lambda script, args: (0, "ok"),
                        on_trip_fn=lambda *a: {})
    assert res["ran"] == ["p1"]
    assert res["clean"] == ["p1"]


# ---- converter origin_signal dedup -----------------------------------------

def test_converter_files_when_no_open_goal():
    filed = []

    def filer(target_asp, record, source, osig):
        filed.append((target_asp, record["origin_signal"]))
        return "g-115-7777"

    res = CONV.convert_finding(PROBE_P1, "trip evidence", goals=[], filer=filer)
    assert res["filed"] is True
    assert res["deduped"] is False
    assert res["goal_id"] == "g-115-7777"
    assert filed == [("asp-115", "monitor-probe:p1")]


def test_converter_dedups_against_open_goal():
    filed = []
    open_goals = [{"status": "pending", "origin_signal": "monitor-probe:p1",
                   "title": "Investigate: monitor-tick probe p1 tripped"}]
    res = CONV.convert_finding(PROBE_P1, "trip evidence", goals=open_goals,
                               filer=lambda *a: filed.append(1) or "g-x")
    assert res["deduped"] is True
    assert res["filed"] is False
    assert filed == []            # daemon NEVER hit when a matching open goal exists


def test_converter_dedups_on_probe_id_in_text():
    # An open goal that references the probe id (no origin_signal) still suppresses.
    open_goals = [{"status": "in-progress", "origin_signal": "",
                   "description": "looking into the p1 sweep failure"}]
    res = CONV.convert_finding(PROBE_P1, "ev", goals=open_goals, filer=lambda *a: "g")
    assert res["deduped"] is True


def test_converter_dedups_against_completed_goal():
    # : a finding already converted+COMPLETED under this
    # origin_signal must NOT re-file. Before the fix is_duplicate scanned open
    # goals only, so a same-origin_signal COMPLETED goal slipped through and
    # re-filed a duplicate of done work (sibling incident ).
    filed = []
    completed_goals = [{"status": "completed",
                        "origin_signal": "monitor-probe:p1",
                        "title": "Investigate: monitor-tick probe p1 tripped (done)"}]
    res = CONV.convert_finding(PROBE_P1, "trip evidence", goals=[],
                               completed_goals=completed_goals,
                               filer=lambda *a: filed.append(1) or "g-x")
    assert res["deduped"] is True
    assert res["filed"] is False
    assert filed == []            # daemon NEVER hit when a completed twin exists


def test_converter_completed_dedup_is_exact_origin_only():
    # The completed scan is EXACT origin_signal ONLY — a completed goal whose
    # TEXT merely references the probe id but carries a DIFFERENT origin_signal
    # must NOT suppress (fuzzy text/pid stays open-goals-only to keep FPs low).
    # The finding SHOULD still file here.
    filed = []
    completed_goals = [{"status": "completed",
                        "origin_signal": "monitor-probe:other",
                        "description": "old completed work that mentions p1 in prose"}]
    res = CONV.convert_finding(PROBE_P1, "ev", goals=[],
                               completed_goals=completed_goals,
                               filer=lambda *a: filed.append(1) or "g-y")
    assert res["deduped"] is False
    assert res["filed"] is True


def test_converter_record_is_valid(tmp_path):
    res = CONV.convert_finding(PROBE_P1, "evidence text", goals=[], dry_run=True)
    rec = res["record"]
    assert rec["origin_signal"] == "monitor-probe:p1"
    assert rec["participants"] == ["agent"]
    assert rec["category"] == "framework-architecture"
    assert rec["priority"] == "MEDIUM"
    assert "p1" in rec["title"]
    assert "monitor-tick" in rec["tags"]


# ---- integration: tripped -> files ONE deduped goal end-to-end -------------

def test_tripped_files_exactly_one_deduped_goal_end_to_end(tmp_path):
    """Two ticks of a probe that trips every time -> the REAL converter files
    exactly ONE goal (the 2nd tick dedups against the 1st's open goal)."""
    reg = _write_registry(tmp_path, enabled=["p1"], probes=[PROBE_P1])
    state = tmp_path / "state.json"
    filed = []
    corpus = []   # simulates the open-goal queue growing as goals are filed

    def filer(target_asp, record, source, osig):
        gid = "g-115-%d" % (8000 + len(filed))
        filed.append(gid)
        corpus.append({"status": "pending", "origin_signal": osig,
                       "title": record["title"]})
        return gid

    def on_trip(probe, evidence):
        # real converter, with the growing corpus + fake filer injected
        return CONV.convert_finding(probe, evidence, goals=list(corpus), filer=filer)

    base = dt.datetime(2026, 6, 22, 12, 0, 0)
    # tick 1 (due: no prior state) -> trips -> files goal #1
    r1 = TICK.run_tick(str(reg), str(state), now=base,
                       probe_runner=lambda s, a: (1, "trip"), on_trip_fn=on_trip)
    # tick 2, 25h later (due again) -> trips -> dedup (open goal carries origin_signal)
    r2 = TICK.run_tick(str(reg), str(state), now=base + dt.timedelta(hours=25),
                       probe_runner=lambda s, a: (1, "trip"), on_trip_fn=on_trip)

    assert len(r1["filed"]) == 1
    assert r2["filed"] == [] and r2["deduped"] == ["p1"]
    assert filed == ["g-115-8000"]       # exactly ONE goal across both trips


# ---- E1: external-path resolution (world/ meta/ -> external dirs) ----------

def test_resolve_script_path_world_meta_external(tmp_path):
    pr = tmp_path / "proj"
    wd = tmp_path / "external-world"
    md = tmp_path / "external-meta"
    # world/ resolves under WORLD_DIR, NOT project_root/world
    assert TICK._resolve_script_path("world/scripts/x.sh", pr, wd, md) == wd / "scripts/x.sh"
    # meta/ resolves under META_DIR
    assert TICK._resolve_script_path("meta/probe.py", pr, wd, md) == md / "probe.py"
    # core/ (and every other relative path) resolves under project_root, unchanged
    assert TICK._resolve_script_path("core/scripts/y.sh", pr, wd, md) == pr / "core/scripts/y.sh"
    # an absolute path is returned as-is
    ab = tmp_path / "abs.sh"
    assert TICK._resolve_script_path(str(ab), pr, wd, md) == ab
    # FAIL-OPEN: world/ with no configured WORLD_DIR falls back to project_root
    assert TICK._resolve_script_path("world/z.sh", pr, None, None) == pr / "world/z.sh"
    # bare "world"/"meta" (no sub-path) is NOT treated as an external prefix
    assert TICK._resolve_script_path("world", pr, wd, md) == pr / "world"


def test_run_tick_uses_external_world_path(tmp_path):
    """run_tick threads world_dir/meta_dir into resolution: a world/ probe script
    is handed to the runner as an EXTERNAL path, not project_root/world."""
    probe = {**PROBE_P1, "id": "wp", "script": "world/scripts/probe-x.sh"}
    reg = _write_registry(tmp_path, enabled=["wp"], probes=[probe])
    state = tmp_path / "state.json"
    proj = tmp_path / "proj"
    ext_world = tmp_path / "ext-world"
    seen = {}

    # Monkeypatch the module's _paths import target by seeding WORLD_DIR/META_DIR
    # through a fake _paths module in sys.modules for the duration of the tick.
    import sys, types
    fake = types.ModuleType("_paths")
    fake.WORLD_DIR = str(ext_world)
    fake.META_DIR = str(tmp_path / "ext-meta")
    old = sys.modules.get("_paths")
    sys.modules["_paths"] = fake
    try:
        def runner(script_abs, args):
            seen["script"] = str(script_abs)
            return (0, "ok")
        TICK.run_tick(str(reg), str(state), project_root=proj,
                      probe_runner=runner, on_trip_fn=lambda *a: {})
    finally:
        if old is not None:
            sys.modules["_paths"] = old
        else:
            sys.modules.pop("_paths", None)

    # The runner received the EXTERNAL world path, never project_root/world.
    assert seen["script"] == str(ext_world / "scripts/probe-x.sh")
    assert "proj/world" not in seen["script"]


# ---- E2: declarative exit-contract (clean_exit_codes, timeout_is_trip) ------

def test_clean_exit_codes_custom(tmp_path):
    """A probe declaring clean_exit_codes:[0,2] treats rc=2 as clean, not a trip."""
    probe = {**PROBE_P1, "id": "p2", "clean_exit_codes": [0, 2]}
    reg = _write_registry(tmp_path, enabled=["p2"], probes=[probe])
    state = tmp_path / "state.json"
    trips = []
    res = TICK.run_tick(str(reg), str(state),
                        probe_runner=lambda s, a: (2, "exit 2 but declared clean"),
                        on_trip_fn=lambda p, e: trips.append(1) or {})
    assert res["clean"] == ["p2"]
    assert res["tripped"] == []
    assert trips == []          # converter never called
    st = json.loads(state.read_text(encoding="utf-8"))
    assert st["probes"]["p2"]["last_outcome"] == "clean"


def test_non_clean_code_still_trips(tmp_path):
    """With clean_exit_codes:[0,2], an rc NOT in the set (3) still trips."""
    probe = {**PROBE_P1, "id": "p2", "clean_exit_codes": [0, 2]}
    reg = _write_registry(tmp_path, enabled=["p2"], probes=[probe])
    state = tmp_path / "state.json"
    trips = []
    res = TICK.run_tick(str(reg), str(state),
                        probe_runner=lambda s, a: (3, "genuine fail"),
                        on_trip_fn=lambda p, e: trips.append(1) or {"filed": True, "goal_id": "g-1"})
    assert res["tripped"] == ["p2"]
    assert len(trips) == 1


def test_timeout_is_logged_error_not_trip(tmp_path):
    """Default (timeout_is_trip=false): rc=124 timeout is a logged error, NO goal."""
    reg = _write_registry(tmp_path, enabled=["p1"], probes=[PROBE_P1])
    state = tmp_path / "state.json"
    trips = []
    res = TICK.run_tick(str(reg), str(state),
                        probe_runner=lambda s, a: (124, "probe timed out after 60s"),
                        on_trip_fn=lambda p, e: trips.append(1) or {})
    assert res["tripped"] == []
    assert res["filed"] == []
    assert trips == []          # converter NEVER called on a timeout
    assert any("timed out" in (e.get("error", "")) for e in res["errors"])
    st = json.loads(state.read_text(encoding="utf-8"))
    assert st["probes"]["p1"]["last_outcome"] == "timeout"
    assert st["probes"]["p1"]["last_run"]        # interval gate still advances


def test_timeout_is_trip_when_configured(tmp_path):
    """timeout_is_trip:true -> rc=124 falls through to a normal trip."""
    probe = {**PROBE_P1, "id": "p3", "timeout_is_trip": True}
    reg = _write_registry(tmp_path, enabled=["p3"], probes=[probe])
    state = tmp_path / "state.json"
    trips = []
    res = TICK.run_tick(str(reg), str(state),
                        probe_runner=lambda s, a: (124, "timed out"),
                        on_trip_fn=lambda p, e: trips.append(1) or {"filed": True, "goal_id": "g-9"})
    assert res["tripped"] == ["p3"]
    assert len(trips) == 1
    assert res["filed"] == [{"probe": "p3", "goal_id": "g-9"}]


# ---- E4: probe-error outcome + detector-dark goal (guard-6347) ---------------
#
# A probe that lists its PROBE-ERROR code in clean_exit_codes (so a transport fault
# never files "the watched thing is broken") used to record that code as "clean":
# a detector that exits its probe-error code on EVERY tick read as healthy forever.
# `error_exit_codes` splits it out, and N such ticks in a row file ONE detector-dark
# goal. Rationale: core/config/rationale/monitor-tick-probe-error.md

PROBE_E4 = {**PROBE_P1, "id": "widget-probe", "clean_exit_codes": [0, 3], "error_exit_codes": [3]}
_E4_BASE = dt.datetime(2026, 10, 1, 12, 0, 0)


def _tick(reg, state, i, rc, on_trip=None):
    """Tick number `i`, 25h after the one before it (interval 24h, so always due),
    whose probe exits `rc`."""
    return TICK.run_tick(str(reg), str(state), now=_E4_BASE + dt.timedelta(hours=25 * i),
                         probe_runner=lambda s, a: (rc, "probe output rc=%s" % rc),
                         on_trip_fn=on_trip or (lambda p, e: {}))


def _ticks(tmp_path, probe, rcs, on_trip=None):
    reg = _write_registry(tmp_path, enabled=[probe["id"]], probes=[probe])
    state = tmp_path / "state.json"
    return [_tick(reg, state, i, rc, on_trip) for i, rc in enumerate(rcs)], state


def _entry(state, pid):
    return json.loads(state.read_text(encoding="utf-8"))["probes"][pid]


def _daemon():
    """A fake daemon and the open-goal corpus it grows, so the REAL converter dedups
    against what was already filed. Returns (filed, corpus, on_trip)."""
    filed, corpus = [], []

    def filer(target_asp, record, source, osig):
        filed.append((target_asp, record))
        corpus.append({"status": "pending", "origin_signal": osig, "title": record["title"],
                       "description": record["description"]})
        return "g-115-%d" % (9100 + len(filed) - 1)

    def on_trip(probe, evidence):
        return CONV.convert_finding(probe, evidence, goals=list(corpus), filer=filer)
    return filed, corpus, on_trip


def test_error_exit_code_is_recorded_as_probe_error_not_clean(tmp_path):
    trips = []
    (res,), state = _ticks(tmp_path, PROBE_E4, [3], on_trip=lambda p, e: trips.append(p) or {})
    assert res["probe_errors"] == ["widget-probe"] and res["clean"] == [] and res["tripped"] == []
    assert trips == []                                   # never a trip
    st = _entry(state, "widget-probe")
    assert st["last_outcome"] == "probe_error"
    assert st["consecutive_probe_errors"] == 1 and st["probe_error_since"] == st["last_run"]
    assert "last_measured_at" not in st                  # never measured: absent, not a made-up time


def test_error_exit_code_need_not_also_be_clean_listed(tmp_path):
    probe = {**PROBE_E4, "clean_exit_codes": [0]}
    (res,), state = _ticks(tmp_path, probe, [3])
    assert res["probe_errors"] == ["widget-probe"] and res["tripped"] == []
    # control: the same rc without the field is a trip, as it always was
    ctl = {k: v for k, v in probe.items() if k != "error_exit_codes"}
    (tmp_path / "ctl").mkdir()
    (res2,), _ = _ticks(tmp_path / "ctl", {**ctl, "clean_exit_codes": [0]}, [3])
    assert res2["tripped"] == ["widget-probe"] and "probe_errors" not in res2


def test_rc0_is_never_a_probe_error(tmp_path):
    probe = {**PROBE_E4, "error_exit_codes": [0, 3]}
    (res,), state = _ticks(tmp_path, probe, [0])
    assert res["clean"] == ["widget-probe"] and "probe_errors" not in res
    assert _entry(state, "widget-probe")["last_outcome"] == "clean"


def test_n_consecutive_probe_errors_file_exactly_one_dark_goal(tmp_path):
    """The positive control: a fake probe that always exits its probe-error code."""
    filed, corpus, on_trip = _daemon()
    calls = []
    probe = {**PROBE_E4, "priority": "HIGH", "category": "ops", "script": "world/scripts/probe-x.sh"}
    n = TICK.PROBE_ERROR_STREAK
    assert n == 3                                        # the registry docs and the live row's comment say three
    results, state = _ticks(tmp_path, probe, [3] * (n + 3),
                            on_trip=lambda p, e: calls.append(p["id"]) or on_trip(p, e))
    assert [bool(r["filed"]) for r in results] == [False] * (n - 1) + [True] + [False] * 3
    assert results[n - 1]["filed"] == [{"probe": "widget-probe", "goal_id": "g-115-9100", "kind": "detector-dark"}]
    assert len(filed) == 1 and len(calls) == 1           # ONE goal, and no re-attempt on the later dark ticks
    target_asp, rec = filed[0]
    assert target_asp == "asp-115" and rec["priority"] == "HIGH" and rec["category"] == "ops"
    assert rec["title"].startswith("Investigate: detector dark - probe widget-probe") and str(n) in rec["title"]
    # named for the streak's FIRST tick (the first run, 2026-10-01T12:00:00), not the tick that filed it
    assert rec["origin_signal"] == "investigate:widget-probe-detector-dark-20261001T120000"
    assert rec["origin_signal"] != "monitor-probe:widget-probe"    # distinguishable from the probe's own trip signal
    desc = rec["description"]
    assert "TRIPPED" not in desc and "it is dark, not clean" in desc
    assert "Last measured verdict: none recorded" in desc and "probe output rc=3" in desc
    assert "world/scripts/probe-x.sh" in desc
    st = _entry(state, "widget-probe")
    assert st["consecutive_probe_errors"] == n + 3 and st["dark_filed_at"]
    assert st["probe_error_since"] == "2026-10-01T12:00:00"    # the start does not move while the streak runs


def test_the_dark_goal_signal_is_one_the_origin_signal_gate_keeps(tmp_path):
    """The gate re-derives an unsanctioned signal from the TITLE, which reads the same for every streak, so
    the store would not carry the streak's start. A stub filer that captures the supplied signal cannot see it."""
    import sys
    sys.path.insert(0, str(SCRIPTS))
    from gates import origin_signal as gate
    filed, corpus, on_trip = _daemon()
    _ticks(tmp_path, PROBE_E4, [3] * TICK.PROBE_ERROR_STREAK, on_trip=on_trip)
    assert gate.is_valid(filed[0][1]["origin_signal"])   # kept as supplied, not re-derived from the title
    assert not gate.is_valid(CONV.origin_signal_for(PROBE_E4)), (
        "the registry's own prefix is now sanctioned: dark[\"origin_signal_prefix\"] in monitor-tick.py can go")


def test_below_the_streak_nothing_is_filed(tmp_path):
    calls = []
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_E4, [3] * (n - 1), on_trip=lambda p, e: calls.append(1) or {})
    assert calls == [] and all(not r["filed"] for r in results)
    assert _entry(state, "widget-probe")["consecutive_probe_errors"] == n - 1


def test_a_measured_verdict_ends_the_streak(tmp_path):
    calls = []
    n = TICK.PROBE_ERROR_STREAK
    rcs = [3] * (n - 1) + [0] + [3] * (n - 1)            # N-1 errors, a clean run, N-1 errors: never N in a row
    _, state = _ticks(tmp_path, PROBE_E4, rcs, on_trip=lambda p, e: calls.append(1) or {})
    assert calls == []
    st = _entry(state, "widget-probe")
    assert st["consecutive_probe_errors"] == n - 1
    assert st["last_measured_at"] < st["probe_error_since"]   # the second streak began after the measurement


def test_a_trip_is_a_measured_verdict_too(tmp_path):
    trips = []
    n = TICK.PROBE_ERROR_STREAK
    rcs = [3] * (n - 1) + [1] + [3] * (n - 1)
    _, state = _ticks(tmp_path, PROBE_E4, rcs,
                      on_trip=lambda p, e: trips.append(p["id"]) or {"filed": True, "goal_id": "g-1"})
    assert trips == ["widget-probe"]                                # the trip, and no detector-dark goal
    assert _entry(state, "widget-probe")["consecutive_probe_errors"] == n - 1


def test_the_streak_restarts_after_a_measurement_and_names_it(tmp_path):
    filed, corpus, on_trip = _daemon()
    n = TICK.PROBE_ERROR_STREAK
    rcs = [3] * (n - 1) + [0] + [3] * n
    _, state = _ticks(tmp_path, PROBE_E4, rcs, on_trip=on_trip)
    assert len(filed) == 1
    st = _entry(state, "widget-probe")
    desc = filed[0][1]["description"]
    assert "Last measured verdict: %s" % st["last_measured_at"] in desc
    assert st["probe_error_since"].replace("-", "").replace(":", "") in filed[0][1]["origin_signal"]


def test_a_timeout_or_launch_error_neither_extends_nor_resets_the_streak(tmp_path):
    filed, corpus, on_trip = _daemon()
    n = TICK.PROBE_ERROR_STREAK
    rcs = [3] * (n - 1) + [124, None] + [3]              # a timeout and a launch error (rc None) are not measurements
    results, state = _ticks(tmp_path, PROBE_E4, rcs, on_trip=on_trip)
    assert [bool(r["filed"]) for r in results] == [False] * (len(rcs) - 1) + [True]   # not counted early, not reset
    assert len(filed) == 1
    assert _entry(state, "widget-probe")["consecutive_probe_errors"] == n


def test_a_later_dark_episode_files_its_own_goal_after_the_first_was_completed(tmp_path):
    """guard-3419 / rb-5101: a dedup key stable across episodes makes the FIRST goal the last.
    Open goal swallows the next episode; a completed twin swallows it for ever."""
    filed, corpus, _ = _daemon()
    done = []

    def filer(target_asp, record, source, osig):
        filed.append((target_asp, record))
        corpus.append({"status": "pending", "origin_signal": osig, "title": record["title"],
                       "description": record["description"]})
        return "g-115-%d" % (9200 + len(filed))

    def on_trip(probe, evidence):
        return CONV.convert_finding(probe, evidence, goals=list(corpus), completed_goals=list(done),
                                    filer=filer)

    n = TICK.PROBE_ERROR_STREAK
    reg = _write_registry(tmp_path, enabled=["widget-probe"], probes=[PROBE_E4])
    state = tmp_path / "state.json"
    for i, rc in enumerate([3] * n + [0]):               # episode 1, then a measured verdict
        _tick(reg, state, i, rc, on_trip)
    assert len(filed) == 1
    done.extend(dict(g, status="completed") for g in corpus)   # the first goal is worked and closed
    corpus.clear()
    for i, rc in enumerate([3] * n, start=n + 1):        # episode 2
        _tick(reg, state, i, rc, on_trip)
    assert len(filed) == 2                                # a second goal, not swallowed by the completed twin
    assert filed[0][1]["origin_signal"] != filed[1][1]["origin_signal"]


def test_an_open_goal_that_merely_names_the_probe_does_not_suppress_the_dark_goal(tmp_path):
    corpus = [{"status": "pending", "origin_signal": "unblock:something-else",
               "title": "Idea: look at probe widget-probe", "description": "widget-probe came up while reading the registry"}]
    # control: this corpus DOES suppress a trip of the probe (the converter's fuzzy probe-id check)
    assert CONV.convert_finding(PROBE_E4, "ev", goals=corpus, filer=lambda *a: "g")["deduped"] is True
    filed = []

    def on_trip(probe, evidence):
        return CONV.convert_finding(probe, evidence, goals=list(corpus),
                                    filer=lambda *a: filed.append(a[1]) or "g-115-9300")
    results, _ = _ticks(tmp_path, PROBE_E4, [3] * TICK.PROBE_ERROR_STREAK, on_trip=on_trip)
    assert len(filed) == 1 and results[-1]["filed"] and results[-1]["deduped"] == []


def test_a_dark_goal_that_cannot_be_filed_is_a_visible_error_and_is_retried(tmp_path):
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_E4, [3] * (n + 1),
                            on_trip=lambda p, e: {"filed": False, "deduped": False, "error": "daemon down"})
    for r in results[n - 1:]:                             # the Nth tick and the retry after it
        assert any("detector-dark goal not filed: daemon down" in e["error"] for e in r["errors"])
    assert "dark_filed_at" not in _entry(state, "widget-probe")     # not marked filed, so the next tick tries again


def test_a_malformed_error_exit_codes_is_a_visible_error_and_changes_nothing(tmp_path):
    for i, bad in enumerate(["3", 3, ["x"]]):
        sub = tmp_path / ("bad%d" % i)
        sub.mkdir()
        (res,), state = _ticks(sub, {**PROBE_E4, "error_exit_codes": bad}, [3])
        assert res["clean"] == ["widget-probe"] and "probe_errors" not in res    # rc 3 keeps its old meaning
        assert any("error_exit_codes" in e["error"] for e in res["errors"])
        assert _entry(state, "widget-probe")["last_outcome"] == "clean"


def test_probes_without_error_exit_codes_keep_their_state_and_result_shape(tmp_path):
    """The contract the field must not disturb (byte-identical for a probe that declares none)."""
    plain = {**PROBE_P1, "id": "plain", "clean_exit_codes": [0, 3]}
    reg = _write_registry(tmp_path, enabled=["plain"], probes=[plain])
    state = tmp_path / "state.json"
    keys = {"inert", "due", "ran", "clean", "tripped", "filed", "deduped", "skipped_not_due", "errors"}
    expect = [(0, "clean", {"last_run", "last_outcome"}), (3, "clean", {"last_run", "last_outcome"}),
              (1, "tripped", {"last_run", "last_outcome", "last_goal_id"}),
              (124, "timeout", {"last_run", "last_outcome"})]
    for i, (rc, outcome, entry_keys) in enumerate(expect):
        res = _tick(reg, state, i, rc, lambda p, e: {"filed": True, "goal_id": "g-1"})
        assert set(res) == keys
        st = _entry(state, "plain")
        assert st["last_outcome"] == outcome and set(st) == entry_keys


def test_a_dark_goal_whose_filing_raises_is_a_visible_error_and_is_retried(tmp_path):
    def boom(probe, evidence):
        raise RuntimeError("daemon exploded")
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_E4, [3] * n, on_trip=boom)
    assert any("detector-dark goal not filed: daemon exploded" in e["error"] for e in results[-1]["errors"])
    assert "dark_filed_at" not in _entry(state, "widget-probe")


def test_a_deduped_dark_goal_is_not_attempted_again(tmp_path):
    calls = []
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_E4, [3] * (n + 2),
                            on_trip=lambda p, e: calls.append(1) or {"filed": False, "deduped": True})
    assert len(calls) == 1 and results[n - 1]["deduped"] == ["widget-probe"] and not results[n - 1]["filed"]
    assert all(r["deduped"] == [] for r in results[n:])
    assert _entry(state, "widget-probe")["dark_filed_at"]


def test_a_corrupt_streak_counter_in_the_state_file_restarts_the_count_not_the_tick(tmp_path):
    reg = _write_registry(tmp_path, enabled=["widget-probe"], probes=[PROBE_E4])
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"probes": {"widget-probe": {
        "last_run": "2026-09-01T00:00:00", "last_outcome": "probe_error",
        "consecutive_probe_errors": "two", "probe_error_since": "2026-09-01T00:00:00"}}}), encoding="utf-8")
    res = _tick(reg, state, 0, 3)
    assert res["probe_errors"] == ["widget-probe"]
    assert _entry(state, "widget-probe")["consecutive_probe_errors"] == 1


def test_the_dark_goal_carries_a_bounded_slice_of_the_probe_output(tmp_path):
    reg = _write_registry(tmp_path, enabled=["widget-probe"], probes=[PROBE_E4])
    state = tmp_path / "state.json"
    seen = []
    for i in range(TICK.PROBE_ERROR_STREAK):
        TICK.run_tick(str(reg), str(state), now=_E4_BASE + dt.timedelta(hours=25 * i),
                      probe_runner=lambda s, a: (3, "x" * 5000),
                      on_trip_fn=lambda p, e: seen.append(p["record_description"]) or {"filed": True, "goal_id": "g-1"})
    assert len(seen) == 1
    assert "x" * 1500 in seen[0] and "x" * 1501 not in seen[0]


def test_the_converter_description_override_replaces_only_the_trip_text():
    base = {"id": "widget-probe", "script": "s.sh", "target_asp": "asp-115", "origin_signal_prefix": "monitor-probe"}
    plain = CONV.build_record(base, "ev")
    custom = CONV.build_record({**base, "record_description": "custom text"}, "ev")
    assert "TRIPPED" in plain["description"]
    assert custom["description"] == "custom text"
    assert {k: v for k, v in custom.items() if k != "description"} == {k: v for k, v in plain.items() if k != "description"}


def test_a_real_probe_that_always_exits_its_error_code_goes_dark(tmp_path):
    """End to end through the real subprocess runner: the exit code, not a stub, is what is read."""
    script = tmp_path / "always-3.sh"
    script.write_text("echo 'cannot read the store'\nexit 3\n", encoding="utf-8")
    probe = {**PROBE_E4, "script": str(script)}
    reg = _write_registry(tmp_path, enabled=["widget-probe"], probes=[probe])
    state = tmp_path / "state.json"
    calls = []
    for i in range(TICK.PROBE_ERROR_STREAK):
        TICK.run_tick(str(reg), str(state), now=_E4_BASE + dt.timedelta(hours=25 * i),
                      project_root=tmp_path,
                      on_trip_fn=lambda p, e: calls.append((p["id"], e)) or {"filed": True, "goal_id": "g-1"})
    assert len(calls) == 1 and calls[0][0].startswith("widget-probe-detector-dark-")
    assert "cannot read the store" in calls[0][1]


# ---- E3: subprocess-env parity (real _subprocess_runner) -------------------

def test_subprocess_runner_env_and_cwd(tmp_path, monkeypatch):
    """The REAL runner sets cwd=project_root and guarantees MIND_AGENT in env,
    so a probe sees the same identity + working dir as the loop's Bash path."""
    probe = tmp_path / "echo-env.sh"
    probe.write_text("#!/usr/bin/env bash\necho \"AGENT=$MIND_AGENT\"\npwd -P\nexit 0\n",
                     encoding="utf-8")
    probe.chmod(0o755)
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("MIND_AGENT", "alpha")
    rc, out = TICK._subprocess_runner(str(probe), [], project_root=proj)
    assert rc == 0
    assert "AGENT=alpha" in out
    # ran with cwd=project_root. Compared on the notation-independent TAIL:
    # MSYS bash's `pwd -P` prints the mounted form (/tmp/pytest-of-.../proj)
    # for the very path Python reports as C:\Users\...\Temp\pytest-of-.../proj
    # — same directory, two notations, so a raw substring test can never match
    # on win32. The tmp-unique dir name still proves the cwd ().
    tail = "/".join(Path(os.path.realpath(str(proj))).parts[-2:])
    assert tail in out.replace("\\", "/")


def test_probe_env_fills_agent_when_absent(tmp_path, monkeypatch):
    """_probe_env guarantees MIND_AGENT even when the ambient env lacks it
    (cron / bare-CLI parity) -- resolved from _paths.AGENT_NAME."""
    monkeypatch.delenv("MIND_AGENT", raising=False)
    import sys, types
    fake = types.ModuleType("_paths")
    fake.AGENT_NAME = "zeta"
    old = sys.modules.get("_paths")
    sys.modules["_paths"] = fake
    try:
        env = TICK._probe_env()
    finally:
        if old is not None:
            sys.modules["_paths"] = old
        else:
            sys.modules.pop("_paths", None)
    assert env.get("MIND_AGENT") == "zeta"


def test_subprocess_runner_timeout_returns_124(tmp_path):
    """A probe that exceeds its timeout returns the rc=124 sentinel + message."""
    probe = tmp_path / "hang.sh"
    probe.write_text("#!/usr/bin/env bash\nsleep 5\n", encoding="utf-8")
    probe.chmod(0o755)
    rc, out = TICK._subprocess_runner(str(probe), [], timeout=1)
    assert rc == 124
    assert "timed out" in out


def test_subprocess_runner_missing_script_not_clean(tmp_path):
    """A missing probe script is never classified clean. (`bash missing.sh`
    exits 127; a true launch exception returns None -- both are non-zero, so
    neither is silently swallowed as a clean pass.)"""
    rc, out = TICK._subprocess_runner(str(tmp_path / "nonexistent.sh"), [],
                                      project_root=tmp_path)
    assert rc != 0


# ---- : a probe script this deployment lacks is NOT a trip ----------

def test_subprocess_runner_missing_script_is_a_launch_failure_not_a_trip(tmp_path):
    """`bash missing.sh` launches fine and exits 127, which run_tick classifies as a
    TRIP -- so a deployment without the script filed an Unblock for a detector it
    never had. The runner reports rc=None (launch failure) for a path that is absent,
    the same outcome the launch-exception branch already documents."""
    missing = tmp_path / "scripts" / "absent-probe.sh"
    rc, out = TICK._subprocess_runner(str(missing), [], project_root=tmp_path)
    assert rc is None
    assert "script not found" in out and str(missing) in out


def _one_probe_registry(tmp_path, script):
    return _write_registry(tmp_path, enabled=["example-probe"], probes=[{
        "id": "example-probe", "script": str(script), "interval_hours": 1,
        "on_trip": "file_goal", "target_asp": "asp-900",
        "origin_signal_prefix": "monitor-probe",
    }])


def test_run_tick_absent_probe_script_files_nothing_and_a_real_trip_still_files(tmp_path):
    """Through run_tick with the REAL runner. Arm A: the registry names a script the
    deployment lacks -> launch_error, nothing converted, no filing attempt at the
    registry's target aspiration. Arm B (positive control): the same registry with
    the script present and exiting 1 -> tripped and converted, so arm A's silence is
    the guard and not a dead tick."""
    seen = []

    def recorder(probe, evidence):
        seen.append((probe.get("target_asp"), evidence))
        return {"filed": False}

    script = tmp_path / "scripts" / "example-probe.sh"

    # Arm A -- script absent.
    reg = _one_probe_registry(tmp_path, script)
    state_a = tmp_path / "state-a.json"
    res = TICK.run_tick(str(reg), str(state_a), project_root=str(tmp_path),
                        on_trip_fn=recorder)
    assert res["tripped"] == [] and seen == []
    assert any("script not found" in e["error"] for e in res["errors"])
    assert json.loads(state_a.read_text())["probes"]["example-probe"]["last_outcome"] == "launch_error"

    # Arm B -- script present, trips.
    script.parent.mkdir()
    script.write_text("#!/usr/bin/env bash\necho receipt missing\nexit 1\n", encoding="utf-8")
    state_b = tmp_path / "state-b.json"
    res = TICK.run_tick(str(reg), str(state_b), project_root=str(tmp_path),
                        on_trip_fn=recorder)
    assert res["tripped"] == ["example-probe"]
    assert seen == [("asp-900", "receipt missing")]


# ---- launch-error streak: a probe that cannot launch goes dark () ----

PROBE_L = {**PROBE_P1, "id": "launch-probe", "script": "world/scripts/probe-absent.sh", "priority": "HIGH",
           "category": "ops"}
_LAUNCH_KEYS = {"consecutive_launch_errors", "launch_error_since", "launch_dark_filed_at"}


def test_n_consecutive_launch_errors_file_exactly_one_dark_goal(tmp_path):
    """The positive control: a probe whose runner always reports a launch failure (rc None)."""
    filed, corpus, on_trip = _daemon()
    calls = []
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_L, [None] * (n + 3),
                            on_trip=lambda p, e: calls.append(p["id"]) or on_trip(p, e))
    assert [bool(r["filed"]) for r in results] == [False] * (n - 1) + [True] + [False] * 3
    assert results[n - 1]["filed"] == [{"probe": "launch-probe", "goal_id": "g-115-9100", "kind": "detector-dark"}]
    assert len(filed) == 1 and len(calls) == 1           # ONE goal, and no re-attempt on the later dark runs
    target_asp, rec = filed[0]
    assert target_asp == "asp-115" and rec["priority"] == "HIGH" and rec["category"] == "ops"
    assert rec["title"] == "Investigate: detector dark - probe launch-probe could not launch on %d consecutive due runs" % n
    assert rec["origin_signal"] == "investigate:launch-probe-launch-dark-20261001T120000"   # the streak's first run
    desc = rec["description"]
    assert "it is dark, not clean" in desc and "TRIPPED" not in desc
    assert "world/scripts/probe-absent.sh" in desc and "probe output rc=None" in desc
    st = _entry(state, "launch-probe")
    assert st["last_outcome"] == "launch_error" and st["consecutive_launch_errors"] == n + 3
    assert st["launch_error_since"] == "2026-10-01T12:00:00" and st["launch_dark_filed_at"]


def test_below_the_launch_streak_nothing_is_filed(tmp_path):
    calls = []
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_L, [None] * (n - 1), on_trip=lambda p, e: calls.append(1) or {})
    assert calls == [] and all(not r["filed"] for r in results)
    assert _entry(state, "launch-probe")["consecutive_launch_errors"] == n - 1


def test_a_run_that_launches_ends_the_launch_streak(tmp_path):
    """A clean run, a trip, a probe-error and a timeout each prove the script can start."""
    n = TICK.PROBE_ERROR_STREAK
    for i, rc in enumerate([0, 1, 3, 124]):
        sub = tmp_path / ("end%d" % i)
        sub.mkdir()
        calls = []
        probe = {**PROBE_L, "error_exit_codes": [3]}
        rcs = [None] * (n - 1) + [rc] + [None] * (n - 1)       # never N launch errors in a row
        _, state = _ticks(sub, probe, rcs, on_trip=lambda p, e: calls.append(p["id"]) or {})
        assert "launch-probe-launch-dark" not in " ".join(calls), "rc %s did not end the streak" % rc
        assert _entry(state, "launch-probe")["consecutive_launch_errors"] == n - 1


def test_the_launch_streak_keys_exist_only_while_it_runs(tmp_path):
    reg = _write_registry(tmp_path, enabled=["launch-probe"], probes=[PROBE_L])
    state = tmp_path / "state.json"
    _tick(reg, state, 0, None)
    assert _LAUNCH_KEYS - {"launch_dark_filed_at"} <= set(_entry(state, "launch-probe"))
    _tick(reg, state, 1, 0)                                   # the script launched and exited clean
    assert set(_entry(state, "launch-probe")) == {"last_run", "last_outcome"}


def test_the_streak_restarts_after_a_launch_and_names_its_own_start(tmp_path):
    filed, corpus, on_trip = _daemon()
    n = TICK.PROBE_ERROR_STREAK
    rcs = [None] * (n - 1) + [0] + [None] * n
    _, state = _ticks(tmp_path, PROBE_L, rcs, on_trip=on_trip)
    assert len(filed) == 1
    start = _entry(state, "launch-probe")["launch_error_since"]
    assert start == (_E4_BASE + dt.timedelta(hours=25 * n)).isoformat()    # the run after the clean one
    assert start.replace("-", "").replace(":", "") in filed[0][1]["origin_signal"]


def test_a_launch_dark_goal_lands_when_the_probes_target_asp_is_absent(tmp_path):
    """ through the real converter: asp-900 is not in the scratch deployment."""
    filed, corpus, on_trip = _daemon()
    probe = {**PROBE_L, "target_asp": "asp-900"}
    results, _ = _ticks(tmp_path, probe, [None] * TICK.PROBE_ERROR_STREAK, on_trip=on_trip)
    assert len(filed) == 1 and filed[0][0] == "asp-115"      # this world's live aspiration, not the absent one
    assert results[-1]["filed"] and not any("not filed" in e["error"] for e in results[-1]["errors"])


def test_a_launch_dark_goal_that_cannot_be_filed_is_a_visible_error_and_is_retried(tmp_path):
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_L, [None] * (n + 1),
                            on_trip=lambda p, e: {"filed": False, "deduped": False, "error": "daemon down"})
    for r in results[n - 1:]:
        assert any("launch-dark goal not filed: daemon down" in e["error"] for e in r["errors"])
    assert "launch_dark_filed_at" not in _entry(state, "launch-probe")


def test_a_deduped_launch_dark_goal_is_not_attempted_again(tmp_path):
    calls = []
    n = TICK.PROBE_ERROR_STREAK
    results, state = _ticks(tmp_path, PROBE_L, [None] * (n + 2),
                            on_trip=lambda p, e: calls.append(1) or {"filed": False, "deduped": True})
    assert len(calls) == 1 and results[n - 1]["deduped"] == ["launch-probe"]
    assert _entry(state, "launch-probe")["launch_dark_filed_at"]


def test_a_corrupt_launch_counter_in_the_state_file_restarts_the_count_not_the_tick(tmp_path):
    reg = _write_registry(tmp_path, enabled=["launch-probe"], probes=[PROBE_L])
    for bad in ({"consecutive_launch_errors": "two", "launch_error_since": "2026-09-01T00:00:00"},
                {"consecutive_launch_errors": 2, "launch_error_since": 7},
                {"consecutive_launch_errors": True, "launch_error_since": "2026-09-01T00:00:00"},
                {"consecutive_launch_errors": 2, "launch_dark_filed_at": "x"}):
        state = tmp_path / ("state-%d.json" % len(str(bad)))
        state.write_text(json.dumps({"probes": {"launch-probe": {
            "last_run": "2026-09-01T00:00:00", "last_outcome": "launch_error", **bad}}}), encoding="utf-8")
        res = _tick(reg, state, 0, None)
        assert res["ran"] == ["launch-probe"] and not res["filed"]
        st = _entry(state, "launch-probe")
        assert st["consecutive_launch_errors"] == 1 and st["launch_error_since"] == st["last_run"]
        assert "launch_dark_filed_at" not in st


def test_a_probe_with_both_failure_modes_keeps_two_independent_streaks(tmp_path):
    filed, corpus, on_trip = _daemon()
    n = TICK.PROBE_ERROR_STREAK
    probe = {**PROBE_L, "clean_exit_codes": [0, 3], "error_exit_codes": [3]}
    _, state = _ticks(tmp_path, probe, [3] * n + [None] * n, on_trip=on_trip)
    assert len(filed) == 2
    assert "-detector-dark-" in filed[0][1]["origin_signal"] and "-launch-dark-" in filed[1][1]["origin_signal"]
    st = _entry(state, "launch-probe")
    assert st["dark_filed_at"] and st["launch_dark_filed_at"]


def test_run_tick_with_the_real_runner_files_one_dark_goal_for_an_absent_script(tmp_path):
    """Through run_tick with the REAL runner and the script absent (the shape  made log-only)."""
    filed, corpus, on_trip = _daemon()
    script = tmp_path / "scripts" / "never-installed.sh"
    reg = _write_registry(tmp_path, enabled=["example-probe"], probes=[{      # a registry path, as the live ones are
        "id": "example-probe", "script": "scripts/never-installed.sh", "interval_hours": 1,
        "on_trip": "file_goal", "target_asp": "asp-115", "origin_signal_prefix": "monitor-probe"}])
    state = tmp_path / "state.json"
    n = TICK.PROBE_ERROR_STREAK
    results = [TICK.run_tick(str(reg), str(state), now=_E4_BASE + dt.timedelta(hours=2 * i),
                             project_root=str(tmp_path), on_trip_fn=on_trip) for i in range(n + 2)]
    assert [bool(r["filed"]) for r in results] == [False] * (n - 1) + [True] + [False] * 2
    assert len(filed) == 1 and "script not found" in filed[0][1]["description"]
    assert str(tmp_path) not in filed[0][1]["description"]       # the registry path, not this box's absolute one
    # arm B, the control: the same registry with the script present and exiting 0 files nothing, ever
    script.parent.mkdir()
    script.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    state_b = tmp_path / "state-b.json"
    filed.clear()
    for i in range(n + 2):
        TICK.run_tick(str(reg), str(state_b), now=_E4_BASE + dt.timedelta(hours=2 * i),
                      project_root=str(tmp_path), on_trip_fn=on_trip)
    assert filed == []


# ---- FW-1b.2 win32 stdin-detach fix () ---------------------------

def test_subprocess_runner_detaches_stdin(monkeypatch, tmp_path):
    """The runner must pass stdin=DEVNULL: MSYS bash on win32 blocks on the
    inherited stdin handle under capture_output, riding every .sh probe to the
    60s timeout (ZDS isolation-proof, g-115-2576)."""
    import subprocess as sp
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs, cmd=cmd)

        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""
        return R()

    monkeypatch.setattr(TICK.subprocess, "run", fake_run)
    # The runner launches only a script that EXISTS (), so give it one;
    # subprocess.run is faked, so the file is never executed.
    script = tmp_path / "x.sh"
    script.write_text("exit 0\n", encoding="utf-8")
    rc, out = TICK._subprocess_runner(str(script), [])
    assert rc == 0 and out == "ok"
    assert captured.get("stdin") == sp.DEVNULL
    assert captured.get("capture_output") is True
    # argv[0] is the RESOLVED bash, not the literal "bash" ().
    # Pinning the bare literal here would re-assert the bug: on win32,
    # CreateProcess searches System32 before PATH, so a bare "bash" reaches
    # the WSL launcher (C:\Windows\System32\bash.exe) and blocks forever on a
    # dead LxssManager. _runtime_bash.BASH resolves Git Bash explicitly.
    assert Path(captured["cmd"][0]).name.lower().startswith("bash")
    assert "system32" not in captured["cmd"][0].lower()


def test_subprocess_runner_live_echo_probe(tmp_path):
    """A trivial echo probe returns clean fast — the  acceptance
    check (on win32 this is THE acceptance test; on POSIX it proves the
    stdin=DEVNULL change is behavior-preserving)."""
    import time
    probe = tmp_path / "echo-probe.sh"
    probe.write_text("echo ok\nexit 0\n", encoding="utf-8")
    t0 = time.monotonic()
    rc, out = TICK._subprocess_runner(str(probe), [])
    assert rc == 0
    assert out == "ok"
    assert time.monotonic() - t0 < 5


# ---- two registries: the framework's and the world's own () --------

P_CORE = {**PROBE_P1, "id": "core-probe", "script": "core/scripts/a.sh"}
P_WORLD = {**PROBE_P1, "id": "world-probe", "script": "world/scripts/b.sh"}
WORLD_ROWS = {"enabled_probes": ["world-probe"], "probes": [P_WORLD]}


def _ran(reg, state, overlay=None):
    """The scripts one tick hands to the runner, in order."""
    seen = []
    TICK.run_tick(str(reg), str(state), overlay=overlay,
                  probe_runner=lambda script, args: seen.append(Path(script).name) or (0, "ok"),
                  on_trip_fn=lambda *a: {})
    return seen


def test_the_shipped_registry_names_only_scripts_that_ship_with_it():
    """The framework's registry reaches every world. Two rows of one world's own stood in it, and every
    other world filed a "detector dark" goal about each: it never had the scripts."""
    import yaml
    root = SCRIPTS.parent.parent

    def strangers(rows):
        return [r["id"] for r in rows
                if not (str(r["script"]).startswith("core/") and (root / r["script"]).is_file())]

    assert strangers([P_CORE, P_WORLD]) == ["core-probe", "world-probe"]      # the control: neither ships
    data = yaml.safe_load((SCRIPTS.parent / "config" / "monitor-probes.yaml").read_text(encoding="utf-8"))
    assert strangers(data["probes"]) == [], (
        "these scripts do not ship with the framework: their rows belong in world/config/monitor-probes.yaml")
    assert set(data["enabled_probes"]) <= {r["id"] for r in data["probes"]}


def test_the_worlds_own_probes_run_beside_the_frameworks(tmp_path):
    reg = _write_registry(tmp_path, enabled=["core-probe"], probes=[P_CORE])
    assert _ran(reg, tmp_path / "a.json", WORLD_ROWS) == ["a.sh", "b.sh"]
    assert _ran(reg, tmp_path / "b.json") == ["a.sh"]                         # without it, the file alone
    assert _ran(reg, tmp_path / "c.json", {"probes": [P_WORLD]}) == ["a.sh"]  # a row not enabled does not run


def test_an_id_that_both_registries_name_is_the_worlds_row_and_runs_once(tmp_path):
    reg = _write_registry(tmp_path, enabled=["core-probe"], probes=[P_CORE])
    world = {"enabled_probes": ["core-probe"], "probes": [{**P_WORLD, "id": "core-probe"}]}
    assert _ran(reg, tmp_path / "state.json", world) == ["b.sh"]


@pytest.mark.parametrize("text", [None, "probes: [oops\n", "- a list\n"])
def test_a_framework_registry_that_cannot_be_used_does_not_stop_the_worlds_probes(tmp_path, text):
    reg = tmp_path / "monitor-probes.yaml"
    if text is not None:
        reg.write_text(text, encoding="utf-8")
    assert _ran(reg, tmp_path / "state.json", WORLD_ROWS) == ["b.sh"]


def test_a_new_world_is_seeded_an_empty_registry_of_its_own():
    import re
    import yaml
    text = (SCRIPTS / "init-world.sh").read_text(encoding="utf-8")
    stub = re.search(r"seed_needed \"\$WORLD/config/monitor-probes\.yaml\"; then "
                     r"cat > \"\$WORLD/config/monitor-probes\.yaml\" << 'EOF'\n(.*?)\nEOF\nfi\n", text, re.S)
    assert stub, "init-world.sh no longer seeds config/monitor-probes.yaml"
    assert yaml.safe_load(stub.group(1)) == {"enabled_probes": [], "probes": []}


def test_main_reads_both_registries_unless_one_is_named(monkeypatch):
    calls = []
    monkeypatch.setattr(TICK, "load_world_config", lambda name, default=None: {"read": name})
    monkeypatch.setattr(TICK, "run_tick", lambda registry, state, overlay=None:
                        calls.append((Path(registry), overlay)) or {"inert": True})
    for argv in (["--tick", "--state", "s.json"], ["--tick", "--state", "s.json", "--registry", "mine.yaml"]):
        with pytest.raises(SystemExit):
            TICK.main(argv)
    assert calls == [(SCRIPTS.parent / "config" / "monitor-probes.yaml", {"read": "monitor-probes"}),
                     (Path("mine.yaml"), None)]
