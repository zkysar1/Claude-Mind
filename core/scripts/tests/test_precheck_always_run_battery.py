"""Tests for core/scripts/precheck-always-run-battery.py ().

THE CENTREPIECE IS THE BLIND-LANE BRANCH, not the happy path. A findings-only
battery earns its keep by staying quiet, and the failure mode of "quiet" is that
a lane which could not be READ renders identically to a lane with nothing to
report. That is guard-4093: "a zero with ANY blind lane is UNREACHABLE, not
EMPTY." Four tests here exist solely to pin that a partially-blind run can never
print, or JSON-report, an all-clear:

    test_any_blind_lane_makes_completeness_partial
    test_one_reachable_clean_lane_cannot_outvote_a_blind_one   <- the ANY-vs-ALL bug
    test_blind_run_with_no_findings_does_not_say_clean
    test_unparseable_output_is_blind_not_clean

test_one_reachable_clean_lane_cannot_outvote_a_blind_one is the discrimination
test (guard-1943): it fails against the NATURAL aggregator ("if ALL lanes blind
-> unreachable"), which looks correct and is the exact shape guard-4093 was
written about. Without it the other three would pass against the buggy form.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_precheck_always_run_battery.py -q
"""

import importlib.util
import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_MOD_PATH = os.path.join(os.path.dirname(_HERE), "precheck-always-run-battery.py")
_spec = importlib.util.spec_from_file_location("precheck_always_run_battery", _MOD_PATH)
bat = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bat)


# --------------------------------------------------------------------------
# fake lane runner
# --------------------------------------------------------------------------

def make_runner(payloads, blind=(), calls=None):
    """(argv, timeout) -> (rc, stdout, err), driven by a {script: payload} map.

    `blind` names scripts that cannot be run at all (timeout / spawn failure).
    Meter calls are answered generically so a test never has to model them.
    """
    def _runner(argv, timeout):
        if calls is not None:
            calls.append(list(argv))
        script = argv[0]
        if script.endswith("budget-meter.sh"):
            return 0, "run\n", None
        if script in blind:
            return None, "", f"{script}: simulated spawn failure"
        body = payloads.get(script, {})
        if isinstance(body, str):        # raw (possibly non-JSON) stdout
            return 0, body, None
        return 0, json.dumps(body), None
    return _runner


def _clean_payloads():
    """Every lane reporting genuinely nothing."""
    return {
        "inbox-alert-age-check.sh": {"candidate_count": 0, "failed": []},
        "user-blocker-escalation-check.sh": {"all_clear": True},
        "dependency-timeout-check.sh": {
            "candidates": [], "escalated": [], "needs_user_notification": [], "failed": []
        },
        "handoff-aging-check.sh": {"candidate_count": 0, "failed": []},
        "completed-not-closed-slate.sh": {"slate": []},
        "world-script-crlf-check.sh": {"offenders": [], "failed": []},
    }
    # DECLARE EVERY LANE HERE. make_runner does `payloads.get(script, {})`, so an
    # undeclared lane is handed {} -- which parses, yields no findings, and joins
    # the clean count for free. A new lane that forgets this row reads GREEN in
    # every test below without a single assertion covering it ().


def _report(capsys, **kw):
    """Run in --json mode and return the parsed report."""
    kw.setdefault("as_json", True)
    rc = bat.run(**kw)
    assert rc == 0, "the battery must ALWAYS exit 0 — it may never block the loop"
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


# --------------------------------------------------------------------------
# guard-4093 — the blind-lane branch
# --------------------------------------------------------------------------

def test_any_blind_lane_makes_completeness_partial(capsys):
    r = _report(capsys, lane_runner=make_runner(_clean_payloads(),
                                                blind={"handoff-aging-check.sh"}))
    assert r["completeness"] == "partial"
    assert [b["name"] for b in r["blind"]] == ["handoff-aging-check"]


