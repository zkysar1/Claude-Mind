"""Tests for the medium-tier precheck battery and the execution discriminator
it writes (g-115-7847).

The centrepiece is test_the_discriminator_is_not_vacuous, which is guard-5163's
mandatory fixture pair, not a nice-to-have. That guardrail exists because the
failure mode here is self-concealing: a discriminator added in good faith, wired,
documented and committed, that happens to take the SAME value on both branches --
so every future reader sees an instrumented counter and stops looking. The only
thing that separates a real discriminator from decoration is a fixture, and it
must drive the REAL bash meter, because a mocked meter would be testing this
test's idea of the meter rather than the meter.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

_SCRIPTS = Path(__file__).resolve().parent.parent
_METER = _SCRIPTS / "aspirations-precheck-budget-meter.sh"


def _load(stem, filename):
    spec = importlib.util.spec_from_file_location(stem, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(_SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


mb = _load("precheck_medium_battery", "precheck-medium-battery.py")


# ── the meter harness ────────────────────────────────────────────────────────

def _meter(agent_dir, *args):
    """Drive the real meter with AGENT_DIR pointed at a tmp dir.

    MIND_AGENT_DIR is _paths.sh's documented test-only override seam ("UNSET in
    production"), which is what keeps this fixture from writing into the live
    agents/ tree.
    """
    env = dict(os.environ)
    env["MIND_AGENT_DIR"] = str(agent_dir)
    env.pop("BODY_ROLE", None)
    r = subprocess.run(
        # guard-581: .as_posix(), never str(Path) — bash silently strips the
        # backslashes of a str(WindowsPath).
        [BASH, _METER.as_posix(), *args],
        capture_output=True, text=True, timeout=120, env=env,
        cwd=str(_SCRIPTS.parent.parent),
    )
    return r.returncode, r.stdout.strip()


def _summary_rows(agent_dir):
    log = Path(agent_dir) / "session" / "precheck-drops.jsonl"
    if not log.is_file():
        return []
    return [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip() and '"precheck-end"' in line
    ]


@pytest.fixture
def agent_dir(tmp_path):
    d = tmp_path / "agent"
    (d / "session").mkdir(parents=True)
    return d


# ── guard-5163: THE VACUITY TEST ─────────────────────────────────────────────

def test_the_discriminator_is_not_vacuous(agent_dir, tmp_path):
    """The two states `sweeps_ran` genuinely conflates must differ in the new field.

    Both branches model a real iteration in which the always-run tier metered
    normally. They differ ONLY in what the medium tier did:

      (i)  the lanes EXECUTED but never asked the meter for permission -- the
           hand-run case alpha measured on cc-04 ("five medium/deferrable lanes
           were run by hand and the very next meter row still read sweeps_ran=6")
      (ii) the lanes were NEVER INVOKED -- the 94.3h/208h dark window

    `sweeps_ran` cannot tell these apart, because it counts permission decisions
    and neither branch asked for one. That is the ambiguity. `tail_executed`
    counts completions reported by whatever actually ran the lane, so it must.
    """
    a_dir = agent_dir
    b_dir = tmp_path / "agent_b"
    (b_dir / "session").mkdir(parents=True)

    always_run = (
        "tree-debt-gate", "experience-archival-gate", "evolution-finalize-gate",
        "fresh-eyes-code-gate", "inbox-alert-age-check", "handoff-aging-check",
    )
    tail = ("defer-recheck", "precondition-defer-recheck", "blocker-recheck")

    # ── branch (i): tail EXECUTED, never checked ──
    _meter(a_dir, "start")
    for lane in always_run:
        _meter(a_dir, "check", lane)
    for lane in tail:
        _meter(a_dir, "executed", lane)      # ran; nobody asked permission
    _meter(a_dir, "end")

    # ── branch (ii): tail NEVER INVOKED ──
    _meter(b_dir, "start")
    for lane in always_run:
        _meter(b_dir, "check", lane)
    _meter(b_dir, "end")

    ran, never = _summary_rows(a_dir), _summary_rows(b_dir)
    assert len(ran) == 1 and len(never) == 1, (ran, never)
    ran, never = ran[0], never[0]

    # The old counter is BLIND to the difference -- this is the defect, asserted
    # rather than described. If this ever fails, the conflation is gone and the
    # discriminator may no longer be needed.
    assert ran["sweeps_ran"] == never["sweeps_ran"] == len(always_run)
    assert ran["always_run_count"] == never["always_run_count"] == len(always_run)
    assert ran["sweeps_dropped"] == never["sweeps_dropped"] == 0

    # The new field is NOT blind to it.
    assert ran["tail_executed"] == len(tail)
    assert never["tail_executed"] == 0
    assert ran["tail_executed"] != never["tail_executed"]


def test_executed_does_not_disturb_the_old_counters(agent_dir):
    """A reader comparing pre-fix rows to post-fix rows must see `sweeps_ran`
    unchanged. An `executed` marker carries decision='executed', so the run/drop
    sums cannot see it -- backward compatibility is a property of the encoding,
    and this pins it."""
    _meter(agent_dir, "start")
    _meter(agent_dir, "check", "tree-debt-gate")
    for _ in range(5):
        _meter(agent_dir, "executed", "defer-recheck")
    _meter(agent_dir, "end")

    row = _summary_rows(agent_dir)[0]
    assert row["sweeps_ran"] == 1
    assert row["sweeps_dropped"] == 0
    assert row["sweeps_executed"] == 5
    assert row["tail_executed"] == 5


def test_always_run_executions_are_excluded_from_tail_executed(agent_dir):
    """`tail_executed` answers "did the MEDIUM/DEFERRABLE tail happen?". An
    always-run lane reporting execution must not inflate it, or the field would
    read healthy on exactly the dark iterations it exists to expose."""
    _meter(agent_dir, "start")
    _meter(agent_dir, "executed", "tree-debt-gate")
    _meter(agent_dir, "executed", "handoff-aging-check")
    _meter(agent_dir, "executed", "defer-recheck")
    _meter(agent_dir, "end")

    row = _summary_rows(agent_dir)[0]
    assert row["sweeps_executed"] == 3
    assert row["tail_executed"] == 1


def test_executed_is_fail_open_with_no_session(agent_dir):
    """No `meter start` means no state file. The lane has ALREADY done its work by
    the time it reports, so the only correct failure is a silent one -- never a
    non-zero that propagates into the battery."""
    rc, _ = _meter(agent_dir, "executed", "defer-recheck")
    assert rc == 0
    assert _summary_rows(agent_dir) == []


# ── the battery ──────────────────────────────────────────────────────────────

def test_every_lane_resolves_to_the_medium_tier_in_the_meter():
    """A meter_name the meter does not recognise WARN-defaults to `medium`, which
    would be silently correct here and catastrophically wrong in the always-run
    battery (g-115-3124). Assert each name is a REAL medium arm, so the battery
    never rides the default."""
    src = _METER.read_text(encoding="utf-8")
    # Slice the MEDIUM arm exactly: between the always-run arm's echo and the
    # medium arm's own. A looser "is the name anywhere in the file" check would
    # pass for a name registered in the always-run arm, which is the one mistake
    # that actually matters here.
    after_always = src.split('echo "always-run" ;;', 1)[1]
    medium_arm = after_always.split('echo "medium" ;;', 1)[0]
    assert "aspirations-recover-recurring" in medium_arm, (
        "the arm slice is wrong — fix the test before trusting it"
    )
    for lane in mb.LANES:
        assert lane["meter_name"] in medium_arm, (
            f'{lane["meter_name"]} is not in sweep_tier()\'s medium arm — it would '
            f"WARN-default instead of being registered"
        )

    # Negative control: a name that must NOT be in the medium arm. Without it,
    # a slice that accidentally spanned the whole file would pass every assert
    # above and this test would be decoration (the guard-5163 shape, applied to
    # the test rather than to the field).
    assert "tree-debt-gate" not in medium_arm


def test_a_dropped_lane_is_reported_and_not_run():
    """The meter CAN drop a medium lane (zone_drop_rules). Honoring the drop is
    only half — a drop that vanishes from the report is guard-4093's collapse."""
    seen = []

    def runner(argv, timeout):
        seen.append(argv)
        if argv[0].endswith("budget-meter.sh") and argv[1] == "check":
            return 0, "drop", None
        return 0, "{}", None

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)

    assert len(rep["dropped"]) == len(mb.LANES)
    assert rep["executed"] == []
    assert rep["completeness"] == "partial"   # dropped => we did not look
    assert not any("defer-recheck.sh" in a[0] for a in seen)


