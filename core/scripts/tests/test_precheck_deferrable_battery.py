"""Tests for the deferrable-tier precheck battery (, strangler step 3).

The runner is injected, so no lane executes. What these pin is the contract the
battery exists to keep: every tier-table lane is accounted for, nothing that did not
run can read as clean, the budget bounds the run, the meter is touched from one
thread, and a spec can never silently fail to fire (the measured-shape fixture).
"""

import importlib.util
import json
import platform
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent
_SHAPES = Path(__file__).resolve().parent / "fixtures" / "deferrable-battery-output-shapes.json"


def _load(stem, filename):
    spec = importlib.util.spec_from_file_location(stem, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(_SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


db = _load("precheck_deferrable_battery", "precheck-deferrable-battery.py")
io_mod = _load("iteration_open_for_deferrable", "iteration-open.py")
BY_SCRIPT = {l["script"]: l for l in db.LANES}
BY_NAME = {l["name"]: l for l in db.LANES}
STANDING = [l for l in db.LANES if l["hold"]]  # the registry's standing holds, in registry order
JSON_KINDS = ("counts", "lists", "ids", "false", "true", "zero", "project")


def _clean_output(lane):
    """The output a lane prints when it has nothing to report, in the lane's own shape."""
    spec = db._FINDS.get(lane["name"], {})
    if lane["name"] == "cadence-battery":
        return json.dumps({"fired": [], "escalation": None})
    if any(k in spec for k in JSON_KINDS) or "--json" in lane["args"] or (
            "--output" in lane["args"] and "json" in lane["args"]):
        payload = {}
        for key in spec.get("zero", ()):
            payload[key] = 5  # a lane that read something
        return json.dumps(payload)
    return ""


class Rec:
    """A thread-safe injected runner recording every call ().

    It ALSO emulates the budget meter's one-shot state file, faithfully, so the
    `executed` witness (g-115-12183) can be tested against the meter's real
    semantics: `check` opens the window and appends the permission row;
    `executed` appends ONLY while the window is open (the meter's fail-open no-op
    is exit 0 with no row otherwise); `end` unlinks the window. Without this the
    witness's landing check would read a file no test ever wrote.
    """

    def __init__(self, responses=None, meter="run", agent_dir=None):
        self.responses, self.meter, self.calls = responses or {}, meter, []
        self.agent_dir = Path(agent_dir) if agent_dir else None
        self._lock = threading.Lock()
        self._window_open = False

    @property
    def state_file(self):
        if self.agent_dir is None:
            return None
        (self.agent_dir / "session").mkdir(parents=True, exist_ok=True)
        return self.agent_dir / "session" / "precheck-budget-state.json"

    def _meter(self, argv):
        with self._lock:
            if argv[1] == "check":
                m = self.meter(argv[2]) if callable(self.meter) else self.meter
                sf = self.state_file
                if sf is not None:
                    if not self._window_open:
                        sf.write_text(json.dumps({
                            "disabled": False, "start_ms": 0, "cap_ms": 90000,
                            "zone": "fresh", "zone_drop_rules": {}, "sweeps": []}),
                            encoding="utf-8")
                        self._window_open = True
                    if sf.is_file():
                        state = json.loads(sf.read_text(encoding="utf-8"))
                        state.setdefault("sweeps", []).append(
                            {"sweep": argv[2], "tier": "deferrable",
                             "decision": m, "reason": "test"})
                        sf.write_text(json.dumps(state), encoding="utf-8")
                else:
                    self._window_open = False
                return 0, m + "\n", None, ""
            if argv[1] == "executed":
                sf = self.state_file
                if sf is None or not sf.is_file():
                    return 0, "", None, ""  # the meter's fail-open no-op
                try:
                    state = json.loads(sf.read_text(encoding="utf-8"))
                except Exception:
                    return 0, "", None, ""
                if not isinstance(state, dict) or state.get("disabled"):
                    return 0, "", None, ""
                state.setdefault("sweeps", []).append(
                    {"sweep": argv[2], "tier": "deferrable",
                     "decision": "executed", "reason": "lane-completed"})
                sf.write_text(json.dumps(state), encoding="utf-8")
                return 0, "", None, ""
            if argv[1] == "end":
                sf = self.state_file
                if sf is not None and sf.is_file():
                    sf.unlink()
                self._window_open = False
            return 0, "", None, ""

    def __call__(self, argv, timeout):
        with self._lock:
            self.calls.append((threading.get_ident(), list(argv), timeout))
        if argv[0] == db._METER:
            return self._meter(argv)
        if argv[0] in self.responses:
            r = self.responses[argv[0]]
            return r(argv) if callable(r) else r
        return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

    def lane_argvs(self):
        return {c[1][0]: c[1] for c in self.calls if c[1][0] != db._METER}


class TightRec(Rec):
    """The meter at zone tight (): `check` drops every lane UNLESS the caller passes
    --zone-exempt, the one thing the real meter's tight-zone drop turns on. `Rec(meter="drop")` is
    the other arm: a meter that drops whatever the caller says. The battery touches the meter from
    one thread only (a test below pins that), so setting `self.meter` per call is safe."""

    def _meter(self, argv):
        if argv[1] == "check":
            self.meter = "run" if "--zone-exempt" in argv else "drop"
        return super()._meter(argv)


def _fresh_agent_dir():
    """A throwaway agent dir so the persisted end record () lands in
    temp, never in a live agent's session/. MIND_AGENT_DIR is the override seam
    _paths.py and the battery both honour (guard-2985)."""
    d = Path(tempfile.mkdtemp(prefix="deferrable-battery-test-"))
    (d / "session").mkdir()
    return d


def _run(capsys, **kw):
    kw.setdefault("runner", Rec())
    env = dict(kw.get("env") or {})
    env.setdefault("MIND_AGENT_DIR", str(_fresh_agent_dir()))
    kw["env"] = env
    db.run(as_json=True, **kw)
    return json.loads(capsys.readouterr().out)


# -- the registry -------------------------------------------------------------

def test_registry_covers_exactly_the_deferrable_tier_table_rows():
    names = [l["name"] for l in db.LANES]
    assert len(names) == len(set(names)), "duplicate lane name"
    covered = db.covered_names()
    assert len(covered) == len(set(covered)), "a sweep is accounted for twice"
    table = {r["sweep"] for r in io_mod.parse_tier_table() if r["tier"] == "deferrable"}
    assert set(covered) == table, (sorted(set(covered) ^ table))


def test_every_metered_lane_is_in_the_meters_deferrable_arm():
    text = (_SCRIPTS / "aspirations-precheck-budget-meter.sh").read_text(encoding="utf-8")
    body = re.search(r"sweep_tier\(\) \{.*?\n\}", text, re.S).group(0)
    arm = re.search(r"\n\s+([a-z0-9|.-]+)\)\n\s+echo \"deferrable\"", body).group(1).split("|")
    metered = {l["meter_name"] for l in db.LANES if l["meter_name"]}
    # An unknown name WARN-defaults to `medium`, which never drops: the lane would be
    # silently exempt from the tight-zone drop (test_budget_meter_sweep_tier_parity).
    assert metered <= set(arm), sorted(metered - set(arm))


def test_only_the_cadence_battery_is_unmetered():
    assert [l["name"] for l in db.LANES if not l["meter_name"]] == ["cadence-battery"]


def test_every_lane_has_a_spec_unless_it_is_judged_specially_or_held():
    unspecced = {l["name"] for l in db.LANES if l["name"] not in db._FINDS}
    assert unspecced == {"cadence-battery", "repo-hygiene-sweep",
                         "detector-audit-resolution-sweep"}
    for held in ("repo-hygiene-sweep", "detector-audit-resolution-sweep"):
        assert BY_NAME[held]["hold"], f"{held}: its only exemption is an explicit hold"


def test_the_stalled_goal_ratchet_is_held_because_its_tick_reads_it(capsys):
    """ unit 7: the lane's reading is the tick's. The lane was the only reading source until
    the tick existed, so a hold whose named reader is not wired opens a reading gap: the hold, the tick
    file, its caller and the tier-table row must agree, and a run must hold the lane, not run or drop it."""
    lane = BY_NAME["stalled-goal-ratchet"]
    assert lane["hold"] and "stalled-goal-ratchet-tick.sh" in lane["hold"]
    assert (_SCRIPTS / "stalled-goal-ratchet-tick.sh").is_file()
    assert "stalled-goal-ratchet-tick.sh" in (_SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    row = next(r for r in io_mod.parse_tier_table() if r["sweep"] == "stalled-goal-ratchet")
    assert "HOLD" in row["invocation"] and "stalled-goal-ratchet-tick.sh" in row["invocation"]
    rep = _run(capsys, apply=True)
    held = {h["name"]: h for h in rep["held"]}
    assert held["stalled-goal-ratchet"]["standing"] is True
    assert "stalled-goal-ratchet" not in rep["executed"]
    assert "stalled-goal-ratchet" not in {x["name"] for x in rep["dropped"] + rep["blind"]}


def test_the_repo_hygiene_sweep_is_held_because_the_jobs_tick_runs_it(capsys):
    """: the sweep's cadence is the world jobs tick's, from the framework's own registry. The lane has
    no due-check, so a hold naming a registry entry that is missing, off the lane's script, or ticked by no loop
    leaves the sweep with no cadence at all and still reads as a held lane. The hold, the registry entry, both
    tick callers and the tier-table row must agree, and a run must hold the lane, not run or drop it."""
    import yaml
    lane = BY_NAME["repo-hygiene-sweep"]
    assert lane["hold"] and "core-tick-jobs.yaml" in lane["hold"]
    reg = yaml.safe_load((_SCRIPTS.parent / "config" / "core-tick-jobs.yaml").read_text(encoding="utf-8"))
    job = next(j for j in reg["jobs"] if j["name"] == "repo-hygiene-sweep")
    assert job["script"] == lane["script"] and (_SCRIPTS / job["script"]).is_file()
    for caller in ("iteration-close.sh", "worker-cycle-preamble.sh"):
        assert "world-jobs-tick.py" in (_SCRIPTS / caller).read_text(encoding="utf-8"), caller
    row = next(r for r in io_mod.parse_tier_table() if r["sweep"] == "repo-hygiene-sweep")
    assert "HOLD" in row["invocation"] and "tick" in row["invocation"]
    rep = _run(capsys, apply=True)
    held = {h["name"]: h for h in rep["held"]}
    assert held["repo-hygiene-sweep"]["standing"] is True
    assert "repo-hygiene-sweep" not in rep["executed"]
    assert "repo-hygiene-sweep" not in {x["name"] for x in rep["dropped"] + rep["blind"]}


# In registry order. A lane that reads the Mind's own goals, notes or logs does not belong here.
SOURCE_LANES = ["hardcoded-scope-audit", "check-stderr-json-merge", "verify-rb-type-parity", "check-agents-parent-dir-sync",
                "fromisoformat-idiom-guard", "hook-slot-contract-check", "dropped-field-audit", "unchecked-write-ratchet",
                "check-tests-no-live-agent-wm", "embedded-python-audit", "domain-term-ratchet", "domain-leak-marker-ratchet",
                "domain-leak-hostname-ratchet", "override-text-goal-id-check"]


@pytest.mark.parametrize("as_json", [True, False], ids=["report", "printed"])
def test_a_mind_with_a_body_does_not_check_the_frameworks_own_source(monkeypatch, capsys, as_json):
    """Two of them took 42 to 44 s and 14 to 18 s of a body Mind's entry (measured 2026-12-23), and two more
    18 to 21 s and 10 to 15 s (2026-12-24). They ask how files are written that such a Mind does not
    develop. They are held there, one printed line each."""
    monkeypatch.setattr(db.body_manners, "body_present", lambda root=None: True)
    if as_json:
        rep = _run(capsys, apply=True)
        held = {h["name"]: h for h in rep["held"]}
        assert set(held) == {l["name"] for l in STANDING} | set(SOURCE_LANES)
        assert all(held[n]["standing"] is True for n in SOURCE_LANES)
        assert not set(SOURCE_LANES) & set(rep["executed"]) and rep["completeness"] == "complete"
    else:
        db.run(as_json=False, apply=True, runner=Rec(),
               env={"MIND_AGENT_DIR": str(_fresh_agent_dir())})
        lines = [l for l in capsys.readouterr().out.splitlines() if "held in a Mind with a body" in l]
        assert [n in l for n, l in zip(SOURCE_LANES, lines)] == [True] * len(SOURCE_LANES) == [True] * len(lines)


def test_a_mind_without_a_body_runs_every_source_lane(monkeypatch, capsys):
    monkeypatch.setattr(db.body_manners, "body_present", lambda root=None: False)
    rep = _run(capsys, apply=True)
    assert set(SOURCE_LANES) <= set(rep["executed"])
    assert not set(SOURCE_LANES) & {h["name"] for h in rep["held"]}


def test_every_json_spec_key_exists_with_its_type_in_the_measured_shapes():
    """The positive control for the specs (guard-2421). A spec naming a key the lane does
    not emit, or typing it wrongly, can never fire -- and reads as a clean lane."""
    shapes = json.loads(_SHAPES.read_text(encoding="utf-8"))["lanes"]
    want = {"counts": {"int"}, "lists": {"list", "dict"}, "ids": {"list"},
            "false": {"bool"}, "true": {"bool"}, "zero": {"int"}}
    for name, spec in db._FINDS.items():
        keys = [(kind, k) for kind in want for k in spec.get(kind, ())]
        if not keys:
            continue
        assert name in shapes, f"{name} has a JSON spec but no measured shape"
        for kind, k in keys:
            assert shapes[name].get(k) in want[kind], (name, kind, k, shapes[name].get(k))


def test_the_specs_regexes_compile_and_use_known_keys():
    known = {"counts", "lists", "ids", "false", "true", "zero", "text", "rcs", "ok_rcs",
            "project", "census"}
    for name, spec in db._FINDS.items():
        assert set(spec) <= known, (name, set(spec) - known)
        for rx in spec.get("text", ()):
            re.compile(rx)


# -- running ------------------------------------------------------------------

def test_a_clean_apply_run_is_complete_and_every_lane_has_a_row(capsys):
    rep = _run(capsys, apply=True)
    assert rep["status"] == "clean" and rep["completeness"] == "complete", rep
    assert {r["name"] for r in rep["lanes"]} == set(BY_NAME)
    assert [h["name"] for h in rep["held"]] == [l["name"] for l in STANDING]
    assert all(h["standing"] is True for h in rep["held"])
    assert len(rep["executed"]) == len(db.LANES) - len(STANDING)
    assert "error" not in rep


def test_dry_mode_never_applies_and_apply_reaches_only_the_lanes_that_take_it(capsys):
    dry, app = Rec(), Rec()
    _run(capsys, apply=False, runner=dry)
    _run(capsys, apply=True, runner=app)
    flat = lambda r: [t for a in r.lane_argvs().values() for t in a]
    assert "--apply" not in flat(dry) and "--post-board" not in flat(dry)
    # abandoned-claim-check.sh joined 2026-11-17 (claim take-back change 2): its
    # --apply releases only the rows it marks RELEASABLE, each re-read first.
    for script in ("credential-defer-recheck.sh", "defer-drift-check.sh",
                   "reason-less-blocked-check.sh", "abandoned-claim-check.sh"):
        assert "--apply" in app.lane_argvs()[script], script
    for script in ("l1-skew-check.sh", "scar-tissue-check.sh", "completed-not-closed-triage.sh"):
        assert "--post-board" in app.lane_argvs()[script], script
    # guard-4033: the goal-closing sweeps bare-replace outcome_note -- NEVER --apply
    for script in ("parent-supersession-sweep.sh", "unblock-parent-status-sweep.sh",
                   "routing-audit-target-status-sweep.sh"):
        assert "--apply" not in dry.lane_argvs()[script] + app.lane_argvs()[script], script


def test_ratchets_record_only_under_apply(capsys):
    dry, app = Rec(), Rec()
    rep = _run(capsys, apply=False, runner=dry)
    _run(capsys, apply=True, runner=app)
    for script in ("goal-field-census-ratchet.sh", "recurring-precondition-sweep.py"):
        assert "--dry-run" in dry.lane_argvs()[script]
        assert "--dry-run" not in app.lane_argvs()[script]
    # the stalled-goal ratchet is held by the registry (its tick owns the reading), so it has
    # neither a dry nor an apply form to compare: it runs in neither mode ( unit 7)
    assert "stalled-goal-ratchet.sh" not in dry.lane_argvs()
    assert "stalled-goal-ratchet.sh" not in app.lane_argvs()
    # no non-recording form exists: held in a dry run, run under apply
    for script in ("unchecked-write-ratchet.sh", "domain-term-ratchet.sh",
                   "domain-leak-marker-ratchet.sh", "domain-leak-hostname-ratchet.sh"):
        assert script not in dry.lane_argvs() and script in app.lane_argvs()
    held = {h["name"]: h for h in rep["held"]}
    assert held["domain-term-ratchet"]["standing"] is False
    assert held["domain-leak-marker-ratchet"]["standing"] is False
    assert held["domain-leak-hostname-ratchet"]["standing"] is False
    assert rep["completeness"] == "partial"  # a dry run did not see them


def test_a_worker_body_gets_an_explicit_skip_and_runs_nothing(capsys):
    rec = Rec()
    rep = _run(capsys, runner=rec, env={"BODY_ROLE": "worker"})
    assert rec.calls == [] and "worker Body" in rep["skipped"]
    assert rep["completeness"] == "partial" and rep["findings"] == []


def test_a_meter_drop_is_honored_and_reported(capsys):
    rec = Rec(meter=lambda lane: "drop" if lane == "goal-field-census-ratchet" else "run")
    rep = _run(capsys, runner=rec)
    assert [d["name"] for d in rep["dropped"]] == ["goal-field-census-ratchet"]
    assert "goal-field-census-ratchet.sh" not in rec.lane_argvs()
    assert rep["completeness"] == "partial"


def test_at_zone_tight_the_battery_runs_every_lane_because_it_asks_zone_exempt(capsys):
    """: the battery bounds its own cost, so the zone does not gate it. Measured on five
    reducers over 14 days, 360 of 1,095 rows ran at zone tight and executed 1.5% of their lane-passes
    (75.1% otherwise); the BLIND rows the drops printed instead cost more than the lanes' finding rows
    (321-1,112 B on three normal-zone passes)."""
    rec = TightRec()
    rep = _run(capsys, apply=True, runner=rec)
    assert rep["dropped"] == [], rep["dropped"]
    assert len(rep["executed"]) == len(db.LANES) - len(STANDING)  # every lane but the standing holds
    checks = [c[1] for c in rec.calls if c[1][0] == db._METER and c[1][1] == "check"]
    assert checks and all(c[3:] == ["--zone-exempt"] for c in checks)


def test_a_meter_that_ignores_zone_exempt_still_has_its_drop_honored(capsys):
    """The tight shape the ledgers hold: the one unmetered lane executed, every metered lane dropped.
    The flag lifts the ZONE drop; the battery never overrides a `drop` a meter returns anyway."""
    rep = _run(capsys, apply=True, runner=Rec(meter="drop"))
    unmetered = [l["name"] for l in db.LANES if not l["meter_name"]]
    held = {h["name"] for h in rep["held"]}
    assert rep["executed"] == unmetered
    assert {d["name"] for d in rep["dropped"]} == {l["name"] for l in db.LANES} - set(unmetered) - held
    assert all(d["reason"] == "budget meter returned drop" for d in rep["dropped"])
    assert rep["completeness"] == "partial"


def test_the_meter_is_only_touched_from_the_scheduler_thread(capsys):
    rec = Rec()
    _run(capsys, runner=rec, jobs=4)
    meter_threads = {c[0] for c in rec.calls if c[1][0] == db._METER}
    assert meter_threads == {threading.get_ident()}


def test_executed_is_witnessed_only_for_lanes_that_ran_to_completion(capsys):
    rec = Rec(responses={"locus-sweep.sh": (None, "", "locus-sweep.sh: spawn failed", "")})
    rep = _run(capsys, runner=rec)
    witnessed = {c[1][2] for c in rec.calls if c[1][0] == db._METER and c[1][1] == "executed"}
    assert "locus-sweep" not in witnessed and "dropped-field-audit" in witnessed
    assert [b["name"] for b in rep["blind"]] == ["locus-sweep"]


def test_lanes_not_started_by_the_deadline_are_dropped_visibly(capsys):
    now = [0.0]

    def jump(argv):
        now[0] += 1000  # the first lane eats the whole budget
        return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

    rec = Rec(responses={"parent-supersession-sweep.sh": jump})
    rep = _run(capsys, runner=rec, clock=lambda: now[0], budget_s=100)
    dropped = {d["name"] for d in rep["dropped"]}
    assert "goal-field-census-ratchet" in dropped and "parent-supersession-sweep" not in dropped
    assert all("over budget" in d["reason"] for d in rep["dropped"])
    assert {r["name"] for r in rep["lanes"]} == set(BY_NAME)  # still a row for each
    assert rep["completeness"] == "partial"


def test_a_lane_timeout_is_blind_and_names_the_cause(capsys):
    rec = Rec(responses={"locus-sweep.sh": (124, "", "locus-sweep.sh: timeout after 9s", "")})
    rep = _run(capsys, runner=rec)
    assert "timeout after 9s" in rep["blind"][0]["reason"]
    assert rep["status"] == "clean" and rep["completeness"] == "partial"


# -- who starts first, and what is not started () ---------------------

# Six read-only lanes with the default est_s, in registry order: equal on every key except
# the rotation, so the start order of a run is the rotation alone.
_ROT = ("locus-sweep", "phantom-goal-audit", "hardcoded-scope-audit", "abandoned-claim-check",
        "check-stderr-json-merge", "hook-slot-contract-check")


def _timed(rec, now, step=10):
    """Wrap an injected runner so every LANE call advances the fake clock by `step`
    seconds (a meter call costs nothing): the battery's wall clock, made deterministic."""
    def runner(argv, timeout):
        if argv[0] != db._METER:
            now[0] += step
        return rec(argv, timeout)
    return runner


def test_a_lane_is_not_started_when_its_est_s_exceeds_the_time_left(capsys):
    """Outcome 2, first pin: a lane that cannot finish in the time left would be killed at
    the deadline and read BLIND, holding a slot the quick lanes need. It is dropped over
    budget instead, the cause named. The second run is the positive control: the SAME lane
    with exactly est_s left must start, so the pin cannot pass by dropping it always."""
    slow, quick = BY_NAME["dropped-field-audit"], BY_NAME["locus-sweep"]
    est, both = slow["est_s"], {slow["name"], quick["name"]}
    assert est > db._MIN_START_S >= quick["est_s"], "the premise: one slow lane, one quick"

    short = Rec()
    rep = _run(capsys, runner=short, only=both, jobs=1, clock=lambda: 0.0, budget_s=est - 1)
    assert slow["script"] not in short.lane_argvs() and quick["script"] in short.lane_argvs()
    [drop] = rep["dropped"]
    assert drop["name"] == slow["name"] and drop["consecutive"] == 1
    assert "over budget" in drop["reason"]
    assert f"est_s {est}s exceeds the {est - 1}s left" in drop["reason"]
    assert rep["blind"] == [] and quick["name"] in rep["executed"]

    exact = Rec()
    rep = _run(capsys, runner=exact, only=both, jobs=1, clock=lambda: 0.0, budget_s=est)
    assert slow["script"] in exact.lane_argvs() and rep["dropped"] == []


def test_a_lane_dropped_in_one_run_starts_before_the_lanes_that_ran_in_the_last_one(
        capsys, tmp_path):
    """Outcome 2, second pin, through run() (the caller layer) with the end rows of the
    earlier runs as the only input. A lane takes 10 s on the fake clock and the budget is 45 s.
    Run 1 has no history, so every lane needs only the 3 s floor: it starts five lanes in
    registry order and drops the last. From run 2 each measured lane needs its 10 s, so a run
    has room for four: run 2 must start the dropped lane FIRST, then run on in registry order
    and drop the two it cannot fit, which run 3 starts first. No lane waits out more than
    one run (the union of any two consecutive runs is all six)."""
    ag, now = tmp_path / "alpha", [0.0]
    lanes = [l for l in db.LANES if l["name"] in _ROT]
    assert len(lanes) == 6 and {l["est_s"] for l in lanes} == {3}
    assert all(l["group"] == "B" and not l["apply_only"] and not l["hold"] for l in lanes)
    scripts, names = [l["script"] for l in lanes], [l["name"] for l in lanes]

    def one_run():
        rec = Rec(agent_dir=ag)
        rep = _run(capsys, runner=_timed(rec, now), only=set(names), jobs=1,
                   clock=lambda: now[0], budget_s=45, env={"MIND_AGENT_DIR": str(ag)})
        return list(rec.lane_argvs()), rep

    order1, rep1 = one_run()
    order2, rep2 = one_run()
    order3, rep3 = one_run()
    assert order1 == scripts[:5]                       # no history: registry order
    assert {d["name"] for d in rep1["dropped"]} == set(names[5:])
    assert order2 == scripts[5:] + scripts[:3]         # last run's drop leads
    assert {d["name"] for d in rep2["dropped"]} == set(names[3:5])
    assert order3 == scripts[3:5] + scripts[:2]        # and so do these two
    assert {d["name"] for d in rep3["dropped"]} == {names[2], names[5]}
    assert set(rep1["executed"]) | set(rep2["executed"]) == set(names)
    assert set(rep2["executed"]) | set(rep3["executed"]) == set(names)
    # the per-lane wall time of every lane that started is readable from the end row
    first = next(r for r in _drop_rows(ag) if r.get("event") == db._END_EVENT)
    assert first["lane_ms"] == {n: 10000 for n in names[:5]}


def test_with_no_history_the_cheapest_lane_starts_first(capsys):
    """: the order behind the rotation is the need, cheapest first. The pair is
    chosen so the registry would start the HEAVY lane first: a pair whose registry order
    already puts the cheap lane first would pass for any order at all."""
    heavy, cheap = BY_NAME["recurring-precondition-sweep"], BY_NAME["check-stderr-json-merge"]
    assert heavy["group"] == cheap["group"] == "B" and heavy["est_s"] > cheap["est_s"]
    assert not (heavy["apply_only"] or cheap["apply_only"] or heavy["hold"] or cheap["hold"])
    assert db.LANES.index(heavy) < db.LANES.index(cheap), "registry order would start heavy first"
    rec = Rec()
    _run(capsys, runner=rec, only={heavy["name"], cheap["name"]}, jobs=1)
    assert list(rec.lane_argvs()) == [cheap["script"], heavy["script"]]


def test_a_dropped_lane_counts_its_runs_in_a_row_and_only_a_start_ends_the_count(
        capsys, tmp_path):
    """The count a permanently dark lane reads as. Reading the log newest first: only a run
    that STARTED the lane ends its count; a run that says nothing about it (a narrower run,
    a dry-mode hold, a meter drop, another event's row, a corrupt line) is stepped over."""
    ag = tmp_path / "alpha"
    (ag / "session").mkdir(parents=True)
    la, lb, lc, ld = ("locus-sweep", "phantom-goal-audit", "hardcoded-scope-audit",
                      "abandoned-claim-check")
    over = lambda n: {"name": n, "phase": "x", "reason": "over budget (100s) — not started"}
    end = lambda **kw: {"event": db._END_EVENT, "dropped": [], "executed": [], "blind": [],
                        "held": [], **kw}
    history = [  # oldest first
        end(dropped=[over(la)]),     # older than the run that started la: never counted
        end(executed=[la]),          # ends la's count
        end(dropped=[over(la)]),     # la: 1
        {"event": "precheck-end", "dropped": [over(lc)]},   # the meter's row, not this event
        "this line is not json",
        end(held=[{"name": la, "phase": "x", "reason": "dry mode", "standing": False}],
            dropped=[{"name": lb, "phase": "x", "reason": "budget meter returned drop"}]),
        end(executed=[ld]),          # a narrower run that named none of la, lb, lc
        end(dropped=[over(la), over(lb)]),                   # newest: la 2, lb 1
    ]
    (ag / "session" / "precheck-drops.jsonl").write_text(
        "\n".join(r if isinstance(r, str) else json.dumps(r) for r in history) + "\n",
        encoding="utf-8")
    rep = _run(capsys, runner=Rec(), only={la, lb, lc}, budget_s=0,
               env={"MIND_AGENT_DIR": str(ag)})
    assert {d["name"]: d["consecutive"] for d in rep["dropped"]} == {la: 3, lb: 2, lc: 1}
    why = {d["name"]: d["reason"] for d in rep["dropped"]}
    assert why[la].endswith("dropped 3 runs in a row") and why[lb].endswith("dropped 2 runs in a row")
    # a first drop keeps the exact prefix classify_shortfall counts, and says no count
    assert why[lc] == "over budget (0s) — not started"


# -- the start rule reads what THIS box measured () ---------------------

def _end_row(executed=(), killed=(), lane_ms=None, mode="apply", **kw):
    """An earlier `deferrable-battery-end` row carrying only what the start rule reads. A
    killed lane's reason is the one `_run_script` writes on a timeout."""
    return {"event": db._END_EVENT, "mode": mode, "executed": list(executed),
            "blind": [{"name": n, "phase": "x", "reason": f"{n}.sh: timeout after 9s"}
                      for n in killed],
            "dropped": [], "held": [], "lane_ms": dict(lane_ms or {}), **kw}


def _seed_log(ag, rows):
    (ag / "session").mkdir(parents=True, exist_ok=True)
    (ag / "session" / "precheck-drops.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_the_need_is_the_larger_of_the_p90_finish_and_the_longest_kill_window():
    host = "box-a"
    rows = [_end_row(executed=["lane-a"], lane_ms={"lane-a": s * 1000})
            for s in (10, 20, 30, 40, 50, 60, 70, 80, 90, 100)]
    assert db._lane_needs(rows, "apply", host) == {"lane-a": (90.0, "p90 finish")}
    # a kill window beyond the p90 wins ...
    rows.insert(0, _end_row(killed=["lane-a"], lane_ms={"lane-a": 120_040}))
    assert db._lane_needs(rows, "apply", host)["lane-a"] == (120.04, "kill window")
    # ... and a shorter one does not lower it
    rows[0] = _end_row(killed=["lane-a"], lane_ms={"lane-a": 41_000})
    assert db._lane_needs(rows, "apply", host)["lane-a"] == (90.0, "p90 finish")
    # a lane that was only ever killed is still measured
    assert db._lane_needs([_end_row(killed=["lane-k"], lane_ms={"lane-k": 19_020})],
                          "apply", host) == {"lane-k": (19.02, "kill window")}


def test_a_kill_window_is_capped_at_twice_the_p90_finish_and_a_lane_with_no_p90_keeps_it():
    """. A kill window is censored evidence, not a measurement: a lane killed once
    under contention read a 99 s window against p90 finishes of 25 s or less and was refused on
    that window forever (census g-115-15445: 413 of 701 need-5 over-budget drops were kill
    windows). The window is capped at 2x the lane's p90 finish when this box has one, so the
    lane gets a bounded retry on its own measured finish. A lane with no p90 keeps its raw
    window -- a window is all the evidence there is. The cap can never lower the need below
    the p90."""
    host = "box-a"
    # p90 finishes of 25 s (10 runs), one kill at 99 s -> need is 2x p90 = 50 s, not 99 s.
    rows = [_end_row(executed=["lane-a"], lane_ms={"lane-a": 25_000}) for _ in range(10)]
    rows.insert(0, _end_row(killed=["lane-a"], lane_ms={"lane-a": 99_000}))
    assert db._lane_needs(rows, "apply", host)["lane-a"] == (50.0, "kill window")
    # a kill window below the cap is not raised: the p90 still wins when it is larger
    rows[0] = _end_row(killed=["lane-a"], lane_ms={"lane-a": 40_000})
    assert db._lane_needs(rows, "apply", host)["lane-a"] == (40.0, "kill window")
    # a lane that was only ever killed has no p90, so its window is the need unchanged
    assert db._lane_needs([_end_row(killed=["lane-k"], lane_ms={"lane-k": 99_000})],
                          "apply", host) == {"lane-k": (99.0, "kill window")}


def test_one_fast_finish_does_not_erase_twenty_kills():
    """The 2x-p90 cap () answers a stray kill among finishes. Applied to one old 1 s
    finish beside 20 kills at 120 s, it capped the kill window at 2 s, the need fell to the
    lane's est_s floor, and the lane was started (and killed) on every run until that finish
    left the window. When kills outnumber finishes the raw window stands; a kill among as many
    or more finishes is still capped (the tests above)."""
    host = "box-a"
    rows = [_end_row(executed=["lane-a"], lane_ms={"lane-a": 1_000})]
    rows += [_end_row(killed=["lane-a"], lane_ms={"lane-a": 120_000}) for _ in range(20)]
    assert db._lane_needs(rows, "apply", host)["lane-a"] == (120.0, "kill window")
    # control: kills only, the same window
    assert db._lane_needs(rows[1:], "apply", host)["lane-a"] == (120.0, "kill window")


def test_a_kill_window_from_a_row_with_three_blind_lanes_does_not_raise_a_need():
    """: three or more lanes blind in one row is a box-wide stall."""
    host = "box-a"
    ran = _end_row(executed=["lane-a"], lane_ms={"lane-a": 30_000})
    ms = {"lane-a": 120_040, "lane-b": 98_107, "lane-c": 61_000}
    stall = _end_row(killed=["lane-a", "lane-b", "lane-c"], lane_ms=ms)
    assert db._lane_needs([stall, ran], "apply", host) == {"lane-a": (30.0, "p90 finish")}
    # control: the same row with two blind lanes still raises both needs. lane-a's window
    # is capped at 2x its p90 finish (30 s -> 60 s, ); lane-b has no p90, so it
    # keeps its raw window.
    pair = _end_row(killed=["lane-a", "lane-b"], lane_ms=ms)
    assert db._lane_needs([pair, ran], "apply", host) == {
        "lane-a": (60.0, "kill window"), "lane-b": (98.107, "kill window")}
    # a lane blind for another reason counts toward the three
    other = {"name": "lane-c", "phase": "x", "reason": "lock error"}
    mixed = {**pair, "blind": pair["blind"] + [other]}
    assert db._lane_needs([mixed, ran], "apply", host) == {"lane-a": (30.0, "p90 finish")}


def test_rows_of_another_host_or_mode_and_blind_lanes_that_were_not_killed_say_nothing():
    host = "box-a"
    ok = _end_row(executed=["lane-a"], lane_ms={"lane-a": 30_000})
    want = {"lane-a": (30.0, "p90 finish")}
    assert db._lane_needs([ok], "apply", host) == want                    # control: no host key
    assert db._lane_needs([{**ok, "host": host}], "apply", host) == want  # control: this host
    assert db._lane_needs([{**ok, "host": "box-b"}], "apply", host) == {}
    assert db._lane_needs([ok], "dry_run", host) == {}
    blind = _end_row(lane_ms={"lane-a": 30_000})   # blind for a reason that is not the clock
    blind["blind"] = [{"name": "lane-a", "phase": "x", "reason": "unexpected rc=1"}]
    assert db._lane_needs([blind], "apply", host) == {}
    junk = [{"event": db._END_EVENT, "mode": "apply", "lane_ms": "no"},
            _end_row(executed=["lane-a"], lane_ms={"lane-a": True}),
            _end_row(executed=["lane-a"], lane_ms={"lane-a": "7"}),
            {"event": db._END_EVENT, "mode": "apply", "blind": ["x"],
             "lane_ms": {"lane-a": 5000}}]
    assert db._lane_needs(junk, "apply", host) == {}


def test_a_row_from_a_run_given_more_time_does_not_set_a_standard_runs_need():
    """. A run widened to 300 s killed lane-a holding 120 s (120.04 s on the clock); the
    standard runs around it finished it in 30 s. Read by a standard run, that window is a 121 s need
    on a 100 s budget, so the lane could not start for the 24 rows the row stayed in the window. The
    first two controls read the SAME rows with no budget and as the widened run itself: there the
    window is the need, so the pin cannot pass by dropping the row for some other reason."""
    host = "box-a"
    wide = _end_row(killed=["lane-a"], lane_ms={"lane-a": 120_040}, budget_s=300)
    std = [_end_row(executed=["lane-a"], lane_ms={"lane-a": 30_000}, budget_s=100) for _ in range(3)]
    rows = [wide, *std]
    # With no budget given, the standard finishes are read, so the wide kill window is capped
    # at 2x the p90 (30 s -> 60 s, ).
    assert db._lane_needs(rows, "apply", host) == {"lane-a": (60.0, "kill window")}
    # Read as the widened run itself: the standard rows are NOT read (their budget_s is below
    # the reach of a 300 s run), so lane-a has no p90 and keeps its raw window unchanged.
    only_wide = [wide]
    assert db._lane_needs(only_wide, "apply", host, 300) == {"lane-a": (120.04, "kill window")}
    assert db._lane_needs(rows, "apply", host, 100) == {"lane-a": (30.0, "p90 finish")}
    assert db._lane_needs([wide], "apply", host, 100) == {}                # nothing else to read
    # its finishes go with its kills: a 150 s finish in the widened run is not a standard run's p90
    slow = _end_row(executed=["lane-a"], lane_ms={"lane-a": 150_000}, budget_s=300)
    assert db._lane_needs([slow, *std], "apply", host, 300)["lane-a"] == (150.0, "p90 finish")
    assert db._lane_needs([slow, *std], "apply", host, 100)["lane-a"] == (30.0, "p90 finish")
    # a run widened to 200 s does not read a 300 s row either, but reads the standard ones
    assert db._lane_needs(rows, "apply", host, 200) == {"lane-a": (30.0, "p90 finish")}
    # the floor is the standard budget: a 45 s hand run still reads the standard rows
    assert db._lane_needs(std, "apply", host, 45) == {"lane-a": (30.0, "p90 finish")}
    # a row with no budget_s predates the field and is kept, and so is one whose budget_s is no number
    old = _end_row(killed=["lane-a"], lane_ms={"lane-a": 120_040})
    assert db._lane_needs([old], "apply", host, 100) == {"lane-a": (120.04, "kill window")}
    for odd in (None, True, "300", [300]):
        assert db._lane_needs([{**old, "budget_s": odd}], "apply", host, 100) == {
            "lane-a": (120.04, "kill window")}


def test_a_lane_is_not_started_when_what_the_box_measured_exceeds_the_time_left(
        capsys, tmp_path):
    """A lane at the 3 s floor that took 20 s on each of its last runs is not started with 19
    s left: it would be killed at the deadline and read BLIND. The control: with exactly 20 s
    it starts, so the pin cannot pass by dropping it always."""
    lane = BY_NAME["locus-sweep"]
    assert lane["est_s"] == db._MIN_START_S, "the premise: est_s alone would start it"
    ag = tmp_path / "alpha"
    _seed_log(ag, [_end_row(executed=[lane["name"]], lane_ms={lane["name"]: 20_000})
                   for _ in range(3)])

    def run(budget):
        return _run(capsys, apply=True, runner=Rec(agent_dir=ag), only={lane["name"]}, jobs=1,
                    clock=lambda: 0.0, budget_s=budget, env={"MIND_AGENT_DIR": str(ag)})

    short = run(19)
    [drop] = short["dropped"]
    assert drop["name"] == lane["name"] and drop["consecutive"] == 1
    assert drop["reason"].startswith("over budget (19s) — not started")
    assert "p90 finish 20s exceeds the 19s left" in drop["reason"]
    assert (drop["need_s"], drop["need_src"]) == (20, "p90 finish")
    assert short["executed"] == [] and short["blind"] == []
    assert run(20)["executed"] == [lane["name"]]


def test_a_lane_killed_in_a_window_is_not_started_in_that_window_again(capsys, tmp_path):
    """The window a deadline killed it in is a floor, rounded UP past the kill latency the log
    carries: killed holding 12 s (12.034 s on the clock) it needs 13, so a 12 s window is the
    one place it must not start. The control starts it with 13 s."""
    lane = BY_NAME["locus-sweep"]
    ag = tmp_path / "alpha"
    _seed_log(ag, [_end_row(killed=[lane["name"]], lane_ms={lane["name"]: 12_034})])

    def run(budget):
        return _run(capsys, apply=True, runner=Rec(agent_dir=ag), only={lane["name"]}, jobs=1,
                    clock=lambda: 0.0, budget_s=budget, env={"MIND_AGENT_DIR": str(ag)})

    [drop] = run(12)["dropped"]
    assert "kill window 13s exceeds the 12s left" in drop["reason"]
    assert run(13)["executed"] == [lane["name"]]


def test_a_standard_run_starts_a_lane_only_a_widened_run_killed(capsys, tmp_path):
    """, through run(): the one thing that differs between the two runs is the budget the
    KILLING run was given. Written by a standard run, a kill holding 121 s drops the lane from the
    next standard run (a 122 s need on 100 s left), the control. Written by a run widened to 300 s,
    the same row is not read, and the lane starts."""
    lane = BY_NAME["locus-sweep"]
    ag = tmp_path / "alpha"

    def run(killing_run_budget):
        _seed_log(ag, [_end_row(killed=[lane["name"]], lane_ms={lane["name"]: 121_040},
                                budget_s=killing_run_budget)])
        return _run(capsys, apply=True, runner=Rec(agent_dir=ag), only={lane["name"]}, jobs=1,
                    clock=lambda: 0.0, budget_s=100, env={"MIND_AGENT_DIR": str(ag)})

    [drop] = run(100)["dropped"]
    assert "kill window 122s exceeds the 100s left" in drop["reason"]
    assert run(300)["executed"] == [lane["name"]]


def test_the_registry_est_s_stays_the_floor_under_a_faster_history(capsys, tmp_path):
    lane = BY_NAME["dropped-field-audit"]
    ag = tmp_path / "alpha"
    _seed_log(ag, [_end_row(executed=[lane["name"]], lane_ms={lane["name"]: 5_000})])
    rep = _run(capsys, apply=True, runner=Rec(agent_dir=ag), only={lane["name"]}, jobs=1,
               clock=lambda: 0.0, budget_s=lane["est_s"] - 1, env={"MIND_AGENT_DIR": str(ag)})
    [drop] = rep["dropped"]
    assert (drop["need_s"], drop["need_src"]) == (lane["est_s"], "est_s")
    assert f"est_s {lane['est_s']}s exceeds the {lane['est_s'] - 1}s left" in drop["reason"]


def test_among_lanes_not_dropped_before_the_one_that_needs_the_least_starts_first(
        capsys, tmp_path):
    """. Two lanes with the same est_s, the registry-first one measured at 40 s on
    this box: its need is 40 and the other's stays 3, so the other starts first. The control
    (no history) is registry order, which is what the measured need then overrides."""
    first, second = BY_NAME["locus-sweep"], BY_NAME["phantom-goal-audit"]
    assert db.LANES.index(first) < db.LANES.index(second) and first["est_s"] == second["est_s"]
    both = {first["name"], second["name"]}
    plain = Rec()
    _run(capsys, apply=True, runner=plain, only=both, jobs=1)
    assert list(plain.lane_argvs()) == [first["script"], second["script"]]  # control
    ag = tmp_path / "alpha"
    _seed_log(ag, [_end_row(executed=[first["name"]], lane_ms={first["name"]: 40_000})])
    measured = Rec(agent_dir=ag)
    _run(capsys, apply=True, runner=measured, only=both, jobs=1,
         env={"MIND_AGENT_DIR": str(ag)})
    assert list(measured.lane_argvs()) == [second["script"], first["script"]]


def test_in_a_short_budget_every_cheap_lane_starts_and_the_heavy_lane_is_a_counted_drop(
        capsys, tmp_path):
    """, the shape the goal names. One heavy lane and the six cheap `_ROT` lanes share
    a 100 s budget on one worker; a cheap lane takes 10 s on the fake clock, the heavy lane 70 s.
    Cheapest first, the six cheap lanes run (60 s) and the heavy lane, with 40 s left, is dropped
    over budget with its count: the row that leads the next run. The control seeds that drop as
    the last run's. The heavy lane then leads, runs, and only three cheap lanes fit behind it, so
    the cheap lanes' turn is what the order gives and the heavy lane's is what the lead keeps."""
    heavy, cheap = BY_NAME["dropped-field-audit"], [BY_NAME[n] for n in _ROT]
    assert heavy["group"] == "B" and not (heavy["apply_only"] or heavy["hold"])
    assert 40 < heavy["est_s"] <= 100, "the premise: it does not fit in what six cheap lanes leave"
    assert all(l["group"] == "B" and l["est_s"] < 10 for l in cheap)
    names, scripts = [l["name"] for l in cheap], [l["script"] for l in cheap]

    def run(ag):
        now, rec = [0.0], Rec(agent_dir=ag)

        def runner(argv, timeout):
            if argv[0] != db._METER:
                now[0] += 70 if argv[0] == heavy["script"] else 10
            return rec(argv, timeout)

        rep = _run(capsys, apply=True, runner=runner, only=set(names) | {heavy["name"]}, jobs=1,
                   clock=lambda: now[0], budget_s=100, env={"MIND_AGENT_DIR": str(ag)})
        return list(rec.lane_argvs()), rep

    order, rep = run(tmp_path / "no-history")
    assert order == scripts                                  # every cheap lane, none behind the heavy one
    assert set(rep["executed"]) == set(names) and rep["blind"] == []
    [drop] = rep["dropped"]
    assert drop["name"] == heavy["name"] and drop["consecutive"] == 1
    assert f"est_s {heavy['est_s']}s exceeds the 40s left" in drop["reason"]

    led = tmp_path / "led"
    _seed_log(led, [_end_row(dropped=[{"name": heavy["name"], "phase": "x", "consecutive": 1,
                                       "reason": "over budget (100s) — not started"}])])
    order, rep = run(led)
    assert order == [heavy["script"]] + scripts[:3]          # the lead starts it, then cheapest first
    assert heavy["name"] in rep["executed"] and set(rep["executed"]) == {heavy["name"], *names[:3]}
    assert {d["name"]: d["consecutive"] for d in rep["dropped"]} == {n: 1 for n in names[3:]}


# -- a flagged lane the last run dropped starts at once, beside group A () --------

_FLAGGED = ("dropped-field-audit", "displaced-id-audit")


def _over(name):
    """A drop the way the last run wrote it: over budget, so it counts toward the streak."""
    return {"name": name, "phase": "x", "consecutive": 1,
            "reason": "over budget (100s) — not started"}


def test_exactly_the_two_audits_that_finish_beside_group_a_are_flagged_reserve_and_both_are_group_b():
    assert {l["name"] for l in db.LANES if l["reserve"]} == set(_FLAGGED)
    assert not BY_NAME["stalled-goal-ratchet"]["reserve"]       #  unit 3: killed in 25 of 31
    assert all(BY_NAME[n]["group"] == "B" and not BY_NAME[n]["hold"] for n in _FLAGGED)
    assert db._RESERVE_AFTER == 1


def test_the_displaced_id_audit_is_cut_only_by_the_budget_never_by_its_own_cap():
    #  unit 5: 15 of 38 measured starts were killed at the old 90 s cap. The runner
    # clamps a lane's cap to the time left, so a cap under the budget is a kill the budget would not make.
    assert BY_NAME["displaced-id-audit"]["timeout"] >= db._BUDGET_S


def _beside_group_a(capsys, ag, drop_last_run, lane="displaced-id-audit"):
    """One group A lane and one group B lane. The group A lane's runner waits for the group B
    lane's runner to START: it reads True only if that lane ran BESIDE group A, and a wait that
    times out is a lane that did not start while group A ran."""
    flagged, first = BY_NAME[lane], BY_NAME["parent-supersession-sweep"]
    assert first["group"] == "A"
    started, seen = threading.Event(), {}
    if drop_last_run:
        _seed_log(ag, [_end_row(dropped=[_over(flagged["name"])])])

    def during_group_a(argv):
        seen["beside"] = started.wait(timeout=3)
        return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

    def the_flagged_lane(argv):
        started.set()
        return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

    rec = Rec(agent_dir=ag, responses={first["script"]: during_group_a,
                                       flagged["script"]: the_flagged_lane})
    rep = _run(capsys, apply=True, runner=rec, only={first["name"], flagged["name"]}, jobs=1,
               env={"MIND_AGENT_DIR": str(ag)})
    return seen["beside"], rep


def test_a_flagged_lane_the_last_run_dropped_is_reserved_and_starts_beside_group_a(
        capsys, tmp_path):
    """. A flagged lane the last run dropped over budget is RESERVED: it leads the pool
    queue and is tested on its registry floor alone. It starts beside group A, as every group B
    lane does since rule 4 (g-378-15164). The control is the same two lanes with no drop in the
    last run: the lane starts beside group A too and is not reserved, so `reserved` is what the
    flag and the drop decide, and the probe reads the start."""
    assert BY_NAME["displaced-id-audit"]["reserve"]
    beside, rep = _beside_group_a(capsys, tmp_path / "dropped", drop_last_run=True)
    assert beside is True and rep["reserved"] == ["displaced-id-audit"]
    assert "displaced-id-audit" in rep["executed"] and rep["blind"] == []
    beside, rep = _beside_group_a(capsys, tmp_path / "fresh", drop_last_run=False)
    assert beside is True and rep["reserved"] == []
    assert "displaced-id-audit" in rep["executed"]


def test_an_unflagged_lane_dropped_last_run_starts_beside_group_a_but_is_not_reserved(
        capsys, tmp_path):
    """ units 3 and 7, . Only the registry flag reserves a lane after a
    drop. Unit 3 took the flag off the stalled-goal ratchet: reserved, it started beside group A
    in 31 budget-bound runs on five boxes and was killed at its deadline (95-98 s) in 25, because
    85% of its time is the selector's `blocked` call, which needs more than the whole budget
    beside other lanes, and its verdict rate did not rise. Unit 7 holds that lane (its tick
    reads it instead), so the sample here is the ratchet that still runs and was never flagged:
    dropped last run, it starts beside group A like every group B lane (rule 4) but is NOT
    reserved, so it is tested on the need this box measured and not on the floor. The control is
    the lane that stays flagged, in the same shape and the same run."""
    assert not BY_NAME["goal-field-census-ratchet"]["reserve"]
    beside, rep = _beside_group_a(capsys, tmp_path / "ratchet", drop_last_run=True,
                                  lane="goal-field-census-ratchet")
    assert beside is True and rep["reserved"] == []
    assert "goal-field-census-ratchet" in rep["executed"] and rep["blind"] == []
    beside, rep = _beside_group_a(capsys, tmp_path / "control", drop_last_run=True)
    assert beside is True and rep["reserved"] == ["displaced-id-audit"]


def _plain_group_b(n):
    """n group B lanes with no flag, no hold, no apply-only form and the registry's floor est_s,
    so nothing but the start order decides when they run."""
    lanes = [l for l in db.LANES if l["group"] == "B"
             and not (l["reserve"] or l["hold"] or l["apply_only"])
             and l["est_s"] == db._MIN_START_S]
    assert len(lanes) >= n
    return lanes[:n]


def test_every_group_b_lane_starts_beside_group_a_not_after_it(capsys, tmp_path):
    """, option 2 of  (rule 4). One group A lane, three plain group B lanes,
    three workers. The group A lane's runner waits for ALL THREE group B runners to start: it
    reads True only if every group B lane ran beside group A, and a wait that times out is a lane
    that waited for group A to finish (the order before rule 4: group B began when group A was
    done and was left what group A had not used). No history and no flag, so nothing but the
    start order puts them there. The control is the probe's own negative: a group B lane whose
    floor exceeds the whole budget is never started, so the same probe reads False and cannot be
    a constant."""
    first, lanes = BY_NAME["parent-supersession-sweep"], _plain_group_b(3)
    heavy = BY_NAME["domain-term-ratchet"]
    assert first["group"] == "A" and heavy["group"] == "B" and heavy["apply_only"]
    assert heavy["est_s"] > 10

    def run(group_b, budget_s, wait_s, tag):
        events = {l["script"]: threading.Event() for l in group_b}
        seen = {}

        def during_group_a(argv):
            seen["all_started"] = all(e.wait(timeout=wait_s) for e in events.values())
            return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

        def a_group_b_lane(argv):
            events[argv[0]].set()
            return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

        ag = tmp_path / tag
        responses = {first["script"]: during_group_a,
                     **{l["script"]: a_group_b_lane for l in group_b}}
        rep = _run(capsys, apply=True, runner=Rec(agent_dir=ag, responses=responses),
                   only={first["name"], *(l["name"] for l in group_b)}, jobs=len(group_b),
                   budget_s=budget_s, env={"MIND_AGENT_DIR": str(ag)})
        return seen["all_started"], rep

    beside, rep = run(lanes, budget_s=100, wait_s=3, tag="beside")
    assert beside is True and rep["reserved"] == []
    assert set(rep["executed"]) == {first["name"], *(l["name"] for l in lanes)}
    assert rep["dropped"] == [] and rep["blind"] == []
    beside, rep = run([heavy], budget_s=10, wait_s=0.3, tag="never-started")
    assert beside is False
    assert [d["name"] for d in rep["dropped"]] == [heavy["name"]]


def test_group_a_runs_beside_a_full_pool_so_up_to_jobs_plus_one_lanes_are_in_flight(
        capsys, tmp_path):
    """Rule 4 keeps the pool at `jobs` workers and runs group A on the scheduler thread beside
    them, so `jobs` + 1 lanes can be in flight while group A runs (the module docstring says so).
    Every runner waits at a barrier of `jobs` + 1 parties: the barrier passes only when all of
    them are in flight at once, and a pool of `jobs` - 1 workers breaks it (BLIND lanes, and the
    group A lane raises out of the run)."""
    jobs = 2
    first, lanes = BY_NAME["parent-supersession-sweep"], _plain_group_b(jobs)
    barrier = threading.Barrier(jobs + 1, timeout=5)

    def meets_the_others(argv):
        barrier.wait()
        return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

    ag = tmp_path / "alpha"
    names = {first["name"], *(l["name"] for l in lanes)}
    rep = _run(capsys, apply=True,
               runner=Rec(agent_dir=ag, responses={l["script"]: meets_the_others
                                                   for l in [first, *lanes]}),
               only=names, jobs=jobs, env={"MIND_AGENT_DIR": str(ag)})
    assert rep["blind"] == [] and set(rep["executed"]) == names


def test_a_reserved_lane_is_tested_against_its_floor_alone_and_an_unflagged_lane_is_not(
        capsys, tmp_path):
    """A lane whose last three finishes were 120 s needs 120 s by rule 2, which is more than the
    whole 100 s budget: it can never start, and it records nothing that would lower the figure.
    Reserved, it starts on its registry floor. The controls: the same history with no drop in
    the last run (not reserved) refuses it, and an UNFLAGGED lane with the same history and the
    same drop is refused too, so it is the flag that grants the floor-only test."""
    lane, plain = BY_NAME["dropped-field-audit"], BY_NAME["locus-sweep"]
    assert lane["reserve"] and not plain["reserve"] and plain["est_s"] == db._MIN_START_S

    def run(name, drop):
        ag = tmp_path / f"{name}-{'drop' if drop else 'fresh'}"
        rows = [_end_row(executed=[name], lane_ms={name: 120_000}) for _ in range(3)]
        _seed_log(ag, rows + ([_end_row(dropped=[_over(name)])] if drop else []))
        return _run(capsys, apply=True, runner=Rec(agent_dir=ag), only={name}, jobs=1,
                    clock=lambda: 0.0, budget_s=100, env={"MIND_AGENT_DIR": str(ag)})

    rep = run(lane["name"], drop=True)
    assert rep["reserved"] == [lane["name"]] and rep["executed"] == [lane["name"]]
    assert rep["dropped"] == [] and rep["blind"] == []
    for name, drop in ((lane["name"], False), (plain["name"], True)):
        rep = run(name, drop)
        [d] = rep["dropped"]
        assert d["name"] == name and "p90 finish 120s exceeds the 100s left" in d["reason"]
        assert rep["reserved"] == [] and rep["executed"] == []


def test_a_reserved_lane_still_needs_its_registry_floor_in_the_time_left(capsys, tmp_path):
    lane = BY_NAME["dropped-field-audit"]
    ag = tmp_path / "alpha"
    _seed_log(ag, [_end_row(dropped=[_over(lane["name"])])])
    rep = _run(capsys, apply=True, runner=Rec(agent_dir=ag), only={lane["name"]}, jobs=1,
               clock=lambda: 0.0, budget_s=lane["est_s"] - 1, env={"MIND_AGENT_DIR": str(ag)})
    [d] = rep["dropped"]
    assert rep["reserved"] == [lane["name"]] and d["consecutive"] == 2
    assert (d["need_s"], d["need_src"]) == (lane["est_s"], "est_s")
    assert f"est_s {lane['est_s']}s exceeds the {lane['est_s'] - 1}s left" in d["reason"]


def test_reserved_lanes_share_the_jobs_slots_so_no_extra_worker_is_started(capsys, tmp_path):
    """A reserved lane is a lead that starts earlier, not extra concurrency: with `jobs` slots
    no more than `jobs` lanes run at once. The probe counts lanes in flight, and the jobs=2
    run is its positive control (it must see two, or it could not see a third worker)."""
    flagged, plain = [BY_NAME[n] for n in _FLAGGED], BY_NAME["locus-sweep"]
    lock, state = threading.Lock(), {"now": 0, "peak": 0}

    def slow(argv):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

    def peak(jobs):
        ag = tmp_path / f"jobs-{jobs}"
        _seed_log(ag, [_end_row(dropped=[_over(l["name"]) for l in flagged])])
        state.update(now=0, peak=0)
        rep = _run(capsys, apply=True,
                   runner=Rec(agent_dir=ag, responses={l["script"]: slow for l in flagged + [plain]}),
                   only={l["name"] for l in flagged} | {plain["name"]}, jobs=jobs,
                   env={"MIND_AGENT_DIR": str(ag)})
        assert set(rep["reserved"]) == set(_FLAGGED)
        return state["peak"]

    assert peak(2) == 2
    assert peak(1) == 1


def test_the_end_row_names_the_lanes_it_reserved(capsys, tmp_path):
    lane = BY_NAME["displaced-id-audit"]
    ag = tmp_path / "alpha"
    _seed_log(ag, [_end_row(dropped=[_over(lane["name"])])])
    _run(capsys, apply=True, runner=Rec(agent_dir=ag), only={lane["name"]}, jobs=1,
         env={"MIND_AGENT_DIR": str(ag)})
    row = [r for r in _drop_rows(ag) if r.get("event") == db._END_EVENT][-1]
    assert row["reserved"] == [lane["name"]] and row["start_rule"] == "measured-need-5"
    assert lane["name"] in row["executed"]


def test_the_end_row_names_its_box_and_the_start_rule_that_decided_the_run(capsys, tmp_path):
    ag = tmp_path / "alpha"
    rep = _run(capsys, apply=True, runner=Rec(agent_dir=ag), env={"MIND_AGENT_DIR": str(ag)})
    row = next(r for r in _drop_rows(ag) if r.get("event") == db._END_EVENT)
    assert row["host"] == platform.node() and row["kernel"] == platform.release()
    assert row["host"] and row["kernel"], "a blank box name is no provenance"
    assert row["start_rule"] == db._START_RULE == "measured-need-5"
    assert row["reserved"] == [] and rep["reserved"] == []
    assert (rep["host"], rep["kernel"]) == (row["host"], row["kernel"])


def test_a_kill_still_ends_the_drop_streak_and_the_next_shortfall_is_a_counted_drop():
    """Decided in , not inherited: the streak counts DROPS. A lane killed at the
    deadline got a slot, which is exactly what ends it; what the kill changes is the lane's
    NEED, so the next window too short for it is a counted drop, not a second kill."""
    over = {"name": "lane-a", "phase": "x", "reason": "over budget (100s) — not started"}
    dropped = {"event": db._END_EVENT, "dropped": [over], "executed": [], "blind": []}
    killed = {"event": db._END_EVENT, "dropped": [], "executed": [],
              "blind": [{"name": "lane-a", "phase": "x",
                         "reason": "lane-a.sh: timeout after 9s"}]}
    assert db._drop_streaks([dropped, dropped]) == {"lane-a": 2}              # control
    assert db._drop_streaks([killed, dropped, dropped]) == {}                 # the kill ends it
    assert db._drop_streaks([dropped, killed, dropped]) == {"lane-a": 1}      # counts from 1


def test_the_lanes_given_a_measured_est_s_are_off_the_default_and_rounded_up_to_5():
    for name in ("hand-command-audit", "goal-field-census-ratchet",
                 "tree-last-updated-drift-check", "blocked-signal-resolution-check",
                 "role-multiplier-coverage-audit"):
        est = BY_NAME[name]["est_s"]
        assert est > db._MIN_START_S and est % 5 == 0, name


# -- judging a lane -----------------------------------------------------------

def test_unexpected_rc_is_blind_a_spec_rc_is_a_finding_an_ok_rc_is_clean(capsys):
    rep = _run(capsys, runner=Rec(responses={
        "locus-sweep.sh": (3, "{}", None, "boom"),
        "goal-field-census-ratchet.sh": (1, "", None, "REGRESSED goal_fields=30"),
        "l1-skew-check.sh": (1, "", None, ""),
    }))
    assert [b["name"] for b in rep["blind"]] == ["locus-sweep"]
    assert "unexpected rc=3" in rep["blind"][0]["reason"]
    names = {f["name"]: f["detail"] for f in rep["findings"]}
    assert "goal-field-census-ratchet" in names and "l1-skew-cadence" not in names
    assert any("REGRESSED" in d for d in names["goal-field-census-ratchet"])


def test_check_stderr_json_merge_rc1_is_a_finding_not_blind(capsys):
    """ half two: the detector returns 1 when it flags sites and 0 when clean,
    so its spec must name rc=1 as a finding. Without the rcs entry _judge reads the
    positive as "unexpected rc=1" — a BLIND row that ends the lane's streak and lets the
    kill window drop it, turning a real stderr-merge positive into a crash reading."""
    spec = db._FINDS["check-stderr-json-merge"]
    assert spec.get("rcs") == (1,), spec
    rep = _run(capsys, runner=Rec(responses={
        "check-stderr-json-merge.py": (1, json.dumps({"scanned": 770, "flagged": [
            {"file": "core/scripts/some.sh", "var": "OUT", "line": 42}]}), None, ""),
    }))
    assert [b["name"] for b in rep["blind"]] == [], rep["blind"]
    f = {x["name"]: x["detail"] for x in rep["findings"]}
    assert "check-stderr-json-merge" in f
    assert any("rc=1 (a finding for this lane)" in d for d in f["check-stderr-json-merge"])
    # the non-empty `flagged` list is still read as a finding on its own
    assert any("flagged" in d for d in f["check-stderr-json-merge"])


def test_guardrail_pair_audit_fires_on_novel_not_findings(capsys):
    """: the lane predicate must key on the audit's NOVEL field, not on
    findings_total. A fully-adjudicated slate (findings=14 novel=0 adjudicated=14) is
    NOT a finding; a genuinely novel pair (novel=1) IS one."""
    slate_clean = ("[guardrail-pair-audit] active=7268 buckets=251682 compared=1057492 "
                   "skipped_pairs=0 findings=14 by_class={near-duplicate: 4, unclassified: 9, "
                   "contradiction: 1} novel=0 adjudicated=14")
    rep = _run(capsys, runner=Rec(responses={
        "guardrail-pair-audit.sh": (0, slate_clean, None, "")}))
    assert rep["findings"] == [] and rep["blind"] == []
    assert rep["status"] == "clean"

    slate_novel = slate_clean.replace("novel=0 adjudicated=14", "novel=1 adjudicated=0")
    rep = _run(capsys, runner=Rec(responses={
        "guardrail-pair-audit.sh": (0, slate_novel, None, "")}))
    assert [f["name"] for f in rep["findings"]] == ["guardrail-pair-audit"]
    assert "novel=[1-9]" in rep["findings"][0]["detail"][0]


def _marker_ratchet_stdout(monkeypatch, capsys, tmp_path, outcome):
    """What domain-leak-marker-ratchet.sh ACTUALLY prints for `outcome`, in the plain form
    the battery invokes. Read by running the script's own main() with the census stubbed,
    so the expectation comes from the producer at runtime and not from this test's belief
    about it (guard-1220). It exits 0 for every outcome: the verdict is only in the text."""
    import yaml
    mod = _load("domain_leak_marker_ratchet_for_battery", "domain-leak-marker-ratchet.py")
    files = {"ratcheted": 27, "regressed": 30}.get(outcome, 28)
    census = {"marked_files": files, "marker_lines": files, "empty_rationale": 0,
              "mention_only_files": 16, "scope_files": 3965, "by_dir": {"core/scripts": files}}

    def void():
        raise mod.marker_census.CensusVoid("simulated: git is not available")

    def boom(path, modifier_fn, initial=None):
        modifier_fn(dict(initial or {}))  # compute the verdict first, then fail the write
        raise OSError("simulated write failure")

    baselines = tmp_path / "audit-baselines.yaml"
    if outcome != "seeded":
        baselines.write_text(yaml.safe_dump({mod.KEY: {"baseline": 28}}), encoding="utf-8")
    monkeypatch.setattr(mod, "BASELINES_PATH", baselines)
    monkeypatch.setattr(mod, "_measure", void if outcome == "skipped"
                        else lambda: (census, {"head": "abc1234", "dirty": 0}))
    if outcome == "error":
        monkeypatch.setattr(mod, "locked_modify_yaml", boom)
    monkeypatch.setattr(sys, "argv", ["domain-leak-marker-ratchet.py"])
    assert mod.main() == 0
    return capsys.readouterr().out


@pytest.mark.parametrize("outcome,flagged", [
    ("seeded", False), ("stable", False), ("ratcheted", False),  # the controls: clean runs
    ("regressed", True), ("skipped", True), ("error", True)])
def test_marker_ratchet_spec_flags_exactly_the_verdicts_that_are_not_ok(
        monkeypatch, capsys, tmp_path, outcome, flagged):
    out = _marker_ratchet_stdout(monkeypatch, capsys, tmp_path, outcome)
    verdict = db._judge(BY_NAME["domain-leak-marker-ratchet"],
                        {"rc": 0, "out": out, "err": None, "stderr": ""})
    assert verdict["kind"] == "ok" and verdict["uninterpreted"] is False
    assert bool(verdict["detail"]) is flagged, (outcome, out)


def _hostname_ratchet_stdout(monkeypatch, capsys, tmp_path, outcome):
    """What domain-leak-hostname-ratchet.sh ACTUALLY prints for `outcome`, read by running the
    script's own main() with the gate's reading stubbed (guard-1220: the expectation comes from
    the producer at runtime). It exits 0 for every outcome: the verdict is only in the text."""
    import yaml
    mod = _load("domain_leak_hostname_ratchet_for_battery", "domain-leak-hostname-ratchet.py")
    hits = {"ratcheted": 1760, "regressed": 1770}.get(outcome, 1767)
    counts = {"hit_lines": hits, "files": 514, "shipped_files": 3866, "clean": False,
              "by_series": {"cc": hits - 99, "zc": 99}, "by_dir": {"core/scripts": hits}}

    def void():
        raise mod.HostnameVoid("simulated: the gate printed no MEASURED line")

    def boom(path, modifier_fn, initial=None):
        modifier_fn(dict(initial or {}))  # compute the verdict first, then fail the write
        raise OSError("simulated write failure")

    baselines = tmp_path / "audit-baselines.yaml"
    if outcome != "seeded":
        baselines.write_text(yaml.safe_dump({mod.KEY: {"baseline": 1767}}), encoding="utf-8")
    monkeypatch.setattr(mod, "BASELINES_PATH", baselines)
    monkeypatch.setattr(mod, "measure", void if outcome == "skipped"
                        else lambda: (counts, {"head": "abc1234", "dirty": 0, "untracked": 0}))
    if outcome == "error":
        monkeypatch.setattr(mod, "locked_modify_yaml", boom)
    monkeypatch.setattr(sys, "argv", ["domain-leak-hostname-ratchet.py"])
    assert mod.main() == 0
    return capsys.readouterr().out


@pytest.mark.parametrize("outcome,flagged", [
    ("seeded", False), ("stable", False), ("ratcheted", False),  # the controls: clean runs
    ("regressed", True), ("skipped", True), ("error", True)])
def test_hostname_ratchet_spec_flags_exactly_the_verdicts_that_are_not_ok(
        monkeypatch, capsys, tmp_path, outcome, flagged):
    out = _hostname_ratchet_stdout(monkeypatch, capsys, tmp_path, outcome)
    verdict = db._judge(BY_NAME["domain-leak-hostname-ratchet"],
                        {"rc": 0, "out": out, "err": None, "stderr": ""})
    assert verdict["kind"] == "ok" and verdict["uninterpreted"] is False
    assert bool(verdict["detail"]) is flagged, (outcome, out)


def _role_multiplier_audit_rc(monkeypatch, capsys, outcome):
    """The exit code role-multiplier-coverage-audit.py ACTUALLY returns for `outcome`.

    Read by running the script's own main() with its `audit` stubbed to the outcome,
    so the expectation comes from the producer at runtime and not from this test's
    belief about it (guard-1220). The battery's spec for this lane assumed the
    generic rc 1 = finding; the script exits 2 for MISSING and 1 for ERROR.
    """
    ra = _load("role_multiplier_audit_for_battery", "role-multiplier-coverage-audit.py")
    if outcome == "error":
        def unreadable(*_a):
            raise RuntimeError("strategy file unreadable")
        monkeypatch.setattr(ra, "audit", unreadable)
    else:
        monkeypatch.setattr(ra, "audit", lambda *_a: {
            "active_agents": ["a"], "multiplier_keys": [] if outcome == "missing" else ["a"],
            "missing": ["a"] if outcome == "missing" else [], "stale": [],
            "ok": outcome == "ok"})
    rc = ra.main([])
    capsys.readouterr()  # drain the script's own report: _run() parses only the battery's
    return rc


@pytest.mark.parametrize("outcome,bucket", [
    ("ok", "clean"),         # the control: clean under the old mapping too ()
    ("missing", "finding"),  # pre-fix: BLIND (unexpected rc=2)
    ("error", "blind"),      # pre-fix: a FINDING (rc=1 was the spec's finding code)
])
def test_role_multiplier_audit_exit_codes_land_in_the_bucket_the_script_means(
        monkeypatch, capsys, outcome, bucket):
    rc = _role_multiplier_audit_rc(monkeypatch, capsys, outcome)
    name = "role-multiplier-coverage-audit"
    rep = _run(capsys, runner=Rec(responses={
        "role-multiplier-coverage-audit.py": (rc, "", None, f"audit says {outcome}")}))
    found = {f["name"] for f in rep["findings"]}
    blind = {b["name"] for b in rep["blind"]}
    got = "finding" if name in found else "blind" if name in blind else "clean"
    assert got == bucket, (outcome, rc, rep["findings"], rep["blind"])


def test_a_traceback_is_blind_even_when_rc_is_a_finding_code(capsys):
    rep = _run(capsys, runner=Rec(responses={
        "embedded-python-audit.py": (1, "", None, "Traceback (most recent call last):\n  boom")}))
    assert [b["name"] for b in rep["blind"]] == ["embedded-python-audit"]
    assert "raised an exception" in rep["blind"][0]["reason"]
    assert rep["findings"] == []


def test_truncated_json_is_blind_naming_the_cap(capsys, monkeypatch):
    monkeypatch.setattr(db, "_OUT_CAP", 50)
    big = json.dumps({"flagged": [], "pad": "x" * 200})
    rep = _run(capsys, runner=Rec(responses={"check-stderr-json-merge.py": (0, big, None, "")}))
    assert [b["name"] for b in rep["blind"]] == ["check-stderr-json-merge"]
    assert "exceeded 50 bytes" in rep["blind"][0]["reason"]


def test_projection_keeps_only_the_named_keys_in_the_signature(capsys):
    body = json.dumps({"verdict": "SCANNED", "files_scanned": 9, "roots_skipped": [],
                       "tier_counts": {"active-scope": 0}, "rows": ["x" * 50] * 40})
    rep = _run(capsys, runner=Rec(responses={"hardcoded-scope-audit.py": (0, body, None, "")}))
    sig = next(r["sig"] for r in rep["lanes"] if r["name"] == "hardcoded-scope-audit")
    assert "verdict=SCANNED" in sig and "rows" not in sig


def test_a_zero_count_or_absent_key_is_a_read_failure_not_a_clean_census(capsys):
    for body in (json.dumps({"files_scanned": 0}), json.dumps({"verdict": "x"})):
        rep = _run(capsys, runner=Rec(responses={"hardcoded-scope-audit.py": (0, body, None, "")}))
        f = {x["name"]: x["detail"] for x in rep["findings"]}
        assert any("read nothing" in d for d in f["hardcoded-scope-audit"]), body


def test_a_dict_valued_key_is_a_finding_when_non_empty(capsys):
    rep = _run(capsys, runner=Rec(responses={
        "tree-last-updated-drift-check.py": (0, json.dumps({"errors": {"no_front_matter": 7}}), None, "")}))
    f = {x["name"]: x["detail"] for x in rep["findings"]}
    assert "no_front_matter" in f["tree-last-updated-drift-check"][0]


def test_an_uninterpreted_lane_is_listed_and_never_reads_as_clean(capsys, monkeypatch):
    monkeypatch.delitem(db._FINDS, "locus-sweep")
    rep = _run(capsys, apply=True)
    assert [u["name"] for u in rep["uninterpreted"]] == ["locus-sweep"]
    assert rep["completeness"] == "partial"
    db.run(as_json=False, apply=True, runner=Rec(),
           env={"MIND_AGENT_DIR": str(_fresh_agent_dir())})
    out = capsys.readouterr().out
    assert "UNINTERPRETED: locus-sweep" in out and "NOT clean" in out


def test_cadence_fires_are_findings_that_name_the_skill_to_dispatch(capsys):
    body = json.dumps({"fired": [{"name": "felt-sense-cadence", "phase": "0.5f",
                                  "dispatch": "Skill(felt-sense)"}],
                       "escalation": {"threshold": 5, "dispatch_one": {
                           "name": "felt-sense-cadence", "dispatch": "Skill(felt-sense)"}}})
    rep = _run(capsys, runner=Rec(responses={"precheck-cadence-battery.sh": (0, body, None, "")}))
    detail = {f["name"]: f["detail"] for f in rep["findings"]}["cadence-battery"]
    assert "CADENCE FIRE felt-sense-cadence (phase 0.5f) -> Skill(felt-sense)" in detail[0]
    assert "ESCALATION" in detail[1]


def test_a_finding_is_a_finding_in_the_human_line_too(capsys):
    db.run(as_json=False, apply=True,
           env={"MIND_AGENT_DIR": str(_fresh_agent_dir())},
           runner=Rec(responses={
               "abandoned-claim-check.sh": (0, "  RELEASABLE g-1-1 claimed_by=a\n", None, "")}))
    out = capsys.readouterr().out
    assert "▸ FINDING: abandoned-claim-check (phase 0.5b.23)" in out
    assert "1 finding / " in out


def test_a_dead_holder_row_is_a_finding_and_a_hold_row_is_not(capsys):
    """: the lane's second class prints DEAD-HOLDER, and the battery must
    count it. A `hold` line (a claim something accounts for) stays silent."""
    def lane_out(line):
        db.run(as_json=False, apply=True,
               env={"MIND_AGENT_DIR": str(_fresh_agent_dir())},
               runner=Rec(responses={"abandoned-claim-check.sh": (0, line, None, "")}))
        return capsys.readouterr().out

    dead = lane_out("  DEAD-HOLDER g-1-1 claimed_by=a age=600m | t\n")
    assert "▸ FINDING: abandoned-claim-check (phase 0.5b.23)" in dead
    hold = lane_out("  hold       g-1-1 claimed_by=a age=1m | t\n")
    assert "FINDING: abandoned-claim-check" not in hold


def test_save_dir_keeps_each_lanes_raw_output(capsys, tmp_path):
    _run(capsys, runner=Rec(responses={"locus-sweep.sh": (0, '{"population": 1}', None, "w")}),
         save_dir=str(tmp_path))
    assert (tmp_path / "locus-sweep.out").read_text(encoding="utf-8") == '{"population": 1}'
    assert (tmp_path / "locus-sweep.err").read_text(encoding="utf-8") == "w"


# -- the persisted end record + the signature diff () -----------------

def _drop_rows(agent_dir):
    log = Path(agent_dir) / "session" / "precheck-drops.jsonl"
    assert log.is_file(), "the battery persisted no deferrable-battery-end row"
    return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_a_clean_run_persists_its_end_record_beside_the_precheck_tail(capsys, tmp_path):
    """Outcome 1: dropped/BLIND/held (names AND reasons) plus the battery's own
    executed count survive in a durable, fleet-synced store (precheck-drops.jsonl
    is in test_owncloud_sync's synced ephemeral list), readable from another
    box (g-115-12183)."""
    ag = tmp_path / "alpha"
    rec = Rec(agent_dir=ag)
    rep = _run(capsys, apply=True, runner=rec, env={"MIND_AGENT_DIR": str(ag)})
    rows = [r for r in _drop_rows(ag) if r.get("event") == db._END_EVENT]
    assert len(rows) == 1
    row = rows[0]
    # the meter's own rows coexist in the same log; the battery row is filterable
    assert row["checked_at"] == rep["checked_at"]
    assert row["mode"] == "apply" and row["status"] == "clean" and row["completeness"] == "complete"
    assert row["executed"] == rep["executed"]
    assert row["executed_count"] == len(rep["executed"])
    assert row["witness_failed"] == []
    # dropped/blind/held carry names and reasons, held keeps its standing flag
    assert row["held"] == [{"name": l["name"], "phase": l["phase"], "reason": l["hold"], "standing": True}
                           for l in STANDING]
    assert row["dropped"] == [] and row["blind"] == []
    # every lane that ran carries its signature, and the diff against NOTHING is
    # the FIRST apply: every signed lane is new
    assert set(row["sigs"]) == set(rep["sigs"]) and row["sigs"]
    assert all(c["prev"] is None for c in rep["sig_diff"])
    assert {c["name"] for c in rep["sig_diff"]} == set(row["sigs"])
    assert "prev_checked_at" not in rep


def test_a_meter_drop_and_a_blind_lane_land_in_the_end_record_with_reasons(capsys, tmp_path):
    ag = tmp_path / "alpha"
    rec = Rec(agent_dir=ag, meter=lambda lane: "drop" if lane == "locus-sweep" else "run",
              responses={"phantom-goal-audit.py": (0, "not json at all", None, "")})
    rep = _run(capsys, apply=True, runner=rec, env={"MIND_AGENT_DIR": str(ag)})
    row = next(r for r in _drop_rows(ag) if r.get("event") == db._END_EVENT)
    assert [d["name"] for d in row["dropped"]] == ["locus-sweep"]
    assert all("budget meter returned drop" == d["reason"] for d in row["dropped"])
    assert [b["name"] for b in row["blind"]] == ["phantom-goal-audit"]
    assert row["blind"][0]["reason"].startswith("unparseable output")
    # the drop log already carried the meter's drop decision; the battery record
    # is the stage-level companion, not a duplicate of it
    assert row["executed_count"] == len(rep["executed"])


def test_an_over_budget_drop_and_a_witness_failure_are_each_their_own_class(capsys, tmp_path):
    """The 2026-10-07 shape () had three classes and only one
    (over-budget) had a home: meter-decided drops. The other two --
    battery-over-budget and the swallowed witness -- now persist with reasons
    (g-115-12183)."""
    ag = tmp_path / "alpha"
    now = [0.0]

    def eat(argv):
        now[0] += 1000
        return 0, _clean_output(BY_SCRIPT[argv[0]]), None, ""

    rec = Rec(agent_dir=ag, responses={"parent-supersession-sweep.sh": eat})

    def broken(argv, timeout):
        # a broken meter: rc=0 but it never appends (the fail-open no-op)
        if argv[0] == db._METER and argv[1] == "executed":
            return 0, "", None, ""
        return rec(argv, timeout)

    rep = _run(capsys, apply=True, runner=broken, env={"MIND_AGENT_DIR": str(ag)},
               clock=lambda: now[0], budget_s=100)
    row = next(r for r in _drop_rows(ag) if r.get("event") == db._END_EVENT)
    over = {d["name"] for d in row["dropped"] if "over budget" in d["reason"]}
    assert "goal-field-census-ratchet" in over, row["dropped"]
    # every lane that ran completed but its witness never landed
    assert {w["name"] for w in row["witness_failed"]} == set(row["executed"])
    assert all("appended no executed record" in w["why"] for w in row["witness_failed"])
    # it still counts as executed -- the lane RAN; it only lacks the meter's record
    assert row["executed_count"] == len(row["executed"])
    # the report's error line does not hide behind a clean status
    assert rep["status"] == "clean" and row["completeness"] == "partial"


def test_the_witness_uses_landing_not_exit_code(tmp_path, monkeypatch):
    """rc=0 with a no-op is FAILED: the meter's fail-open arms (no state, disabled,
    bad state, write failure) all exit 0, and in each the lane ran but
    tail_executed will not carry it."""
    ag = tmp_path / "alpha"
    ag.joinpath("session").mkdir(parents=True)
    state = ag / "session" / "precheck-budget-state.json"
    state.write_text(json.dumps({"disabled": False, "sweeps": []}), encoding="utf-8")
    env = {"MIND_AGENT_DIR": str(ag)}

    def call(rec):
        return db._witness_executed(rec, "locus-sweep", env)

    assert call(Rec(agent_dir=ag)) == (True, "")  # window open: the row lands

    state.unlink()
    ok, why = call(Rec(agent_dir=ag))
    assert not ok and "state file absent" in why

    state.write_text(json.dumps({"disabled": True, "sweeps": []}), encoding="utf-8")
    ok, why = call(Rec(agent_dir=ag))
    assert not ok and "disabled" in why  # the meter's own no-op arm

    state.write_text("{corrupt", encoding="utf-8")
    ok, why = call(Rec(agent_dir=ag))
    assert not ok and "unreadable" in why

    monkeypatch.setattr(db, "_state_file_path", lambda env=None: None)
    ok, why = call(Rec(agent_dir=ag))
    assert not ok and "unresolvable" in why


def test_classify_shortfall_explains_the_2026_10_07_shape_from_stored_data_alone():
    """Outcome 2: tail_considered above tail_executed with sweeps_dropped 0 must be
    classified from the two stored rows alone, and each class is pinned by name."""
    # the 2026-10-07T01:08:22 shape: 53 considered, 22 executed, 0 dropped
    end = {"event": "precheck-end", "tail_considered": 53, "tail_executed": 22,
           "sweeps_dropped": 0}
    battery = {
        "event": db._END_EVENT, "executed": ["m1", "m2", "m3"], "executed_count": 3,
        "witness_failed": [{"name": "locus-sweep", "why": "x"}],
        "dropped": [{"name": "stalled-goal-ratchet", "reason": "over budget (400s) — not started"}],
        "blind": [{"name": "phantom-goal-audit", "reason": "unparseable output"}],
        "held": [{"name": "repo-hygiene-sweep", "reason": "held lane", "standing": True}],
    }
    out = db.classify_shortfall(end, battery)
    assert out["shortfall"] == 31 and out["battery_record"] == "present"
    assert out["over_budget_dropped"] == ["stalled-goal-ratchet"]
    assert out["blind"] == ["phantom-goal-audit"]
    assert out["unwitnessed"] == ["locus-sweep"]
    # the classes name every considered-but-unwitnessed lane; the held lane is NOT
    # one of them (it never asked the meter)
    assert out["residual"] == 31 - 3 and out["exhausted"] is False
    assert out["battery_considered"] == 3 + 1 + 1 + 1  # executed + each class, no held

    # an EXHAUSTED row: the three classes account for the whole shortfall
    end2 = {"tail_considered": 3, "tail_executed": 0, "sweeps_dropped": 0}
    out2 = db.classify_shortfall(end2, battery)
    assert out2["shortfall"] == 3 and out2["exhausted"] is True and out2["residual"] == 0

    # the meter's own drops are a fourth, already-named class: they count too
    end3 = {"tail_considered": 5, "tail_executed": 0, "sweeps_dropped": 2}
    battery3 = dict(battery, dropped=battery["dropped"] + [
        {"name": "a", "reason": "budget meter returned drop"},
        {"name": "b", "reason": "budget meter returned drop"}])
    out3 = db.classify_shortfall(end3, battery3)
    assert out3["exhausted"] is True  # 2 meter-drops + 3 battery classes = 5


def test_classify_shortfall_never_counts_held_lanes_and_never_guesses_the_residual():
    end = {"tail_considered": 5, "tail_executed": 4, "sweeps_dropped": 0}
    battery = {"event": db._END_EVENT, "executed": ["m"], "executed_count": 4,
               "witness_failed": [], "dropped": [], "blind": [],
               "held": [{"name": "h", "reason": "r", "standing": False}] * 3}
    out = db.classify_shortfall(end, battery)
    assert out["shortfall"] == 1 and out["exhausted"] is False
    assert out["unwitnessed"] == [] and out["blind"] == [] and out["over_budget_dropped"] == []
    # the residual is the MEDIUM/digest side's share (or a meter-lost witness) --
    # named, not guessed
    assert out["residual"] == 1

    # a battery record that never ran: the shortfall is UNEXPLAINED, and that is
    # the verdict, not a guess ()
    out2 = db.classify_shortfall(end, None)
    assert out2["battery_record"] == "absent" and "unexplained" in out2["error"]


def test_classify_shortfall_rejects_rows_without_a_tail_count():
    out = db.classify_shortfall({"event": "precheck-end"}, {"event": db._END_EVENT})
    assert out["error"] == "the precheck-end row is missing a tail count"
    out = db.classify_shortfall({"tail_considered": 1, "tail_executed": 0, "sweeps_dropped": 0},
                                {"event": db._END_EVENT})  # no executed_count key
    assert "missing executed_count" in out["error"]


def _reset_log_to_first_end_row(agent_dir):
    """The log is append-only in production; a test may rewind its OWN fixture.
    Truncates to the first end row INCLUSIVE so the next run's diff base is it."""
    log = Path(agent_dir) / "session" / "precheck-drops.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
    keep = next(i for i, ln in enumerate(lines)
                if json.loads(ln).get("event") == db._END_EVENT)
    log.write_text("".join(lines[:keep + 1]), encoding="utf-8")


def test_sig_diff_prints_changed_lanes_first_and_unchanged_as_one_line_rows(capsys, tmp_path):
    """Outcome 3: lane signatures persist, and the stage prints changed lanes
    first (new / gone / value changed), unchanged lanes as one-line rows."""
    ag = tmp_path / "alpha"
    env = {"MIND_AGENT_DIR": str(ag)}
    changed = {"verdict": "CHANGED", "files_scanned": 99, "roots_skipped": ["x"],
               "tier_counts": {"active-scope": 0}}
    # apply 1: a known baseline
    _run(capsys, apply=True, env=env)
    row1 = next(r for r in _drop_rows(ag) if r.get("event") == db._END_EVENT)

    # apply 2 (JSON): one lane's value changes, cadence-battery is skipped (gone)
    rep2 = _run(capsys, apply=True, env=env, skip={"cadence-battery"},
                runner=Rec(responses={"hardcoded-scope-audit.py":
                                      (0, json.dumps(changed), None, "")}))
    assert rep2["prev_checked_at"] == row1["checked_at"]
    diff = {c["name"]: c for c in rep2["sig_diff"]}
    # changed: value change; gone: the skipped lane; everything else unchanged
    assert "hardcoded-scope-audit" in diff and diff["hardcoded-scope-audit"]["prev"] is not None
    assert diff["hardcoded-scope-audit"]["now"] != diff["hardcoded-scope-audit"]["prev"]
    assert "cadence-battery" in diff and diff["cadence-battery"]["now"] is None
    unchanged = set(row1["sigs"]) - {"hardcoded-scope-audit", "cadence-battery"}
    assert unchanged and unchanged.isdisjoint(diff.keys())

    # rewind to the baseline so the HUMAN render below diffs against row1
    _reset_log_to_first_end_row(ag)

    # the human output: the CHANGED block before the = rows, one line each
    db.run(as_json=False, apply=True, env=env, skip={"cadence-battery"},
           runner=Rec(responses={"hardcoded-scope-audit.py":
                                 (0, json.dumps(changed), None, "")}))
    out = capsys.readouterr().out
    ci = out.index("  CHANGED (2):")
    first_eq = out.index("    = ")
    assert ci < first_eq  # changed lanes print FIRST
    assert "  ~ hardcoded-scope-audit" in out
    assert "  - cadence-battery" in out
    for name in unchanged:
        line = next(ln for ln in out.splitlines()
                    if ln.startswith(f"    = {name} ("))
        assert line == f"    = {name} (phase {BY_NAME[name]['phase']}) {row1['sigs'][name]}"

    # apply 3 (human, nothing changed since the previous row): no CHANGED block
    db.run(as_json=False, apply=True, env=env, skip={"cadence-battery"},
           runner=Rec(responses={"hardcoded-scope-audit.py":
                                 (0, json.dumps(changed), None, "")}))
    out3 = capsys.readouterr().out
    assert "  CHANGED (" not in out3
    assert out3.count("    = ") == len(row1["sigs"]) - 1  # every lane but the gone one

    # apply 4 (human, full set): the returned cadence-battery is a NEW lane,
    # printed first as a change, the rest as one-line rows. Same `changed`
    # response as apply 3, so hardcoded-scope-audit is NOT a second change and
    # the diff is exactly the returned lane.
    db.run(as_json=False, apply=True, env=env,
           runner=Rec(responses={"hardcoded-scope-audit.py":
                                 (0, json.dumps(changed), None, "")}))
    out4 = capsys.readouterr().out
    assert "  CHANGED (1):" in out4
    assert "+ cadence-battery (phase" in out4
    assert out4.index("+ cadence-battery") < out4.index("    = ")
    assert out4.count("    = ") == len(row1["sigs"]) - 1


def test_first_apply_prints_every_signed_lane_as_new(capsys, tmp_path):
    ag = tmp_path / "alpha"
    env = {"MIND_AGENT_DIR": str(ag)}
    db.run(as_json=False, apply=True, env=env, runner=Rec())
    out = capsys.readouterr().out
    assert "SIGNATURES (first apply — no previous record):" in out
    assert "  CHANGED (" in out  # and every new lane is a changed lane
    assert "+ cadence-battery (phase 0.5e) new —" in out  # a new lane is printed first
    # the JSON report for a SECOND, fresh log: every diff entry is new (prev None)
    ag2 = tmp_path / "beta"
    rep = _run(capsys, apply=True, env={"MIND_AGENT_DIR": str(ag2)})
    assert {c["name"] for c in rep["sig_diff"]} == set(rep["sigs"])
    assert all(c["prev"] is None and c["now"] is not None for c in rep["sig_diff"])


def test_a_tight_pass_leaves_the_signatures_the_next_pass_diffs_against(capsys, tmp_path):
    """: a pass that drops every lane signs only the unmetered one, so the NEXT pass reads
    every lane it runs as `new`: a wall of change rows that mean nothing. Executing at tight leaves the
    lanes' signatures in the end row, which is what the next pass diffs against."""
    ag, ag2 = tmp_path / "alpha", tmp_path / "beta"
    # a tight pass that runs its lanes, then a normal pass with nothing changed between them
    _run(capsys, apply=True, env={"MIND_AGENT_DIR": str(ag)}, runner=TightRec(agent_dir=ag))
    rep = _run(capsys, apply=True, env={"MIND_AGENT_DIR": str(ag)}, runner=Rec(agent_dir=ag))
    assert rep["prev_checked_at"] is not None and rep["sig_diff"] == []
    # the control: the same two passes under a meter that drops at tight; every signed lane is new
    _run(capsys, apply=True, env={"MIND_AGENT_DIR": str(ag2)}, runner=Rec(agent_dir=ag2, meter="drop"))
    rep2 = _run(capsys, apply=True, env={"MIND_AGENT_DIR": str(ag2)}, runner=Rec(agent_dir=ag2))
    new = {c["name"] for c in rep2["sig_diff"] if c["prev"] is None}
    assert new and new == set(rep2["sigs"]) - {"cadence-battery"}


def test_a_worker_body_skips_and_persists_nothing(capsys, tmp_path):
    ag = tmp_path / "alpha"
    rep = _run(capsys, runner=Rec(), env={"BODY_ROLE": "worker", "MIND_AGENT_DIR": str(ag)})
    assert "worker Body" in rep["skipped"]
    assert not (ag / "session" / "precheck-drops.jsonl").exists()
    assert rep["sig_diff"] is None


# -- in a Mind with a body the tier runs at most every 30 minutes () -------

def _whole_run(minutes_ago, **kw):
    """The end row of a run of the whole tier on this box, one lane of it blind."""
    names = list(BY_NAME)
    return _end_row(**{"executed": names[1:], "killed": names[:1], "host": platform.node(),
                       "ts": int((time.time() - minutes_ago * 60) * 1000), **kw})


def _run_after(row, capsys, ag, monkeypatch, body=True, **kw):
    """(did it skip, did any lane or meter call run) for an apply after `row`."""
    _seed_log(ag, [row])
    monkeypatch.setattr(db.body_manners, "body_present", lambda root=None: body)
    rec = Rec(agent_dir=ag)
    rep = _run(capsys, apply=True, runner=rec, env={"MIND_AGENT_DIR": str(ag)}, **kw)
    return "skipped" in rep, bool(rec.calls)


@pytest.mark.parametrize("why, minutes_ago, kw, skips", [
    ("it ran 12 minutes ago", 12, {}, True),
    ("it ran 29 minutes ago", 29, {}, True),
    ("it ran 31 minutes ago", 31, {}, False),
    ("that run was of one lane", 12, {"executed": list(BY_NAME)[:1], "killed": []}, False),
    ("that run was a dry run", 12, {"mode": "dry_run"}, False),
    ("that run was on another box", 12, {"host": "another-box"}, False),
])
def test_with_a_body_a_whole_run_holds_the_next_one_back_for_30_minutes(
        capsys, tmp_path, monkeypatch, why, minutes_ago, kw, skips):
    # The row is built here, not in the list above: a long suite reaches this test minutes after it loads it.
    row = _whole_run(minutes_ago, **kw)
    assert _run_after(row, capsys, tmp_path / "alpha", monkeypatch) == (skips, not skips), why


def test_without_a_body_the_tier_runs_every_time(capsys, tmp_path, monkeypatch):
    assert _run_after(_whole_run(1), capsys, tmp_path / "alpha", monkeypatch, body=False) == (False, True)


@pytest.mark.parametrize("pick", ["only", "skip"])
def test_with_a_body_a_run_of_named_lanes_is_never_held_back(capsys, tmp_path, monkeypatch, pick):
    lane = next(n for n, l in BY_NAME.items() if not l["hold"])
    assert _run_after(_whole_run(1), capsys, tmp_path / "alpha", monkeypatch, **{pick: {lane}}) == (False, True)


def test_with_a_body_the_second_run_says_so_in_one_line_and_writes_no_row(capsys, tmp_path, monkeypatch):
    ag = tmp_path / "alpha"
    env = {"MIND_AGENT_DIR": str(ag)}
    monkeypatch.setattr(db.body_manners, "body_present", lambda root=None: True)
    assert _run(capsys, apply=True, runner=Rec(agent_dir=ag), env=env)["executed"]
    log = ag / "session" / "precheck-drops.jsonl"
    before = log.read_bytes()
    db.run(apply=True, runner=Rec(agent_dir=ag), env=env)
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and "SKIPPED" in out and "at most every 30 min" in out
    assert log.read_bytes() == before, "a skip must not push the next run back"


def test_an_unwritable_drop_log_is_an_error_line_not_a_crash(capsys, tmp_path, monkeypatch):
    """Fail-open: persist failure is an ERROR LINE (), never a
    raised exception and never a blocked loop; the report still carries the
    full stage result."""
    ag = tmp_path / "alpha"
    env = {"MIND_AGENT_DIR": str(ag)}
    # point the log at a path whose parent cannot be created (a file, not a dir):
    # persist hits OSError, the run continues
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(db, "_drop_log_path",
                        lambda env=None: blocker / "precheck-drops.jsonl")
    rep = _run(capsys, apply=True, runner=Rec(), env=env)
    assert "error" in rep and "drop-log persist" in rep["error"]
    # the run itself is intact: every lane accounted for, verdicts unaffected
    assert {r["name"] for r in rep["lanes"]} == set(BY_NAME)
    assert rep["status"] == "clean"
    # the diff base read is equally fail-open: a missing log means first apply
    assert "prev_checked_at" not in rep


# -- the real runner ------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX-only")
def test_a_timeout_kills_the_whole_process_group_and_returns_in_time(monkeypatch):
    monkeypatch.setattr(db, "_command", lambda argv: [
        sys.executable, "-c",
        "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"])
    t0 = time.time()
    rc, out, err, _stderr = db._run_script(["x.py"], 1)
    assert rc == 124 and "timeout after 1s" in err
    assert time.time() - t0 < 15


def test_a_lane_can_never_consume_the_callers_stdin(monkeypatch):
    """Asserted on the Popen kwargs, not on what a child happens to read: a child reading
    an already-empty inherited stdin would pass this even with the guard removed."""
    import subprocess

    seen = {}
    real = subprocess.Popen

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)

    monkeypatch.setattr(db.subprocess, "Popen", spy)
    monkeypatch.setattr(db, "_command", lambda argv: [sys.executable, "-c", "pass"])
    assert db._run_script(["x.py"], 20)[0] == 0
    assert seen["stdin"] == subprocess.DEVNULL


def test_main_exits_zero_with_a_structured_report_when_the_run_crashes(monkeypatch, capsys):
    def boom(**kw):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(db, "run", boom)
    monkeypatch.setattr(sys, "argv", ["x", "--json"])
    assert db.main() == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["completeness"] == "partial" and "battery_failed: kaboom" in rep["error"]


# -- content fingerprints for the unchanged-since ledger () -----------------
# A finding carries `fp`, what finding_ledger makes of everything its lane reported minus the keys
# that move on every run of an unchanged lane (the `_FP` table). The pins target the error that
# hides a CHANGED finding, the lane families measured to drift without changing, and a lane quietly
# filing no fingerprint at all.

_FP_SHAPE = re.compile(r"[0-9a-f]{16}")


def _judged(name, out, rc=0, stderr=""):
    return db._judge(BY_NAME[name], {"rc": rc, "out": out, "err": None, "stderr": stderr})


def _fp_of(name, out, **kw):
    v = _judged(name, out, **kw)
    assert v["kind"] == "ok" and v["detail"], ("the sample must be a finding", name, v)
    return v["fp"]


def _put(payload, path, value):
    cur = payload
    parts = path.split(".")
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def _spec_finding_payload(spec):
    """A payload in which every key the lane's spec reads is in its FINDING state."""
    payload = {}
    for k in spec.get("counts", ()):
        _put(payload, k, 1)
    for k in spec.get("lists", ()):
        _put(payload, k, ["x"])
    for k in spec.get("ids", ()):
        _put(payload, k, ["g-1-1"])
    for k in spec.get("false", ()):
        _put(payload, k, False)
    for k in spec.get("true", ()):
        _put(payload, k, True)
    return payload


def _displaced_id_audit_stdout(tmp_path, monkeypatch, capsys, unexplained, floor=0):
    """What the displaced-id lane ACTUALLY prints for a hermetic world (guard-1220: the producers' own
    main() at test time, never a hand-typed sample). The audit reads a world with one displaced
    record whose old id is an EVICTED winner (an aspiration's archived_census lists it) and, when
    asked, one whose old id nothing explains; its --json reading is the ratchet's cache (g-378-15187),
    and the baseline is seeded at `floor` (0 by default, so only a displacement the baseline did not
    know can regress)."""
    audit = _load("dia_for_battery", "displaced-id-audit.py")
    world, meta, repo, agents = (tmp_path / n for n in ("world", "meta", "repo", "agents"))
    for d in (world, meta, repo, agents):
        d.mkdir()
    (world / "aspirations.jsonl").write_text(json.dumps(
        {"id": "asp-9", "title": "an aspiration", "goals": [],
         "archived_census": {"evicted_ids": {"completed": ["g-e"]}}}) + "\n", encoding="utf-8")
    rows = [{"id": "g-f", "rule": "the moved vortex ledger entry, guard-321 is the control",
             "displaced_from": "g-e"}]
    if unexplained:
        rows.append({"id": "g-h", "rule": "the moved lantern ledger entry", "displaced_from": "g-g"})
    (world / "guardrails.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (world / "node.md").write_text("guard-321 is the control; g-e and g-g are cited here\n",
                                   encoding="utf-8")
    monkeypatch.setattr(audit, "_roots", lambda: (world, meta, repo, agents))
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    audit.main()
    reading = capsys.readouterr().out
    assert json.loads(reading)["control_hits"], reading[:900]   # a zero control is no reading
    monkeypatch.setenv("DISPLACED_ID_CACHE_DIR", str(tmp_path / "cache"))
    ratchet = _load("dir_for_battery_%d" % id(tmp_path), "displaced-id-ratchet.py")
    ratchet.CACHE.parent.mkdir(parents=True, exist_ok=True)
    ratchet.CACHE.write_text(reading, encoding="utf-8")
    base = tmp_path / "audit-baselines.yaml"
    base.write_text("%s:\n  baseline: %d\n" % (ratchet.KEY, floor), encoding="utf-8")
    monkeypatch.setattr(ratchet, "BASELINES_PATH", base)
    monkeypatch.setattr(ratchet, "start_refresh", lambda *a, **k: False)
    monkeypatch.setattr(sys, "argv", ["displaced-id-ratchet.py"])
    ratchet.main()
    return capsys.readouterr().out


def test_displaced_id_lane_fires_on_an_unexplained_dangling_id_and_not_on_an_evicted_one(
        tmp_path, monkeypatch, capsys):
    """: an old id that is an evicted goal winner can only grow in number, so it must not
    re-fire the lane; one nothing explains still must. g-378-15187: the lane now judges the ratchet's
    output over a cached audit reading, so a STANDING reading is quiet and only drift past the
    baseline fires. Both verdicts are the lane's own _judge over the producers' own output."""
    lane = BY_NAME["displaced-id-audit"]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    quiet = _displaced_id_audit_stdout(tmp_path / "a", monkeypatch, capsys, unexplained=False)
    assert "[displaced-id-ratchet] STABLE:" in quiet and "new dangling 0" in quiet, quiet
    v = db._judge(lane, {"rc": 0, "out": quiet, "err": None, "stderr": ""})
    assert v["kind"] == "ok" and not v["detail"], (v, quiet)
    loud = _displaced_id_audit_stdout(tmp_path / "b", monkeypatch, capsys, unexplained=True)
    assert "[displaced-id-ratchet] REGRESSED:" in loud and "new dangling ids: g-g" in loud, loud
    v = db._judge(lane, {"rc": 0, "out": loud, "err": None, "stderr": ""})
    assert v["kind"] == "ok" and v["detail"], (v, loud)
    assert any("REGRESSED" in d for d in v["detail"]), v


def test_displaced_id_lane_fires_on_a_reading_the_ratchet_holds(tmp_path, monkeypatch, capsys):
    """: a reading too far under the floor neither lowers it nor reads clean."""
    out = _displaced_id_audit_stdout(tmp_path, monkeypatch, capsys, unexplained=False, floor=1000)
    assert "[displaced-id-ratchet] HELD:" in out, out
    v = db._judge(BY_NAME["displaced-id-audit"], {"rc": 0, "out": out, "err": None, "stderr": ""})
    assert v["kind"] == "ok" and any("HELD" in d for d in v["detail"]), (v, out)


# The lanes whose finding is a matching LINE and no rc, in the shape the lane prints it.
_TEXT_FIRES = {
    "abandoned-claim-check": "  RELEASABLE g-1-1 claimed_by=alpha age=300m | a title\n",
    "closed-against-own-note-check":
        "[closed-against-own-note] completed: scanned=9 with_note=8 any_marker=4 flagged(>=high)=1\n",
    "completed-not-closed-cadence": "[cnc-triage] config read failed\n",
    "displaced-id-audit": "[displaced-id-ratchet] REGRESSED: drift 1200 against baseline 1197\n",
    "dropped-field-audit": ("files_offered=9 files_parsed=9 unparseable=0 unreadable=0 "
                            "rebuilds_found=3 projections_dropped=1 live=2\n"),
    "guardrail-pair-audit": "[guardrail-pair-audit] findings=1 novel=1 adjudicated=0\n",
    "hand-command-audit": ("scanned 1 transcript(s), 99 assistant text block(s)\n"
                           "command blocks handed to the user: 2\n"),
    "l1-skew-cadence": '{"ts": "2026-11-16T00:00:00", "any_flagged": true}\n',
    "recurring-precondition-sweep": "[precondition-sweep] advanced=0 skipped_on_error=2\n",
    "scar-tissue-cadence": "[scar-tissue-check] config read failed\n",
}
_NO_FINDING_SEMANTICS = {"locus-sweep", "tree-adjudication-scan"}   # `census`: nothing to fingerprint


def test_every_lane_that_can_fire_files_a_fingerprint_with_its_finding():
    """The breadth pin. Each lane gets a run in which it HAS a finding (the sample is asserted to
    be one, so a wrong sample fails here and cannot read as a lane that files none), and the
    finding must carry `fp`. A lane added later with a text-only finding needs a sample above."""
    seen = set()
    for lane in db.LANES:
        name, spec = lane["name"], db._FINDS.get(lane["name"], {})
        if lane["hold"] or name in _NO_FINDING_SEMANTICS:
            continue
        if name == "cadence-battery":
            out, rc = json.dumps({"fired": [{"name": "fresh-eyes-cadence", "phase": "0.5e",
                                             "dispatch": "/fresh-eyes-review"}],
                                  "escalation": None}), 0
        elif name in _TEXT_FIRES:
            out, rc = _TEXT_FIRES[name], 0
        elif spec.get("rcs"):
            # A lane with rcs AND JSON keys (: check-stderr-json-merge) prints
            # JSON at its finding rc, so the sample must be a finding-state payload there
            # too — a text line would read as unparseable and the pin would fire on the
            # sample, not on the lane.
            if any(k in spec for k in JSON_KINDS) or "--json" in lane["args"] or (
                    "--output" in lane["args"] and "json" in lane["args"]):
                out, rc = json.dumps(_spec_finding_payload(spec)), spec["rcs"][0]
            else:
                out, rc = "a line the lane printed\n", spec["rcs"][0]
        else:
            out, rc = json.dumps(_spec_finding_payload(spec)), 0
        fp = _fp_of(name, out, rc=rc)
        assert fp and _FP_SHAPE.fullmatch(fp), (name, fp)
        seen.add(name)
    assert seen == {l["name"] for l in db.LANES if not l["hold"]} - _NO_FINDING_SEMANTICS


def test_the_run_report_carries_the_fingerprint_beside_the_finding(capsys):
    out = json.dumps({"scanned": 10, "drift_count": 1, "uncovered_ids": [],
                      "drifted": [{"goal_id": "g-1-1", "hours_past": 3.0}], "now": "t"})
    rep = _run(capsys, runner=Rec(responses={"defer-drift-check.sh": (0, out, None, "")}))
    found = {f["name"]: f for f in rep["findings"]}
    assert _FP_SHAPE.fullmatch(found["defer-drift-check"]["fp"])


def test_a_clean_lane_files_no_fingerprint():
    assert _judged("hand-command-audit", "scanned 1 transcript(s), 5 assistant text block(s)\n"
                   "command blocks handed to the user: 0\n")["fp"] is None


def _drift(goal="g-1-1", hours=12.5, scanned=5153, now="2026-11-16T16:00:35"):
    return json.dumps({"scanned": scanned, "drift_count": 1, "uncovered_ids": [],
                       "drifted": [{"goal_id": goal, "hours_past": hours,
                                    "classification": "x"}],
                       "on_schedule_expiry_count": 0, "on_schedule_expiry": [], "now": now})


def test_a_scan_counter_and_an_age_do_not_move_a_json_lane_fingerprint_a_new_member_does():
    """Measured: `scanned` read 5153 then 5155 on an unchanged lane, and `hours_past` grows with
    the clock. The member that crossed the line stays in the fingerprint."""
    base = _fp_of("defer-drift-check", _drift())
    assert _fp_of("defer-drift-check", _drift(hours=13.6, scanned=5155, now="2026-11-16T16:02:00")) == base
    assert _fp_of("defer-drift-check", _drift(goal="g-2-2")) != base
    audits = json.loads(_drift())
    audits.update(audits_moot=["g-9-9"], audits_kept={"held": 2},
                  retire_skipped="the ledger does not cover it (3 run(s) inside it)")
    assert _fp_of("defer-drift-check", json.dumps(audits)) == base
    audits["audits_retired"] = [{"goal_id": "g-9-9"}]
    assert _fp_of("defer-drift-check", json.dumps(audits)) != base


def _reclaim(c_goal="g-c-1", a_goals=3, scanned_at="2026-11-16T16:03:03", unknown=0):
    recs = [{"goal_id": "g-a-%d" % i, "category": "a", "defer_set_at": "t"} for i in range(a_goals)]
    recs.append({"goal_id": c_goal, "category": "c", "defer_set_at": "t"})
    if unknown:
        recs.append({"goal_id": "g-u-1", "category": "unknown"})
    return json.dumps({"scanned_at": scanned_at, "total": len(recs),
                       "by_category": {"a": a_goals, "b": 0, "c": 1, "unknown": unknown},
                       "records": recs})


def test_the_deferred_population_does_not_move_the_reclaim_audit_fingerprint_a_c_record_does():
    """The lane lists every deferred goal beside its counts and its finding reads categories c and
    unknown. A goal deferred or resumed (a, b) is not a change in that finding; a different c goal,
    or a record the lane could not classify, is."""
    base = _fp_of("reclaim-defer-audit", _reclaim())
    assert _fp_of("reclaim-defer-audit", _reclaim(a_goals=7, scanned_at="2026-11-16T17:00:00")) == base
    assert _fp_of("reclaim-defer-audit", _reclaim(c_goal="g-c-2")) != base
    assert _fp_of("reclaim-defer-audit", _reclaim(unknown=1)) != base


def _scope(files=3804, noise_lines=(10, 20), active=(), verdict="SCANNED_PARTIAL", extra_noise=0):
    rows = [{"file": "core/n%d.md" % i, "line": ln, "literal": "/n%d" % i, "tier": "prose",
             "why": "w", "context": "c"} for i, ln in enumerate(noise_lines)]
    rows += [{"file": "core/z%d.md" % i, "line": 7, "literal": "/z%d" % i, "tier": "test-fixture",
              "why": "w", "context": "c"} for i in range(extra_noise)]
    rows += [{"file": f, "line": 3, "literal": lit, "tier": "active-scope", "why": "w",
              "context": "c"} for f, lit in active]
    return json.dumps({"verdict": verdict, "files_scanned": files, "roots": ["/r"],
                       "roots_skipped": [{"root": "/w", "reason": "unset"}],
                       "non_resolving_literals": len(rows),
                       "tier_counts": {"active-scope": len(active), "prose": len(noise_lines),
                                       "test-fixture": extra_noise},
                       "findings": rows})


def test_the_scanned_inventory_does_not_move_the_scope_audit_fingerprint_an_active_literal_does():
    """Measured: 913 examined literals (each with a line number) beside the verdict. An edit that
    shifts a line, a new file, or a literal in a noise tier is the scan moving; a literal in the
    active-scope tier, or a verdict that is no longer partial, is the finding moving."""
    base = _fp_of("hardcoded-scope-audit", _scope())
    assert _fp_of("hardcoded-scope-audit",
                  _scope(files=3811, noise_lines=(14, 26, 31), extra_noise=5)) == base
    assert _fp_of("hardcoded-scope-audit", _scope(active=[("core/a.md", "/p")])) != base
    assert _fp_of("hardcoded-scope-audit", _scope(verdict="SCANNED")) != base
    one = _fp_of("hardcoded-scope-audit", _scope(active=[("core/a.md", "/p")]))
    assert _fp_of("hardcoded-scope-audit", _scope(active=[("core/b.md", "/p")])) != one


def _dropped(live=2, offered=913, rebuilds=399):
    return ("files_offered=%d files_parsed=%d unparseable=0 unreadable=0 rebuilds_found=%d "
            "projections_dropped=1 live=%d\n" % (offered, offered, rebuilds, live))


def test_a_text_lanes_counters_do_not_move_its_fingerprint_its_defining_value_does():
    base = _fp_of("dropped-field-audit", _dropped())
    assert _fp_of("dropped-field-audit", _dropped(offered=915, rebuilds=401)) == base
    assert _fp_of("dropped-field-audit", _dropped(live=3)) != base

    def hand(blocks, handed):
        return ("scanned 1 transcript(s), %d assistant text block(s)\n"
                "command blocks handed to the user: %d\n" % (blocks, handed))
    h = _fp_of("hand-command-audit", hand(7348, 2))
    assert _fp_of("hand-command-audit", hand(7391, 2)) == h
    assert _fp_of("hand-command-audit", hand(7391, 3)) != h


def test_a_flagged_member_behind_an_unchanged_header_still_moves_the_fingerprint():
    """The finding's header carries counts that moved (scanned 236 -> 238 between two passes) but the
    rows under it name WHICH goal is flagged, so a different goal behind the same count must
    reopen the finding."""
    def report(scanned, goal):
        return ("[closed-against-own-note] completed: scanned=%d with_note=%d any_marker=77 "
                "flagged(>=high)=1\n  flagged %s confidence=high\n" % (scanned, scanned - 7, goal))
    base = _fp_of("closed-against-own-note-check", report(236, "g-1-1"))
    assert _fp_of("closed-against-own-note-check", report(238, "g-1-1")) == base
    assert _fp_of("closed-against-own-note-check", report(238, "g-2-2")) != base


def _claims(releasable, hold_rows=2, scanned=2026, age=300, extra=""):
    rows = "".join("  hold       g-9-%d claimed_by=bravo age=%dm | held\n"
                   "             held because: holder session is live: carrier is %dm old\n"
                   % (i, age + 5000, age // 60) for i in range(hold_rows))
    head = ("[abandoned-claim] scanned=%d claimed_open=26 in_flight_rows=20 abandoned=%d "
            "releasable=1 carrier_held=5 threshold=180m authoritative=True dead_holder=0 "
            "dead_holder_examined=6 dead_holder_unread=0\n" % (scanned, hold_rows + 1))
    return (head + rows + "  RELEASABLE %s claimed_by=alpha age=%dm | a title\n" % (releasable, age)
            + "             holder carrier: %dm old on host-a\n" % (age // 60) + extra)


def test_the_standing_hold_rows_and_ages_do_not_move_the_claim_check_fingerprint_a_new_row_does():
    """The report lists every held claim beside the RELEASABLE / DEAD-HOLDER rows that are the
    finding. The held rows, the header counters and every age move with the fleet and the clock."""
    base = _fp_of("abandoned-claim-check", _claims("g-1-1"))
    assert _fp_of("abandoned-claim-check",
                  _claims("g-1-1", hold_rows=5, scanned=2024, age=412)) == base
    assert _fp_of("abandoned-claim-check", _claims("g-2-2")) != base
    dead = "  DEAD-HOLDER g-3-3 claimed_by=bravo age=900m | t\n"
    assert _fp_of("abandoned-claim-check", _claims("g-1-1", extra=dead)) != base


def _clobber(preserved_goal="g-1-1", superseded=2, clobbered_goal="g-2-2"):
    return ("scanned=400 manifests | narrative writes found=100 | examined=20\n"
            "snapshot agent goal field pre post verdict why\n"
            "2026-11-16T15-35-05 alpha %s progress_note 100 200 preserved\n"
            "2026-11-16T15-34-23 alpha %s outcome_note 300 10 CLOBBERED  <==\n"
            "\nCLOBBERED=1  by agent: {'alpha': 1}\n"
            "reclassified (NOT data loss, and NOT hidden): superseded=%d restored=0 rotated=1\n"
            % (preserved_goal, clobbered_goal, superseded))


def test_the_newest_writes_do_not_move_the_clobber_audit_fingerprint_a_clobbered_row_does():
    base = _fp_of("narrative-clobber-audit", _clobber(), rc=1)
    assert _fp_of("narrative-clobber-audit",
                  _clobber(preserved_goal="g-7-7", superseded=5), rc=1) == base
    assert _fp_of("narrative-clobber-audit", _clobber(clobbered_goal="g-8-8"), rc=1) != base


def test_a_keep_view_that_matches_nothing_fingerprints_the_whole_report():
    """A finding raised by rc alone has no matching line, and an empty basis would be one
    constant for every such finding."""
    view = db._text_view(keep=(r"NEVER-PRESENT",))
    assert view({"rc": 1, "text": "alpha\nbeta"}) != view({"rc": 1, "text": "alpha\ngamma"})


def test_a_json_report_printed_by_a_text_lane_is_fingerprinted_as_json_and_its_stderr_counts():
    """l1-skew-cadence prints one JSON object only when its cadence fires. Its clock must not move
    the fingerprint, and a diagnostic on stderr (which its `\\S` finding also matches) must."""
    out = lambda ts, flagged=True: json.dumps({"ts": ts, "any_flagged": flagged}) + "\n"  # noqa: E731
    base = _fp_of("l1-skew-cadence", out("2026-11-16T16:01:22"))
    assert _fp_of("l1-skew-cadence", out("2026-11-16T16:09:00")) == base
    assert _fp_of("l1-skew-cadence", out("2026-11-16T16:01:22", flagged=False)) != base
    assert _fp_of("l1-skew-cadence", out("2026-11-16T16:01:22"), stderr="wm-set failed\n") != base


def test_a_finding_read_from_a_body_cut_at_the_cap_files_no_fingerprint(monkeypatch):
    """What was cut is part of what the lane reported: a fingerprint over the prefix would
    collapse a finding whose tail changed."""
    monkeypatch.setattr(db, "_OUT_CAP", 200)
    v = _judged("abandoned-claim-check",
                "  RELEASABLE g-1-1 claimed_by=alpha age=1m | t\n" + "x" * 500)
    assert v["kind"] == "ok" and v["detail"] and v["fp"] is None


def test_a_finding_prints_unfingerprinted_when_the_ledger_helper_cannot_load(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "finding_ledger", None)   # `import finding_ledger` raises
    v = _judged("dropped-field-audit", _dropped())
    assert v["kind"] == "ok" and v["detail"] and v["fp"] is None
    rep = _run(capsys, runner=Rec(responses={
        "dropped-field-audit.py": (0, _dropped(), None, "")}))
    found = {f["name"]: f for f in rep["findings"]}
    assert "dropped-field-audit" in found and "fp" not in found["dropped-field-audit"]


def test_the_fingerprint_table_names_registered_lanes_and_well_formed_keys():
    assert set(db._FP) <= set(BY_NAME), sorted(set(db._FP) - set(BY_NAME))
    for name, cfg in db._FP.items():
        assert set(cfg) <= {"fp_ignore", "fp_view", "fp_off"}, name
        ignored = cfg.get("fp_ignore", ())
        assert isinstance(ignored, tuple) and all(isinstance(k, str) and k for k in ignored), name
        assert cfg.get("fp_view") is None or callable(cfg["fp_view"]), name
        if "fp_off" in cfg:   # an opt-out is a sentence, and a lane that opts out has no view
            assert isinstance(cfg["fp_off"], str) and len(cfg["fp_off"].split()) >= 5, name
            assert "fp_view" not in cfg and "fp_ignore" not in cfg, name


def test_a_lane_never_ignores_a_key_its_own_finding_is_read_from():
    """Ignoring the key that DEFINES a finding would collapse a finding whose defining value
    changed -- the one error the ledger exists to avoid."""
    for name, cfg in db._FP.items():
        finds = db._FINDS.get(name, {})
        defining = {part for kind in ("counts", "lists", "ids", "false", "true", "zero")
                    for k in finds.get(kind, ()) for part in k.split(".")} | {"failed"}
        assert not defining & set(cfg.get("fp_ignore", ())), (name, sorted(
            defining & set(cfg.get("fp_ignore", ()))))


@pytest.mark.parametrize("view", [db._reclaim_defer_view, db._scope_audit_view,
                                  db._text_view(keep=(r"x",), strip=(r"y",))])
def test_a_view_hands_back_a_shape_it_does_not_recognise_whole(view):
    for odd in ({"unexpected": 1}, [1, 2], "text", None):
        assert view(odd) is odd


def _unblock(candidate, scanned, eligible, resolved, parent_status):
    return json.dumps({
        "scanned": scanned, "eligible": eligible, "applied": 0, "skipped_age_uncomputable": 0,
        "archive_degraded": False, "archived_ids_resolved": resolved,
        "candidates": [{"goal_id": candidate, "parent_id": "g-2-2", "parent_status": "completed"}],
        "details": [{"goal_id": "g-4-4", "parent_status": parent_status, "reason": parent_status}]})


def _reasonless(goal, scanned, now):
    return json.dumps({"scanned": scanned, "reason_less_count": 1, "uncovered_ids": [],
                       "reason_less": [{"goal_id": goal}], "now": now})


_CENSUS = ("scanned: %d python file(s) across 3 declared testpath(s)\n"
           "newly-scanned vs the former single-testpath scope: %d file(s)\n"
           "transitive-scanned: %d writer script(s) derived at check time; %d file(s) launch one: "
           "%d hop-isolated, 0 claim isolation they lack, %d unverified (counted, not gated)\n"
           "shell-scanned: %d file(s), 0 matching\n")

# lane -> (rc, a run with a finding, the same run with ONLY what the lane's rule declares volatile
# moved, a run whose defining content differs). The lanes with a pair of their own above are not
# repeated; the test after this table fails when a rule has neither.
_MOVED = {
    "reason-less-blocked-check": (
        0, _reasonless("g-1-1", 5153, "2026-11-16T16:00:49"),
        _reasonless("g-1-1", 5155, "2026-11-16T16:02:10"),
        _reasonless("g-9-9", 5153, "2026-11-16T16:00:49")),
    "unblock-parent-status-sweep": (
        0, _unblock("g-1-1", 55, 31, 6311, "active"),
        _unblock("g-1-1", 56, 32, 6313, "completed"),
        _unblock("g-7-7", 55, 31, 6311, "active")),
    "check-tests-no-live-agent-wm": (
        1, _CENSUS % (2077, 220, 18, 28, 12, 4, 38) + "FAIL: tests/test_a.py writes working memory\n",
        _CENSUS % (2078, 221, 19, 29, 13, 5, 39) + "FAIL: tests/test_a.py writes working memory\n",
        _CENSUS % (2077, 220, 18, 28, 12, 4, 38) + "FAIL: tests/test_b.py writes working memory\n"),
    "completed-not-closed-cadence": (
        0, "[cnc-triage] config read failed\n  scanned             : 4811 non-terminal goals\n",
        "[cnc-triage] config read failed\n  scanned             : 4809 non-terminal goals\n",
        "[cnc-triage] board post failed\n  scanned             : 4811 non-terminal goals\n"),
    "displaced-id-audit": (
        0, "[displaced-id-ratchet] REGRESSED: drift 1200 (unrelated citations 1200 + new dangling 0) "
           "against baseline 1197; reading 1.0 h old\n",
        "[displaced-id-ratchet] REGRESSED: drift 1200 (unrelated citations 1200 + new dangling 0) "
        "against baseline 1197; reading 4.5 h old, refresh started\n",
        "[displaced-id-ratchet] REGRESSED: drift 1201 (unrelated citations 1201 + new dangling 0) "
        "against baseline 1197; reading 1.0 h old\n"),
    "guardrail-pair-audit": (
        0, "[guardrail-pair-audit] findings=2 novel=1 adjudicated=1\n"
           "  [near-duplicate] guard-1 guard-2 sim=0.732 tok=blocked\n",
        "[guardrail-pair-audit] findings=2 novel=1 adjudicated=1\n"
        "  [near-duplicate] guard-1 guard-2 sim=0.732 tok=before\n",
        "[guardrail-pair-audit] findings=2 novel=1 adjudicated=1\n"
        "  [near-duplicate] guard-1 guard-3 sim=0.732 tok=blocked\n"),
    "recurring-precondition-sweep": (
        0, "[precondition-sweep] DRY-RUN advanced g-1-1 (world): lastAchievedAt -> "
           "2026-11-16T16:04:38 [shelved]\n[precondition-sweep] advanced=1 skipped_on_error=1\n",
        "[precondition-sweep] DRY-RUN advanced g-1-1 (world): lastAchievedAt -> "
        "2026-11-16T16:09:41 [shelved]\n[precondition-sweep] advanced=1 skipped_on_error=1\n",
        "[precondition-sweep] DRY-RUN advanced g-1-1 (world): lastAchievedAt -> "
        "2026-11-16T16:04:38 [shelved]\n[precondition-sweep] advanced=1 skipped_on_error=2\n"),
}
_PINNED_ABOVE = {"defer-drift-check", "reclaim-defer-audit", "hardcoded-scope-audit",
                 "abandoned-claim-check", "closed-against-own-note-check", "dropped-field-audit",
                 "hand-command-audit", "narrative-clobber-audit"}


@pytest.mark.parametrize("name", sorted(_MOVED))
def test_what_a_lanes_rule_declares_volatile_does_not_move_its_fingerprint_its_content_does(name):
    rc, base, volatile, changed = _MOVED[name]
    assert len({base, volatile, changed}) == 3, "the three runs must differ for the pin to mean anything"
    fp = _fp_of(name, base, rc=rc)
    assert _fp_of(name, volatile, rc=rc) == fp
    assert _fp_of(name, changed, rc=rc) != fp


def test_every_fingerprint_rule_is_pinned_by_a_moved_pair_of_its_own():
    assert set(db._FP) == _PINNED_ABOVE | set(_MOVED), sorted(
        set(db._FP) ^ (_PINNED_ABOVE | set(_MOVED)))