def test_one_reachable_clean_lane_cannot_outvote_a_blind_one(capsys):
    """DISCRIMINATION (guard-1943): fails against the NATURAL aggregator.

    Four of five lanes are blind and the ONE reachable lane reports nothing. The
    wrong-but-natural rule ("elif ALL lanes unreachable -> unreachable") sees a
    reachable lane and downgrades the whole run to a clean zero. guard-4093's
    rule is ANY, not ALL. If this test ever passes while the other three fail,
    the aggregator has been rewritten into exactly the bug.
    """
    blind = {
        "inbox-alert-age-check.sh", "user-blocker-escalation-check.sh",
        "dependency-timeout-check.sh", "handoff-aging-check.sh",
    }
    r = _report(capsys, lane_runner=make_runner(_clean_payloads(), blind=blind))
    assert len(r["blind"]) == 4
    assert r["findings"] == []
    assert r["completeness"] == "partial", (
        "one reachable empty lane must NOT outvote four blind ones — this is the "
        "ALL-vs-ANY collapse guard-4093 documents"
    )


def test_blind_run_with_no_findings_does_not_say_clean(capsys):
    """The human line is where the collapse would actually mislead a reader."""
    bat.run(as_json=False, lane_runner=make_runner(_clean_payloads(),
                                                   blind={"dependency-timeout-check.sh"}))
    out = capsys.readouterr().out
    assert "NO FINDINGS REACHED" in out
    assert "UNREACHABLE, not clean" in out
    assert "lanes clean" not in out, "a partially-blind run must never read as all-clear"


def test_unparseable_output_is_blind_not_clean(capsys):
    """A lane whose shape changed has not been READ, whatever its exit code."""
    p = _clean_payloads()
    p["inbox-alert-age-check.sh"] = "not json at all\n"
    r = _report(capsys, lane_runner=make_runner(p))
    assert [b["name"] for b in r["blind"]] == ["inbox-alert-age-check"]
    assert r["completeness"] == "partial"
    assert "unparseable" in r["blind"][0]["reason"]


def test_json_array_body_is_blind_not_clean(capsys):
    """Valid JSON of the WRONG TYPE is still unread. `json.loads` succeeds on a
    list, and `.get` would then explode or silently return nothing."""
    p = _clean_payloads()
    p["handoff-aging-check.sh"] = "[]"
    r = _report(capsys, lane_runner=make_runner(p))
    assert [b["name"] for b in r["blind"]] == ["handoff-aging-check"]


def test_fully_clean_run_says_clean(capsys):
    """The positive control for all of the above: with nothing blind, a clean run
    IS allowed to say so. Without this, the blind-lane tests could be satisfied by
    a battery that never says 'clean' at all."""
    r = _report(capsys, lane_runner=make_runner(_clean_payloads()))
    assert r["completeness"] == "complete"
    assert r["status"] == "clean"
    assert r["findings"] == []
    bat.run(as_json=False, lane_runner=make_runner(_clean_payloads()))
    # Count is DERIVED, never literal: a literal here is the same
    # hand-maintained-enumeration trap this suite exists to catch (guard-1969),
    # and it broke the moment a sixth lane was registered ().
    assert f"all {len(bat.LANES)} lanes clean" in capsys.readouterr().out


# --------------------------------------------------------------------------
# findings extraction
# --------------------------------------------------------------------------

def test_each_finds_spec_type_fires(capsys):
    """counts / lists / false — one lane per spec kind, so a broken branch cannot
    hide behind another."""
    p = _clean_payloads()
    p["inbox-alert-age-check.sh"] = {"candidate_count": 4, "failed": []}      # counts
    p["dependency-timeout-check.sh"] = {                                       # lists
        "candidates": [1, 2], "escalated": [], "needs_user_notification": [], "failed": []
    }
    p["user-blocker-escalation-check.sh"] = {"all_clear": False}               # false
    r = _report(capsys, lane_runner=make_runner(p))
    got = {f["name"]: f["detail"] for f in r["findings"]}
    assert got["inbox-alert-age-check"] == ["candidate_count=4"]
    assert got["dependency-timeout-check"] == ["candidates=2"]
    assert got["user-blocker-escalation-check"] == ["all_clear=False"]
    assert r["status"] == "findings"
    assert r["completeness"] == "complete", "findings and blindness are ORTHOGONAL"


def test_all_clear_true_is_not_a_finding(capsys):
    """The `false` spec must fire on False ONLY — a True flag is the healthy case.
    Testing truthiness instead would invert this lane permanently."""
    p = _clean_payloads()
    p["user-blocker-escalation-check.sh"] = {"all_clear": True}
    r = _report(capsys, lane_runner=make_runner(p))
    assert r["findings"] == []