def test_unparseable_lane_output_is_blind_never_clean():
    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run", None
        return 0, "not json at all", None

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)

    assert rep["blind"], "unparseable output must be BLIND"
    assert rep["completeness"] == "partial"
    assert rep["executed"] == [], "a lane we could not parse did not execute"


def test_execution_is_recorded_only_on_the_success_path():
    """A blind lane must not emit an `executed` record. A witness that fires for
    work that did not happen is exactly the decoration guard-5163 refuses."""
    calls = []

    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            calls.append(argv[1])
            return 0, "run", None
        return None, "", "timeout"          # every lane blind

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)

    assert "executed" not in calls
    assert rep["executed"] == []


def test_worker_body_runs_lanes_but_writes_no_meter_records(monkeypatch):
    """iteration-open._meter's ruling, inherited: the LANES are safe from either
    role, the agent-wide meter write is not."""
    monkeypatch.setenv("BODY_ROLE", "worker")
    calls = []

    def runner(argv, timeout):
        calls.append(argv[0])
        return 0, "{}", None

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)

    assert not any("budget-meter" in c for c in calls), "worker wrote the meter"
    assert any("defer-recheck.sh" in c for c in calls), "worker skipped the lanes"
    assert rep["executed"], "a worker still executes and reports its own lanes"