def test_missing_key_is_not_a_finding(capsys):
    """An absent key is not a zero and not a finding — it must not fire, and it
    must not crash."""
    p = _clean_payloads()
    p["inbox-alert-age-check.sh"] = {}
    r = _report(capsys, lane_runner=make_runner(p))
    assert r["findings"] == []


def test_failed_list_is_universally_a_finding(capsys):
    """Every lane carries `failed`; a lane that half-worked is never clean, even
    when its own finding keys are all zero."""
    p = _clean_payloads()
    p["handoff-aging-check.sh"] = {"candidate_count": 0, "failed": ["boom"]}
    r = _report(capsys, lane_runner=make_runner(p))
    assert [f["detail"] for f in r["findings"]] == [["failed=1"]]


# --------------------------------------------------------------------------
# registry invariants
# --------------------------------------------------------------------------

def test_meter_name_is_not_derived_from_script_name():
    """The  trap, pinned. 0.5g.7's meter sweep is
    `completed-not-closed-drain` while its script is `completed-not-closed-slate.sh`.
    A registry that derived one from the other would miss the meter's sweep_tier()
    case arm, WARN-default to `medium`, and make an always-run lane DROPPABLE in a
    tight zone — silently."""
    lane = [l for l in bat.LANES if l["script"] == "completed-not-closed-slate.sh"][0]
    assert lane["meter_name"] == "completed-not-closed-drain"
    assert lane["meter_name"] != lane["script"].replace(".sh", "")


def test_every_lane_is_metered(capsys):
    """The meter call is telemetry, not a gate (always-run never drops) — which is
    exactly why it is easy to drop by accident and worth pinning."""
    calls = []
    bat.run(as_json=True, lane_runner=make_runner(_clean_payloads(), calls=calls))
    metered = {c[2] for c in calls if c[0].endswith("budget-meter.sh") and c[1] == "check"}
    assert metered == {l["meter_name"] for l in bat.LANES}


def test_report_only_lane_never_receives_apply(capsys):
    """completed-not-closed-slate has NO --apply and must never be handed one:
    argparse would refuse it and the lane would go blind on every applied run."""
    calls = []
    bat.run(as_json=True, apply=True,
            lane_runner=make_runner(_clean_payloads(), calls=calls))
    slate = [c for c in calls if c[0] == "completed-not-closed-slate.sh"][0]
    assert "--apply" not in slate
    assert "--json" in slate


def test_apply_reaches_every_lane_that_declares_it(capsys):
    """The complement of the test above — if --apply stopped propagating, the
    loop's escalation lanes would become silent no-ops with no error anywhere.

    ANCHORED BY NAME, NOT BY COUNT. This read ``len(applied) == 4`` until a fifth
    apply-lane was registered (sidecar-inbound-drain, g-369-31) and went red on an
    addition it had no business objecting to — the spelled-out count the module
    docstring one file over explicitly warns about, in the test that was supposed
    to be watching for drift.

    The exact-equality line STAYS (guard-3948: an exact-equality test is what
    catches the entry you missed). The count is replaced rather than merely
    deleted because equality against a comprehension over the same table is
    tautological — it restates the source and would pass just as happily if every
    lane lost ``apply_flag`` at once (guard-1836: a coverage assertion has zero
    discriminating power against over-matching). The named subset is the part with
    teeth, and unlike a count it survives every future registration."""
    calls = []
    bat.run(as_json=True, apply=True,
            lane_runner=make_runner(_clean_payloads(), calls=calls))
    applied = {c[0] for c in calls if "--apply" in c}
    assert applied == {l["script"] for l in bat.LANES if l["apply_flag"]}
    assert applied >= {"inbox-alert-age-check.sh", "user-blocker-escalation-check.sh",
                       "dependency-timeout-check.sh", "handoff-aging-check.sh"}


def test_mode_is_always_reported(capsys):
    """Dry-run is the default, so the mode must be visible on EVERY report — a
    reader must never mistake a dry-run for a real escalation pass."""
    assert _report(capsys, lane_runner=make_runner(_clean_payloads()))["mode"] == "dry_run"
    assert _report(capsys, apply=True,
                   lane_runner=make_runner(_clean_payloads()))["mode"] == "apply"