def test_apply_reaches_only_the_lanes_that_take_it():
    seen = []

    def runner(argv, timeout):
        if not argv[0].endswith("budget-meter.sh"):
            seen.append(argv)
        return 0, "{}", None

    mb._emit = lambda r, j: None
    mb.run(as_json=True, apply=True, lane_runner=runner)

    by_script = {a[0]: a for a in seen}
    for lane in mb.LANES:
        argv = by_script[lane["script"]]
        assert ("--apply" in argv) == lane["apply_flag"], lane["name"]


def test_recover_recurring_runs_both_sources_under_one_meter_decision():
    """The tier table calls this lane twice (world, agent). Two registry rows would
    double-count it in lanes_registered and meter it twice under one name."""
    lanes, checks = [], []

    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            if argv[1] == "check":
                checks.append(argv[2])
            return 0, "run", None
        lanes.append(argv)
        return 0, "{}", None

    mb._emit = lambda r, j: None
    mb.run(as_json=True, apply=False, lane_runner=runner)

    recover = [a for a in lanes if a[0] == "aspirations-recover-recurring.sh"]
    assert len(recover) == 2
    assert {a[-1] for a in recover} == {"world", "agent"}
    assert checks.count("aspirations-recover-recurring") == 1


def test_blocker_age_is_read_from_config_not_pinned(tmp_path, monkeypatch):
    """The tier table documents this lane as
    `--max-age-hours <config.proactive_escalation.blocker_age_hours>`. A pinned
    number diverges silently the moment anyone tunes the config, and it already
    did in the direction that hurts: the first draft of this battery hardcoded 24
    while the config said 2, which would have re-checked only blockers twelve
    times older than intended while every doc still claimed 2.
    """
    assert mb._blocker_age_hours() == "2", "live config is 2"

    seen = []

    def runner(argv, timeout):
        if not argv[0].endswith("budget-meter.sh"):
            seen.append(argv)
        return 0, "{}", None

    mb._emit = lambda r, j: None
    monkeypatch.setattr(mb, "_blocker_age_hours", lambda: "37")
    mb.run(as_json=True, apply=True, lane_runner=runner)

    argv = [a for a in seen if a[0] == "blocker-recheck.sh"][0]
    assert "37" in argv, f"config value did not reach the lane: {argv}"


def test_blocker_age_falls_back_rather_than_raising(monkeypatch):
    """This resolves at loop entry. A malformed config must degrade, never raise."""
    monkeypatch.setattr(
        mb, "PROJECT_ROOT", Path("/nonexistent-project-root-for-this-test")
    )
    assert mb._blocker_age_hours() == "2"


def test_blind_reason_carries_the_lane_stderr_tail():
    """A daemon-only wrapper fails by printing its diagnostic to STDERR with
    NOTHING on stdout and rc=1. Before g-115-8163 that stderr was discarded, so
    the BLIND reason named the JSON parser ("Expecting value: line 1 column 1")
    and never the cause -- a daemon blip and a wrapper-API break rendered
    identically (guard-2586). Measured live 2026-09-06 on
    aspirations-recover-recurring."""
    diag = "aspirations-recover-recurring.sh: daemon unreachable at /v1/aspirations"

    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run", None, ""
        return 1, "", None, diag

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)

    assert rep["blind"], "rc=1 with empty stdout must be BLIND"
    reasons = " ".join(b["reason"] for b in rep["blind"])
    assert "daemon unreachable" in reasons, (
        "the lane's own stderr must reach the BLIND reason, else the report "
        "names the parser and not the cause"
    )
    assert "unparseable output" in reasons, "the parser detail is still useful"
    assert rep["executed"] == [], "a blind lane did not execute"


def test_three_tuple_runners_still_work():
    """Injected runners predate the 4th slot. The defensive unpack must keep
    them working -- a signature change that silently breaks every existing fake
    runner would be a worse defect than the one being fixed."""
    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run", None
        return 0, "not json at all", None

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)

    assert rep["blind"], "unparseable output must still be BLIND"
    assert rep["completeness"] == "partial"


# ──  outcome 3: an uncovered-gate skip is a finding, not silence ──

def _run_with_payloads(payloads):
    """Drive the battery with a canned JSON payload per lane script (keyed by the
    script name); every other lane reports {} and the meter always says run."""
    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run", None
        return 0, json.dumps(payloads.get(argv[0], {})), None

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)
    return rep


def _defer_lane_findings(rep):
    return [f for f in rep["findings"] if f["name"] == "precondition-defer-recheck"]


def test_uncovered_gate_skips_are_a_finding_with_count_and_goal_ids():
    """Goals whose predicates ALL pass while the defer text names an untested gate
    were counted in the sweep's result and printed nowhere, so the freeze (up to
    the 120 h fail-open) was silent. The count AND the goal ids must reach the
    report."""
    rep = _run_with_payloads({"precondition-defer-recheck.sh": {
        "cleared": 0, "would_clear": [], "skipped_uncovered_gate": 2,
        "uncovered_gate_goals": ["g-374-162", "g-115-9"],
    }})
    found = _defer_lane_findings(rep)
    assert len(found) == 1
    assert found[0]["detail"] == ["uncovered_gate_goals=2: g-374-162, g-115-9"]


def test_holds_that_would_clear_are_printed_beside_the_uncovered_goals():
    """: the reader needs which held goals rest on the extra reference
    alone, so both lists reach the report."""
    rep = _run_with_payloads({"precondition-defer-recheck.sh": {
        "cleared": 0, "would_clear": [], "uncovered_gate_goals": ["g-374-162", "g-115-9"],
        "uncovered_gate_would_clear": ["g-115-9"],
    }})
    found = _defer_lane_findings(rep)
    assert found[0]["detail"] == ["uncovered_gate_goals=2: g-374-162, g-115-9",
                                  "uncovered_gate_would_clear=1: g-115-9"]


def test_no_uncovered_gate_skip_is_no_finding():
    """NEGATIVE control: an empty list must leave the lane clean, otherwise the
    finding above is noise that fires every iteration."""
    rep = _run_with_payloads({"precondition-defer-recheck.sh": {
        "cleared": 0, "would_clear": [], "skipped_uncovered_gate": 0,
        "uncovered_gate_goals": [],
    }})
    assert _defer_lane_findings(rep) == []


def test_a_long_uncovered_gate_list_is_capped_but_still_counted():
    ids = ["g-1-%d" % n for n in range(1, 13)]
    rep = _run_with_payloads({"precondition-defer-recheck.sh": {
        "cleared": 0, "would_clear": [], "uncovered_gate_goals": ids,
    }})
    found = _defer_lane_findings(rep)
    assert len(found) == 1
    assert found[0]["detail"] == [
        "uncovered_gate_goals=12: " + ", ".join(ids[:8]) + " (+4 more)"]


def test_the_ids_kind_is_registered_on_two_lanes_only():
    """`ids` is this battery's own finds kind; pin where it is used so a lane adopting it
    (or one losing it) is a deliberate edit. precheck-eval adopted it for g-115-7285: its
    finding names the flags, because a bare count hid which one mandates an action."""
    users = [l["name"] for l in mb.LANES if l["finds"].get("ids")]
    assert users == ["precheck-eval", "precondition-defer-recheck"]