def test_uncovered_lanes_are_named_in_the_report(capsys):
    """The battery's lane count must never be read as "the whole always-run tier". The four
    sentinel-dispatched rows have no standalone script and are deliberately not
    run here; naming them is what keeps the split visible instead of inferred
    (guard-1760: a runner that reports only what it ran reads as total coverage)."""
    r = _report(capsys, lane_runner=make_runner(_clean_payloads()))
    names = {u["name"] for u in r["uncovered"]}
    assert names == {"tree-debt-gate", "experience-archival-gate",
                     "evolution-finalize-gate", "fresh-eyes-code-gate"}
    assert all(u["dispatched_by"] == "precheck-sentinel-battery.sh" for u in r["uncovered"])


def test_registry_lane_names_are_unique():
    assert len({l["name"] for l in bat.LANES}) == len(bat.LANES)


@pytest.mark.parametrize("field", ["name", "phase", "meter_name", "script", "finds"])
def test_every_lane_declares_every_required_field(field):
    for lane in bat.LANES:
        assert field in lane, f"{lane.get('name')} is missing {field!r}"


# --------------------------------------------------------------------------
# fail-open
# --------------------------------------------------------------------------

def test_runner_exception_does_not_propagate(capsys):
    """A lane runner that RAISES (rather than returning an err) must not take the
    loop entry down with it."""
    def exploding(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run", None
        raise RuntimeError("detonate")
    with pytest.raises(RuntimeError):
        bat.run(as_json=True, lane_runner=exploding)   # run() itself propagates...
    # ...and main()'s wrapper is what converts it to a fail-open exit 0.
    argv_backup = sys.argv[:]
    sys.argv = ["precheck-always-run-battery.py", "--json"]
    try:
        real_run = bat.run
        bat.run = lambda **kw: (_ for _ in ()).throw(RuntimeError("detonate"))
        assert bat.main() == 0
        out = capsys.readouterr().out.strip().splitlines()[-1]
        assert json.loads(out)["error"].startswith("battery_failed:")
    finally:
        bat.run = real_run
        sys.argv = argv_backup


# --------------------------------------------------------------------------
# content fingerprints for the unchanged-since ledger ()
# --------------------------------------------------------------------------
# A finding carries `fp`, the hash of everything its lane reported minus keys that move
# on every run of an unchanged lane. iteration-open prints a finding whose fp still
# matches a recorded disposition as one UNCHANGED row, so the error to pin is the one
# that hides a CHANGED finding: an equal count over different members, and a lane that
# ignores the key its own finding is read from.

def _dependency(candidates, scanned=20, age=36.0, prose=316):
    return {"candidates": candidates, "escalated": [], "needs_user_notification": [],
            "failed": [], "scanned": scanned, "prose_only_dependencies": {"count": prose},
            "skipped_below_threshold": [{"goal_id": "g-9-9", "age_hours": age}],
            "skipped_cooldown": []}


def _dependency_run(capsys, **kw):
    p = _clean_payloads()
    p["dependency-timeout-check.sh"] = _dependency(**kw)
    return _report(capsys, lane_runner=make_runner(p))["findings"][0]


def test_a_finding_carries_a_fingerprint_that_is_stable_for_an_identical_payload(capsys):
    first = _dependency_run(capsys, candidates=[{"goal_id": "g-1-1", "age_hours": 40.0}])
    assert first["fp"] and len(first["fp"]) == 16
    assert _dependency_run(capsys, candidates=[{"goal_id": "g-1-1", "age_hours": 40.0}])["fp"] \
        == first["fp"]


def test_the_fingerprint_moves_with_the_members_behind_an_equal_count(capsys):
    """candidates=1 both times: the case a count-only detail line cannot tell apart."""
    one = _dependency_run(capsys, candidates=[{"goal_id": "g-1-1"}])
    other = _dependency_run(capsys, candidates=[{"goal_id": "g-2-2"}])
    assert one["detail"] == other["detail"] == ["candidates=1"]
    assert one["fp"] != other["fp"]


def test_ages_and_the_lanes_scope_counters_do_not_move_the_fingerprint(capsys):
    """Everything that differs below is clock or scan volume: two goals aged an hour and a
    half, a larger scan, a larger prose-only tally. None is the lane's state."""
    a = _dependency_run(capsys, candidates=[{"goal_id": "g-1-1", "age_hours": 40.0}],
                        scanned=20, age=36.0, prose=316)
    b = _dependency_run(capsys, candidates=[{"goal_id": "g-1-1", "age_hours": 41.5}],
                        scanned=21, age=37.5, prose=317)
    assert a["fp"] == b["fp"]


def test_a_key_nobody_listed_still_moves_the_fingerprint(capsys):
    """`fp_ignore` is a deny-list on purpose: forgetting a key makes a finding print in
    full (the old behaviour), never hide."""
    p = _clean_payloads()
    p["dependency-timeout-check.sh"] = dict(_dependency([{"goal_id": "g-1-1"}]), unlisted=1)
    a = _report(capsys, lane_runner=make_runner(p))["findings"][0]["fp"]
    p["dependency-timeout-check.sh"] = dict(_dependency([{"goal_id": "g-1-1"}]), unlisted=2)
    assert _report(capsys, lane_runner=make_runner(p))["findings"][0]["fp"] != a


def test_a_lane_never_ignores_a_key_its_own_finding_is_read_from():
    """Ignoring the key that DEFINES a finding would collapse a finding whose defining
    value changed -- the one error the ledger exists to avoid. Structural, so a future
    `fp_ignore` edit cannot reintroduce it without failing here."""
    for lane in bat.LANES:
        ignored = lane.get("fp_ignore", ())
        assert isinstance(ignored, tuple) and all(isinstance(k, str) and k for k in ignored), \
            lane["name"]
        finds = lane["finds"]
        defining = {k for spec in ("counts", "lists", "false", "ids") for k in finds.get(spec, ())}
        defining.add("failed")
        assert not defining & set(ignored), (lane["name"], sorted(defining & set(ignored)))


def _user_blocker(waiting=("g-1-1", "g-2-2"), actions=None, due=False, hours_since=18.8,
                  stalled_open_hours=16.1, stalled_moved=False, delivery_ok=None):
    """The shape user-blocker-escalation-check printed on the probe box, trimmed."""
    results = [{"goal_id": g, "age_hours": 80.0, "age_field": "created_at",
                "aspiration_id": "asp-1", "shape": "agent-user",
                "action": (actions or {}).get(g, "would_wait")} for g in waiting]
    return {
        "agent": "alpha", "now": "2026-11-04T13:05:34", "cadence_hours": 72.0,
        "stalled_detector_findings": [{"finding_id": "g-3-3", "subject_id": "g-4-4",
                                       "status": "pending", "open_hours": stalled_open_hours,
                                       "stamp_moved": stalled_moved}],
        "schedule": {"due": due, "reason": "within_cadence", "read_ok": True,
                     "hours_since_last_digest": hours_since,
                     "hours_until_next": round(72.0 - hours_since, 1)},
        "dry_run": True, "predicate_loaded": True,
        "population": {"user_participant": len(waiting), "human_blocked_defer": 34,
                       "human_blocked_only": 5, "human_blocked_predicate_loaded": True,
                       "owner_decided_predicate_loaded": True},
        "scanned": len(waiting) + 5, "eligible": len(waiting), "applied": 0, "all_clear": False,
        "delivery": {"attempted": False, "shape": None, "ok": delivery_ok, "detail": None,
                     "board": None, "board_ok": None},
        "skipped": {"deliberate": 1, "owner_decided": 3}, "owner_decided_parks": [],
        "unknown_age": 0, "results": results,
    }


def _user_blocker_fp(capsys, **kw):
    p = _clean_payloads()
    p["user-blocker-escalation-check.sh"] = _user_blocker(**kw)
    return _report(capsys, lane_runner=make_runner(p))["findings"][0]["fp"]


def test_a_goal_joining_the_waiting_list_and_the_clock_do_not_move_the_user_blocker_fingerprint(
        capsys):
    """Measured over 31 minutes on a lane whose verdict never changed ('not due, within
    cadence, every goal would wait'): one more goal routed to the user, three population
    counters, the scan size, both of the schedule's hour counters and every stall finding's
    open_hours all moved. The finding is `all_clear == False`; this is not a change to it."""
    base = _user_blocker_fp(capsys)
    assert base == _user_blocker_fp(
        capsys, waiting=("g-1-1", "g-2-2", "g-9-9"), hours_since=19.3, stalled_open_hours=16.6)


def test_a_digest_falling_due_or_a_goal_changing_action_moves_the_user_blocker_fingerprint(capsys):
    """The other half: everything the view keeps is a decision. A reducer who dispositioned
    'not due' must see the entry where it IS due, where a goal would escalate or failed to,
    where delivery went wrong, or where a stall finding changed."""
    base = _user_blocker_fp(capsys)
    assert _user_blocker_fp(capsys, due=True) != base
    assert _user_blocker_fp(capsys, actions={"g-1-1": "would_escalate"}) != base
    assert _user_blocker_fp(capsys, actions={"g-1-1": "failed"}) != base
    assert _user_blocker_fp(capsys, delivery_ok=False) != base
    assert _user_blocker_fp(capsys, stalled_moved=True) != base


def test_the_user_blocker_view_reduces_the_list_to_its_actions_and_returns_odd_shapes_whole():
    assert bat._user_blocker_fp_view(
        {"x": 1, "results": [{"action": "would_wait"}, {"action": "would_wait"},
                             {"action": "failed"}, "odd"]}
    ) == {"x": 1, "results": ["?", "failed", "would_wait"]}
    for odd in ({"results": "not-a-list"}, {}, [], None, "text"):
        assert bat._user_blocker_fp_view(odd) is odd, odd


def test_a_lane_view_is_callable_when_present():
    for lane in bat.LANES:
        assert lane.get("fp_view") is None or callable(lane["fp_view"]), lane["name"]


def test_a_finding_prints_unfingerprinted_when_the_ledger_helper_cannot_load(capsys, monkeypatch):
    """Fail-open, and visibly so downstream: no fingerprint means no collapse, which is
    exactly the behaviour that existed before the ledger."""
    monkeypatch.setitem(sys.modules, "finding_ledger", None)   # `import finding_ledger` raises
    p = _clean_payloads()
    p["inbox-alert-age-check.sh"] = {"candidate_count": 4, "failed": []}
    r = _report(capsys, lane_runner=make_runner(p))
    assert [f["name"] for f in r["findings"]] == ["inbox-alert-age-check"]
    assert "fp" not in r["findings"][0]


# --------------------------------------------------------------------------
# the HOLDING class (): a finding that is a mechanism working as designed
# --------------------------------------------------------------------------
# Narrowing what alerts is the silent direction (guard-3351), so each predicate is pinned both
# ways: the benign payload the lane really printed holds, and a payload carrying ONE genuine
# action does not. The second half is the half that matters.

def _cand(on_cooldown=True, **kw):
    return {"goal_id": "g-1-1", "age_hours": 120.0, "on_cooldown": on_cooldown, **kw}


def _only_finding(capsys, script, payload):
    p = _clean_payloads()
    p[script] = payload
    r = _report(capsys, lane_runner=make_runner(p))
    assert len(r["findings"]) == 1, r["findings"]
    return r["findings"][0]


def test_handoffs_that_are_all_in_cooldown_hold_and_the_finding_itself_is_unchanged(capsys):
    cands = [_cand(mis_routed=False, lane={"verdict": "in-lane"}), _cand()]
    f = _only_finding(capsys, "handoff-aging-check.sh", {
        "candidate_count": 2, "candidates": cands, "failed": [], "fired": [], "rerouted": [],
        "lane_split": {"registry_readable": True, "mis_routed_count": 0}})
    assert f["detail"] == ["candidate_count=2"], "holding never rewrites what the lane found"
    assert f["holding"] == "2 aged handoff(s), every one already escalated and in its cooldown"
    assert f["fp"], "it keeps its fingerprint: the class is orthogonal to the ledger"


@pytest.mark.parametrize("payload", [
    {"candidate_count": 2, "candidates": [_cand(), _cand(False)]},
    {"candidate_count": 1, "candidates": [{"goal_id": "g-1-1", "age_hours": 120.0}]},
    {"candidate_count": 1, "candidates": [_cand("yes")]},
    {"candidate_count": 3, "candidates": [_cand(), _cand()]},
    {"candidate_count": 1, "candidates": [_cand(mis_routed=True)]},
    {"candidate_count": 1, "candidates": [_cand()], "lane_split": {"mis_routed_count": 1}},
    {"candidate_count": 1, "candidates": [_cand()], "fired": ["g-1-1"]},
    {"candidate_count": 1, "candidates": [_cand()], "rerouted": ["g-1-1"]},
    {"candidate_count": 1, "candidates": [_cand()], "failed": [{"goal_id": "g-1-1"}]},
    {"candidate_count": 1},
], ids=["one-off-cooldown", "no-cooldown-key", "truthy-not-true", "list-shorter-than-count",
        "mis-routed-row", "mis-routed-split", "fired-this-run", "rerouted-this-run",
        "lane-failed", "no-candidate-list"])
def test_a_handoff_finding_with_any_genuine_action_still_counts(capsys, payload):
    f = _only_finding(capsys, "handoff-aging-check.sh", {"failed": [], **payload})
    assert "holding" not in f, f


def test_alerts_that_are_all_in_cooldown_hold_and_one_that_is_not_counts(capsys):
    held = _only_finding(capsys, "inbox-alert-age-check.sh", {
        "candidate_count": 2, "candidates": [_cand(), _cand()], "fired": [], "failed": []})
    assert held["holding"] == "2 aged alert(s), every one already escalated and in its cooldown"
    for extra in ({"candidates": [_cand(), _cand(False)]}, {"fired": ["g-1-1"]}):
        payload = {"candidate_count": 2, "candidates": [_cand(), _cand()], "failed": [], **extra}
        assert "holding" not in _only_finding(capsys, "inbox-alert-age-check.sh", payload), extra


def test_a_digest_that_is_not_due_holds_and_names_when_it_falls_due(capsys):
    f = _only_finding(capsys, "user-blocker-escalation-check.sh", _user_blocker(hours_since=68.2))
    assert f["detail"] == ["all_clear=False"]
    assert f["holding"] == "no digest is due (within_cadence; next in 3.8 h)"


@pytest.mark.parametrize("make", [
    lambda: _user_blocker(due=True, actions={"g-1-1": "would_escalate"}),
    lambda: _user_blocker(actions={"g-1-1": "escalated"}),
    lambda: _user_blocker(actions={"g-1-1": "failed"}),
    lambda: {**_user_blocker(), "schedule": {**_user_blocker()["schedule"], "read_ok": False}},
    lambda: {**_user_blocker(), "schedule": {**_user_blocker()["schedule"], "due": None}},
    lambda: {k: v for k, v in _user_blocker().items() if k != "schedule"},
    lambda: {**_user_blocker(), "results": None},
    lambda: {**_user_blocker(), "results": ["would_wait"]},
    lambda: {**_user_blocker(), "failed": [{"goal_id": "g-1-1"}]},
], ids=["digest-due-with-an-escalating-row", "row-escalated", "row-failed",
        "schedule-unreadable", "due-unknown", "no-schedule", "no-results", "results-not-rows",
        "lane-failed"])
def test_a_user_blocker_finding_with_a_digest_due_or_a_failure_still_counts(capsys, make):
    f = _only_finding(capsys, "user-blocker-escalation-check.sh", make())
    assert "holding" not in f, f


def _dependency_held(routes, **extra):
    cands = [{"goal_id": "g-%d-1" % i, "age_hours": 175.0, "route": r,
              "owner_decided_ref": "msg-1" if r == "skip_owner_decided" else None}
             for i, r in enumerate(routes)]
    return {**_dependency(cands), "blocked_view_measured": True, **extra}


def test_dependencies_all_under_an_owner_decided_park_hold(capsys):
    f = _only_finding(capsys, "dependency-timeout-check.sh",
                      _dependency_held(["skip_owner_decided", "skip_owner_decided"]))
    assert f["detail"] == ["candidates=2"]
    assert f["holding"] == ("2 dependency candidate(s), every one under a declared "
                            "owner-decided park")


@pytest.mark.parametrize("payload", [
    _dependency_held(["skip_owner_decided", "notify_user"]),
    _dependency_held(["skip_owner_decided", "boost_root"]),
    _dependency_held(["skip_owner_decided", "log_only"]),
    _dependency_held(["skip_owner_decided"], escalated=[{"goal_id": "g-9-9"}]),
    _dependency_held(["skip_owner_decided"], needs_user_notification=[{"goal_id": "g-9-9"}]),
    _dependency_held(["skip_owner_decided"], blocked_view_measured=False),
    _dependency_held(["skip_owner_decided"], failed=[{"goal_id": "g-9-9"}]),
    {k: v for k, v in _dependency_held(["skip_owner_decided"]).items()
     if k != "blocked_view_measured"},
    _dependency([{"goal_id": "g-1-1", "age_hours": 40.0}]),
], ids=["one-notifies", "one-boosts", "one-logs-only", "escalated", "needs-notification",
        "view-unmeasured", "lane-failed", "no-measured-flag", "no-route"])
def test_a_dependency_finding_that_routes_anywhere_or_is_unmeasured_still_counts(capsys, payload):
    f = _only_finding(capsys, "dependency-timeout-check.sh", payload)
    assert "holding" not in f, f


def test_a_lane_with_no_holding_key_never_holds(capsys):
    f = _only_finding(capsys, "board-ask-age-check.sh", {"own_aging_count": 2})
    assert f["detail"] == ["own_aging_count=2"] and "holding" not in f


@pytest.mark.parametrize("verdict", [lambda p: None, lambda p: "", lambda p: True, lambda p: 3],
                         ids=["none", "empty", "bool", "int"])
def test_only_a_non_empty_string_makes_a_finding_hold(capsys, monkeypatch, verdict):
    lane = next(l for l in bat.LANES if l["name"] == "handoff-aging-check")
    monkeypatch.setitem(lane, "holding", verdict)
    f = _only_finding(capsys, "handoff-aging-check.sh",
                      {"candidate_count": 1, "candidates": [_cand()], "failed": []})
    assert "holding" not in f


def test_a_holding_predicate_that_raises_leaves_the_finding_counting_and_says_so(
        capsys, monkeypatch):
    lane = next(l for l in bat.LANES if l["name"] == "handoff-aging-check")

    def boom(payload):
        raise ValueError("odd shape")

    monkeypatch.setitem(lane, "holding", boom)
    p = _clean_payloads()
    p["handoff-aging-check.sh"] = {"candidate_count": 1, "candidates": [_cand()], "failed": []}
    assert bat.run(as_json=True, lane_runner=make_runner(p)) == 0
    cap = capsys.readouterr()
    f = json.loads(cap.out.strip().splitlines()[-1])["findings"][0]
    assert "holding" not in f
    assert "holding predicate of handoff-aging-check raised ValueError: odd shape" in cap.err


def test_the_text_summary_names_holding_rows_and_does_not_call_them_clean(capsys):
    p = _clean_payloads()
    p["handoff-aging-check.sh"] = {"candidate_count": 1, "candidates": [_cand()], "failed": []}
    assert bat.run(as_json=False, lane_runner=make_runner(p)) == 0
    out = capsys.readouterr().out
    assert "▸ HOLDING: handoff-aging-check" in out and "▸ FINDING" not in out
    assert "no finding needs disposition; 1 holding (no action available now)" in out
    assert "lanes clean" not in out
    p["inbox-alert-age-check.sh"] = {"candidate_count": 4, "failed": []}
    assert bat.run(as_json=False, lane_runner=make_runner(p)) == 0
    out = capsys.readouterr().out
    assert "▸ FINDING: inbox-alert-age-check" in out and "▸ HOLDING: handoff-aging-check" in out
    assert "1 finding / " in out and "; 1 holding (no action available now)" in out


def test_a_lane_holding_is_callable_when_present():
    for lane in bat.LANES:
        assert lane.get("holding") is None or callable(lane["holding"]), lane["name"]


def test_population_complete_false_is_a_finding_for_the_user_blocker_lane(capsys):
    """A payload whose user-blocker lane reports population_complete=False is a
    finding, not clean (g-353-103: the battery drops stderr, so the JSON must
    carry the scan failure)."""
    p = _clean_payloads()
    p["user-blocker-escalation-check.sh"] = {
        "all_clear": True, "population_complete": False}
    r = _report(capsys, lane_runner=make_runner(p))
    got = {f["name"]: f["detail"] for f in r["findings"]}
    assert got["user-blocker-escalation-check"] == ["population_complete=False"]