# ── : the corpus-scaling lane carries a per-lane timeout override ──
#
# precondition-defer-recheck re-derives the deferred-goal population every pass,
# so its cost grows with the goal queue while the uniform 120 s cap does not:
# 64.7 s standalone on zc-07 2026-10-20, 74-180 s across the fleet's slow boxes
# as the corpus grew to ~5,000. Crossing 120 s in-battery on a loaded box
# reports BLIND — a truncation artifact of the bound, not a wrapper break, that
# reads like an unwired lane (guard-1641/2421/4093). The repair is a PER-LANE
# override mirroring precheck-always-run-battery._LANE_TIMEOUT_OVERRIDE_S
# () for the same defect class, NOT a larger global bound: a blanket
# raise would let ANY wedged lane hold loop entry open for the longer window —
# the exact cost the uniform 120 s was chosen to bound. These pins keep the fix
# per-lane, and keep the wiring honest, so it stays that way.

_OVERRIDDEN = "precondition-defer-recheck"
_WORST_MEASURED_STANDALONE_S = 180  # foxtrot, 16 live worker bodies, 2026-10-19


def _per_lane_timeouts():
    """The timeout the battery actually hands the runner, per lane script."""
    seen = {}

    def runner(argv, timeout):
        if not argv[0].endswith("budget-meter.sh"):
            seen[argv[0]] = timeout
        return 0, "{}", None

    mb._emit = lambda r, j: None
    mb.run(as_json=True, apply=False, lane_runner=runner)
    return seen


def test_uniform_default_still_bounds_every_unoverridden_lane():
    """Scope control, mirroring test_other_lanes_keep_the_uniform_default in the
    always-run sibling's suite: the repair is per-lane. A blanket global raise
    would let ANY wedged lane hold loop entry open for the longer window — the
    exact cost the uniform 120 s was chosen to bound, and the fix g-115-9897's
    pin names as the wrong one for this defect class."""
    assert mb._LANE_TIMEOUT_S == 120, (
        "the uniform default moved; this fix is meant to be a per-lane override"
    )
    assert mb._LANE_TIMEOUT_OVERRIDE_S == {_OVERRIDDEN: 240}, (
        f"unexpected override set: {sorted(mb._LANE_TIMEOUT_OVERRIDE_S)} — the "
        "override is a measured-ceiling grant for the one corpus-scaling lane; "
        "any other lane needs its own measured justification"
    )
    names = {l["name"] for l in mb.LANES}
    assert set(mb._LANE_TIMEOUT_OVERRIDE_S) <= names, (
        "an override names an unknown lane — a typo is silent, because .get() "
        "falls back to the uniform default"
    )


def test_only_the_corpus_scaling_lane_receives_the_override():
    """BEHAVIORAL pin — the one with teeth at the wiring, where a structural
    assert alone is vacuous: the timeout the runner actually receives must be
    240 for precondition-defer-recheck and the uniform 120 for every other lane
    (both 120 values assert that an UNWIRED override still keeps the others at
    the bound, so the test cannot pass by everyone getting the default)."""
    seen = _per_lane_timeouts()
    assert seen, "no lane script was handed to the runner"
    assert seen["precondition-defer-recheck.sh"] == 240, (
        "the corpus-scaling lane lost its per-lane override — on a slow or "
        "loaded box it crosses the uniform 120 s and reports BLIND again "
        "(guard-1641/2421/4093, g-115-10576)"
    )
    for script, timeout in seen.items():
        if script != "precondition-defer-recheck.sh":
            assert timeout == mb._LANE_TIMEOUT_S == 120, (
                f"{script} left the uniform bound: {timeout}s — a blanket raise "
                "would let ANY wedged lane hold loop entry open (g-115-9897's "
                "scope ruling, mirrored here)"
            )


def test_the_override_covers_the_worst_measured_standalone_run():
    """240 s is a measured ceiling (180 s worst standalone under 16 live worker
    bodies, foxtrot 2026-10-19) plus margin, not an arbitrary number: a
    retune must still leave the lane able to finish its worst measured run, or
    the BLIND returns under load. It is NOT an inner-bound ordering (no
    guard-918 analog: this lane has no inner call it must exceed — its cost IS
    the lane), and it is inert against the 180 s stage cap, which stays the
    outer guard on entry time (that half is relayed, not fixed here)."""
    assert mb._LANE_TIMEOUT_OVERRIDE_S[_OVERRIDDEN] > _WORST_MEASURED_STANDALONE_S


# ── content fingerprints for the unchanged-since ledger () ───────
# A finding carries `fp`, the hash of everything its lane reported minus keys that move
# on every run of an unchanged lane. The pins target the error that hides a CHANGED
# finding, and the two lane families that were measured to drift without changing.

def _medium_findings(payloads):
    """{finding name: finding} for one run where `payloads` maps lane script -> payload."""
    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run", None
        return 0, json.dumps(payloads.get(argv[0], {})), None

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)
    return {f["name"]: f for f in rep["findings"]}


def _precondition(reason, goal="g-9-9", scanned=4270):
    return {"would_clear": [], "cleared": 0, "scanned": scanned, "skipped_free_form": 10,
            "uncovered_gate_goals": [goal],
            "details": [{"goal_id": "g-7-7", "action": "still-blocked", "age_hours": 12.0,
                         "failing_predicates": [{"id": "pc-x", "type": "exit",
                                                 "reason": reason}]}]}


def test_a_predicate_reason_that_gains_a_cache_suffix_does_not_move_the_fingerprint():
    """Measured: `failing_predicates[].reason` read "exit 2" and then "exit 2 (cached from
    <ts>, ttl 60m)" two minutes apart on an unchanged lane. The goal ids and predicate ids
    beside it still move the fingerprint."""
    key, script = "precondition-defer-recheck", "precondition-defer-recheck.sh"
    plain = _medium_findings({script: _precondition("exit 2")})[key]
    cached = _medium_findings({script: _precondition(
        "exit 2 (cached from 2026-11-04T13:06:25, ttl 60m)", scanned=4271)})[key]
    assert plain["fp"] == cached["fp"]
    other = _medium_findings({script: _precondition("exit 2", goal="g-8-8")})[key]
    assert other["fp"] != plain["fp"]


def _starved(age, goal="g-1-4", examined=124):
    return {"file_failures": 0, "deduped": 0, "filed": [], "multiplier": 3.0,
            "stats": {"examined": examined},
            "starved": [{"goal_id": goal, "aspiration_id": "asp-1", "age_hours": age,
                         "interval_hours": 24.0, "basis_hours": 64.04,
                         "ratio": round(age / 64.04, 2),
                         "declared_ratio": round(age / 24.0, 2),
                         "selector_excess_ratio": round(age / 24.0 - 1, 2),
                         "anchor": "2026-10-16T14:30:17"}]}


def test_starved_ratios_that_grow_with_the_clock_do_not_move_the_fingerprint():
    """Measured: ratio = age_hours / basis_hours (454.6 / 64.04 = 7.1), declared_ratio =
    age_hours / interval_hours, selector_excess_ratio = declared_ratio - 1. All three are
    the age again, so they move every hour with the goal unchanged."""
    key, script = "recurring-starvation-check", "recurring-starvation-check.sh"
    a = _medium_findings({script: _starved(454.6)})[key]
    b = _medium_findings({script: _starved(463.9, examined=125)})[key]
    assert a["fp"] == b["fp"]
    assert _medium_findings({script: _starved(454.6, goal="g-2-2")})[key]["fp"] != a["fp"]


def test_the_working_set_and_its_counters_do_not_move_the_precondition_fingerprint_a_new_clearable_goal_does():
    """Measured over 31 minutes: `details` (the per-goal working set the lane's own comment
    keeps out of what counts as a finding), `eligible` and `evaluated` each grew by one goal.
    `would_clear` gaining a goal is the lane having something new to say."""
    key, script = "precondition-defer-recheck", "precondition-defer-recheck.sh"
    base = dict(_precondition("exit 2"), eligible=42, evaluated=32)
    grown = dict(base, eligible=43, evaluated=33, details=base["details"] + [
        {"goal_id": "g-8-8", "action": "still-blocked", "age_hours": 1.0}])
    fp = lambda payload: _medium_findings({script: payload})[key]["fp"]   # noqa: E731
    assert fp(grown) == fp(base)
    assert fp(dict(grown, would_clear=["g-353-44"])) != fp(base)


def test_precheck_eval_names_its_flags_so_a_mandated_one_does_not_read_as_a_count():
    """ / guard-7335: `flags=2` was byte-identical for a flag that mandates an action
    (`temp-pressure:temp_drain_stalled` = invoke /drain-temp THIS iteration) and a report-only
    one, and the mandated one was disposed as a standing no-op. The finding now names them."""
    flags = ["consolidation:stalled_aspirations", "temp-pressure:temp_drain_stalled"]
    got = _medium_findings({"precheck-eval.sh": {"flags": flags, "results": {}}})
    assert got["precheck-eval"]["detail"] == [
        "flags=2: consolidation:stalled_aspirations, temp-pressure:temp_drain_stalled"]
    many = ["f-%d" % i for i in range(mb._IDS_SHOWN + 3)]
    shown = _medium_findings({"precheck-eval.sh": {"flags": many, "results": {}}}
                             )["precheck-eval"]["detail"][0]
    assert shown.endswith("(+3 more)") and "f-%d" % (mb._IDS_SHOWN - 1) in shown
    assert "f-%d" % mb._IDS_SHOWN not in shown, "the cap is named, never silent"


def test_precheck_eval_is_never_fingerprinted_so_a_mandated_flag_cannot_read_as_settled():
    """guard-7335: `temp-pressure:temp_drain_stalled` means invoke /drain-temp THIS iteration.
    A no-op recorded against it would read as settled on the entries after while the flag
    stands, so the lane files no fingerprint at all and its finding prints in full every
    entry -- the behaviour before the ledger. What would change this is g-115-7285
    classifying the flags into those that hold and those that call for action."""
    got = _medium_findings({"precheck-eval.sh": {"flags": ["temp-pressure:temp_drain_stalled"],
                                                 "results": {}}})
    assert list(got) == ["precheck-eval"], "the finding itself still fires"
    assert "fp" not in got["precheck-eval"]


def test_an_opt_out_is_a_sentence_and_carries_no_dead_fingerprint_config():
    """`fp_off` is the only record of the choice, so it must say why; a lane that opts out
    has no use for a view or an ignore list, and one left behind would read as live."""
    opted = [lane for lane in mb.LANES if "fp_off" in lane]
    assert [lane["name"] for lane in opted] == ["precheck-eval"]
    for lane in opted:
        assert isinstance(lane["fp_off"], str) and len(lane["fp_off"].split()) >= 5, lane["name"]
        assert "fp_view" not in lane and "fp_ignore" not in lane, lane["name"]


def test_a_lane_view_is_callable_when_present():
    for lane in mb.LANES:
        assert lane.get("fp_view") is None or callable(lane["fp_view"]), lane["name"]


def test_each_variant_of_a_lane_is_fingerprinted_under_its_own_name():
    def runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run", None
        if argv[0] == "aspirations-recover-recurring.sh":
            src = argv[argv.index("--source") + 1]
            return 0, json.dumps({"recovered": 1, "goals": [{"goal_id": "g-%s" % src}]}), None
        return 0, "{}", None

    rep = {}
    mb._emit = lambda r, j: rep.update(r)
    mb.run(as_json=True, apply=False, lane_runner=runner)
    got = {f["name"]: f.get("fp") for f in rep["findings"]}
    assert set(got) == {"aspirations-recover-recurring --source world",
                        "aspirations-recover-recurring --source agent"}
    assert all(got.values()) and len(set(got.values())) == 2


def test_a_lane_never_ignores_a_key_its_own_finding_is_read_from():
    """Ignoring the key that DEFINES a finding would collapse a finding whose defining
    value changed -- the one error the ledger exists to avoid."""
    for lane in mb.LANES:
        ignored = lane.get("fp_ignore", ())
        assert isinstance(ignored, tuple) and all(isinstance(k, str) and k for k in ignored), \
            lane["name"]
        finds = lane["finds"]
        defining = {k for spec in ("counts", "lists", "false", "ids") for k in finds.get(spec, ())}
        defining.add("failed")
        assert not defining & set(ignored), (lane["name"], sorted(defining & set(ignored)))


def test_a_finding_prints_unfingerprinted_when_the_ledger_helper_cannot_load(monkeypatch):
    monkeypatch.setitem(sys.modules, "finding_ledger", None)   # `import finding_ledger` raises
    got = _medium_findings({"precondition-defer-recheck.sh": _precondition("exit 2")})
    assert list(got) == ["precondition-defer-recheck"] and "fp" not in got["precondition-defer-recheck"]
