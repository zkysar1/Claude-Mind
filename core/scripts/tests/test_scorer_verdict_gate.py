"""test_scorer_verdict_gate.py — Scorer Sovereignty Layer B ().

Covers the claim chokepoint gate's pure decision core (`evaluate`) across every
branch, the closed deviation enum, the freshness boundary, the
`write_scorer_verdict` sidecar writer, and the 2026-07-20T22:24 counterfactual
replay (a claim of g-115-2798 while the scorer top was g-315-390 must be
refused). The gate's load-bearing safety property is FAIL-OPEN: a missing,
malformed, or stale verdict allows without validation so a broken selector
never wedges claiming.

g-375-133 adds one allowance and pins it from both sides: a worker's claim of a
row its own select-walk KEPT, over a top that walk DROPPED, passes with no code
(logged as an override), and without every piece of that evidence the deny
stands exactly as before.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(alias, filename):
    path = CORE_SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


svg = _load("scorer_verdict_gate", "scorer-verdict-gate.py")
gs = _load("goal_selector_svg", "goal-selector.py")

NOW = datetime(2026, 7, 21, 10, 0, 0)

_REAL_HELD_CHECK = svg._held_by_this_session  # kept before the autouse stub below


@pytest.fixture(autouse=True)
def _resident_agent(monkeypatch):
    """The writer records a verdict only for an agent resident on this box (_agent_is_resident).
    A checkout ships agents/<name>/ with no local-paths.conf, so the ambient agent reads as a
    cross-agent probe and nothing is written."""
    monkeypatch.setattr(gs, "AGENT_DIR", None)


@pytest.fixture(autouse=True)
def _no_live_claim_read(monkeypatch):
    """main() asks whether the caller holds the goal before it refuses; no test here may read a
    live queue to answer that."""
    monkeypatch.setattr(svg, "_held_by_this_session", lambda goal_id, source: False)


def _verdict(top, ts=None, top5=None):
    return {
        "top_goal_id": top,
        "top_score": 9.9,
        "ts": (ts or NOW).strftime("%Y-%m-%dT%H:%M:%S"),
        "top_5": top5 or [{"goal_id": top, "score": 9.9}],
    }


# ── evaluate() branch matrix ──────────────────────────────────────────

def test_claim_top_no_flag_allows():
    """Happy path: claiming the scorer's top pick needs no deviation flag."""
    rc, msg, ev = svg.evaluate(_verdict("g-1"), "g-1", "", NOW)
    assert rc == 0 and msg == "" and ev is None


def test_deviate_valid_code_allows_and_returns_event():
    """A sanctioned deviation with a valid code allows AND returns the override
    event to log for the Layer C audit."""
    rc, msg, ev = svg.evaluate(_verdict("g-1"), "g-2", "self-abstention", NOW)
    assert rc == 0 and msg == ""
    assert ev == {"claimed": "g-2", "scorer_top": "g-1", "code": "self-abstention"}


def test_deviate_no_code_denies():
    """Diverging from the top pick with NO code is refused (exit 2)."""
    rc, msg, ev = svg.evaluate(_verdict("g-1"), "g-2", "", NOW)
    assert rc == 2 and ev is None
    assert "scorer-sovereignty" in msg and "g-1" in msg and "g-2" in msg


def test_deviate_unknown_code_denies():
    """An out-of-enum code is refused (closed enum — no free-text escape)."""
    rc, msg, ev = svg.evaluate(_verdict("g-1"), "g-2", "because-i-said-so", NOW)
    assert rc == 2 and ev is None
    assert "because-i-said-so" in msg


def test_stale_verdict_fail_open():
    """A verdict older than the freshness window allows without validation."""
    stale = _verdict("g-1", ts=NOW - timedelta(minutes=11))
    rc, msg, ev = svg.evaluate(stale, "g-2", "", NOW)
    assert rc == 0 and msg == "" and ev is None


def test_missing_verdict_fail_open():
    """No verdict (None) allows — a broken selector must never wedge claiming."""
    assert svg.evaluate(None, "g-2", "", NOW) == (0, "", None)


def test_malformed_verdict_fail_open():
    """A verdict with no usable top_goal_id allows (fail-open)."""
    ts = NOW.strftime("%Y-%m-%dT%H:%M:%S")
    assert svg.evaluate({"ts": ts}, "g-2", "", NOW) == (0, "", None)
    assert svg.evaluate({"top_goal_id": "", "ts": ts}, "g-2", "", NOW) == (0, "", None)
    assert svg.evaluate("not-a-dict", "g-2", "", NOW) == (0, "", None)


def test_unparseable_ts_fail_open():
    """A verdict with a garbage timestamp is treated as stale -> allow."""
    v = {"top_goal_id": "g-1", "ts": "not-a-timestamp"}
    assert svg.evaluate(v, "g-2", "", NOW) == (0, "", None)


def test_all_enum_codes_allow_on_divergence():
    """Every code in the closed enum is accepted on a divergence; reducer-policy only against
    this session's own record (g-306-759, below)."""
    assert len(svg.VALID_DEVIATION_CODES) == 12
    assert "always-run-lane" in svg.VALID_DEVIATION_CODES  # 
    for code in (c for c in svg.VALID_DEVIATION_CODES if c != svg.REDUCER_POLICY_CODE):
        rc, _, ev = svg.evaluate(_verdict("g-1"), "g-2", code, NOW)
        assert rc == 0, code
        assert ev["code"] == code


def test_boundary_freshness_exactly_10min_gate_active():
    """At exactly the freshness edge (age == 10min) the verdict is still fresh
    (comparison is strictly-greater-than), so a no-code divergence still denies
    rather than fail-opening."""
    edge = _verdict("g-1", ts=NOW - timedelta(minutes=10))
    rc, _, _ = svg.evaluate(edge, "g-2", "", NOW)
    assert rc == 2


# ── 2026-07-20T22:24 counterfactual replay ────────────────────────────

def test_counterfactual_20260720_2224_denies():
    """Replay: the scorer top was ; a claim of  without a
    code MUST be refused. This is the concrete divergence the gate exists to
    prevent."""
    verdict = _verdict("g-315-390", top5=[
        {"goal_id": "g-315-390", "score": 12.1},
        {"goal_id": "g-115-2798", "score": 8.4},
    ])
    rc, msg, ev = svg.evaluate(verdict, "g-115-2798", "", NOW)
    assert rc == 2 and ev is None
    assert "g-315-390" in msg and "g-115-2798" in msg


# ── write_scorer_verdict sidecar writer (goal-selector.py) ─────────────

def test_write_scorer_verdict_schema(tmp_path):
    """write_scorer_verdict writes the sidecar with the exact schema the gate
    reads (top_goal_id / top_score / ts / top_5)."""
    scored = [
        {"goal_id": "g-1", "score": 9.87654},
        {"goal_id": "g-2", "score": 5.4},
        {"goal_id": "g-3", "score": 3.2},
    ]
    gs.write_scorer_verdict(scored, tmp_path)
    target = tmp_path / "session" / "scorer-verdict.json"
    assert target.exists()
    data = json.loads(target.read_text())
    assert data["top_goal_id"] == "g-1"
    assert data["top_score"] == 9.8765  # rounded to 4 places
    assert [e["goal_id"] for e in data["top_5"]] == ["g-1", "g-2", "g-3"]
    datetime.strptime(data["ts"], "%Y-%m-%dT%H:%M:%S")  # gate-parseable


def test_write_scorer_verdict_caps_top5(tmp_path):
    """top_5 holds at most 5 entries even when more goals are scored."""
    scored = [{"goal_id": f"g-{i}", "score": float(20 - i)} for i in range(8)]
    gs.write_scorer_verdict(scored, tmp_path)
    data = json.loads((tmp_path / "session" / "scorer-verdict.json").read_text())
    assert len(data["top_5"]) == 5
    assert data["top_goal_id"] == "g-0"


def test_write_scorer_verdict_empty_scored_noop(tmp_path):
    """Empty scored list writes nothing (no verdict to record)."""
    gs.write_scorer_verdict([], tmp_path)
    assert not (tmp_path / "session" / "scorer-verdict.json").exists()


def test_write_scorer_verdict_none_agent_dir_noop():
    """None agent_dir is a no-op and never raises."""
    gs.write_scorer_verdict([{"goal_id": "g-1", "score": 1.0}], None)


def test_verdict_roundtrip_writer_to_gate(tmp_path):
    """End-to-end: what the writer emits, the gate reads and gates on."""
    gs.write_scorer_verdict(
        [{"goal_id": "g-1", "score": 9.9}, {"goal_id": "g-2", "score": 1.0}],
        tmp_path)
    verdict = json.loads((tmp_path / "session" / "scorer-verdict.json").read_text())
    # Fresh verdict (ts = writer's now) — claiming a non-top goal w/o a code denies.
    assert svg.evaluate(verdict, "g-2", "", datetime.now())[0] == 2
    # Claiming the written top pick allows.
    assert svg.evaluate(verdict, "g-1", "", datetime.now())[0] == 0


# ── gate telemetry: branch labels + registry pairing () ──────

def _census(top="g-1", dropped=True, rows=("g-2", "g-3"), age_s=60, now=NOW, yielded=False,
            forecasts=None):
    """A select-walk census (worker_execute.worker_view + write_select_census). `forecasts`, when
    given, is the walk's list of HIGH decisions (g-375-152)."""
    doc = {"top": 10, "scorer_top": top, "scorer_top_dropped": dropped,
           "scorer_top_yielded": yielded,
           "rows": [{"goal_id": g, "verdict": "eligible"} for g in rows],
           "ts": (now - timedelta(seconds=age_s)).strftime("%Y-%m-%dT%H:%M:%S")}
    if forecasts is not None:
        doc["forecasts"] = forecasts
    return doc


def _yield_entry(goal, k=1, fast=2.5, decision="yield"):
    """One entry of a census' `forecasts` list, as worker_view and reducer_view write it."""
    return {"goal_id": goal, "k": k, "decision": decision, "fast_finish_hours": fast}


def _yielded_census(**kw):
    """A walk that kept g-2 and g-3 and left the HIGH top g-1 to faster sessions."""
    kw.setdefault("dropped", False)
    kw.setdefault("yielded", True)
    kw.setdefault("forecasts", [_yield_entry("g-1")])
    return _census(**kw)


def _branch_cases():
    """(label, verdict, claimed, code, census) for every branch `_classify` can
    reach from a direct call. `path_resolution_failed` is main()-only — no
    verdict is ever built on that path — and is covered by the completeness test
    below."""
    return [
        ("no_verdict",             None,                                      "g-2", "", None),
        ("malformed_verdict",      {"ts": NOW.strftime("%Y-%m-%dT%H:%M:%S")}, "g-2", "", None),
        ("stale_verdict",          _verdict("g-1", ts=NOW - timedelta(minutes=11)), "g-2", "", None),
        ("top_pick_match",         _verdict("g-1"),                           "g-1", "", None),
        ("unsanctioned_deviation", _verdict("g-1"),                           "g-2", "", None),
        ("sanctioned_deviation",   _verdict("g-1"),         "g-2", "self-abstention", None),
        ("walk_dropped_top",       _verdict("g-1"),                     "g-2", "", _census()),
        ("walk_yielded_top",       _verdict("g-1"),                     "g-2", "",
         _census(dropped=False, yielded=True)),
        ("claimed_yielded_goal",   _verdict("g-1"),                     "g-1", "", _yielded_census()),
    ]


def test_classify_emits_expected_branch_label():
    """Every branch of the decision core returns its own stable label — the
    telemetry discriminator guard-502 requires (no two branches conflated)."""
    for want, verdict, claimed, code, census in _branch_cases():
        got = svg._classify(verdict, claimed, code, NOW, census=census, census_now=NOW)[0]
        assert got == want, f"expected {want}, got {got}"


def test_branch_labels_are_unique():
    """guard-502: a shared label would silently merge two branches in the
    firing log, which is the failure this instrumentation exists to prevent."""
    labels = [c[0] for c in _branch_cases()]
    assert len(labels) == len(set(labels))


def test_evaluate_is_a_faithful_facade_over_classify():
    """`evaluate` keeps its 3-tuple contract and must never disagree with
    `_classify` — the branch logic lives in exactly one place."""
    for _want, verdict, claimed, code, census in _branch_cases():
        path, rc, msg, ev = svg._classify(verdict, claimed, code, NOW,
                                          census=census, census_now=NOW)
        assert svg.evaluate(verdict, claimed, code, NOW,
                            census=census, census_now=NOW) == (rc, msg, ev)
        assert path in svg.DECISION_BY_PATH


def test_decision_by_path_covers_every_branch_and_uses_valid_decisions():
    """Every label maps to a decision, and every decision is one _gate_log
    accepts — an invalid value is silently coerced to fail_open, which would
    make `block` and `pass` indistinguishable in the log."""
    import importlib
    gate_log = importlib.import_module("_gate_log")
    # resume_held_claim needs the `held` callable, and the two reducer-policy labels the
    # record, neither of which _branch_cases passes; the  and  tests below
    # reach them.
    reachable = {c[0] for c in _branch_cases()} | {
        "path_resolution_failed", "resume_held_claim", "reducer_policy_pick",
        "unverified_reducer_policy"}
    assert reachable == set(svg.DECISION_BY_PATH), (
        "DECISION_BY_PATH must cover exactly the reachable branch labels")
    for path, decision in svg.DECISION_BY_PATH.items():
        assert decision in gate_log._VALID_DECISIONS, f"{path} -> {decision}"


def test_decisions_match_caller_control_flow_effect():
    """guard-1743: the decision names the branch's effect AT THE CALLER
    (aspirations-claim.sh aborts on rc 2 and proceeds otherwise), not local
    intent. Deny -> block; sanctioned bypass -> override; validated allow ->
    pass; unvalidated allow -> fail_open."""
    d = svg.DECISION_BY_PATH
    assert d["unsanctioned_deviation"] == "block"    # caller exits 2
    assert d["sanctioned_deviation"] == "override"   # named bypass flag used
    assert d["walk_dropped_top"] == "override"       # the walk's census is the bypass
    assert d["walk_yielded_top"] == "override"       # the same census, a pace yield
    assert d["claimed_yielded_goal"] == "block"      # caller exits 2: a yield binds the claim
    assert d["top_pick_match"] == "pass"             # validated, claim proceeds
    assert d["resume_held_claim"] == "pass"          # already held, claim proceeds
    assert d["reducer_policy_pick"] == "pass"        # the session's own policy run, not a bypass
    assert d["unverified_reducer_policy"] == "block"  # caller exits 2
    for path in ("no_verdict", "malformed_verdict", "stale_verdict",
                 "path_resolution_failed"):
        assert d[path] == "fail_open", path


def test_gate_id_is_registered_in_gates_yaml():
    """_gate_log's contract: gate_id MUST match an `id` in core/config/gates.yaml
    or the retirement evaluator and gate-stats cannot see this gate's firings."""
    import yaml
    registry = yaml.safe_load(
        (CORE_SCRIPTS.parent / "config" / "gates.yaml").read_text(encoding="utf-8"))
    entries = [g for g in registry["gates"] if g.get("id") == svg.GATE_ID]
    assert len(entries) == 1, f"{svg.GATE_ID} not registered exactly once"
    entry = entries[0]
    assert entry["instrumented"] is True
    assert entry["script"] == "core/scripts/scorer-verdict-gate.py"


def test_log_gate_firing_never_raises():
    """Telemetry is best-effort and must NEVER affect the claim — including on
    a garbage decision path, a None agent, and an unknown label."""
    svg._log_gate_firing("no_verdict", "alpha", "g-1", "g-1", "")
    svg._log_gate_firing("not-a-real-path", None, None, None, None)
    svg._log_gate_firing(None, "", "", "", "")


def test_identifying_fields_travel_in_extra_not_payload(monkeypatch):
    """`_gate_log` stores `extra` VERBATIM but reduces `payload` to a
    `payload_hash`. The identifying fields — above all `scorer_top`, the goal
    the selector ranked first and this Body did not take — must therefore go in
    `extra`, or they reach no consumer. Caught in review 2026-09-06 after the
    first implementation put them in `payload`; pinned here because the failure
    is SILENT (rows still appear, they just answer nothing)."""
    import importlib
    gate_log = importlib.import_module("_gate_log")
    seen = {}

    def _capture(gate_id, decision, **kw):
        seen["gate_id"] = gate_id
        seen["decision"] = decision
        seen.update(kw)

    monkeypatch.setattr(gate_log, "log", _capture)
    svg._log_gate_firing("sanctioned_deviation", "alpha", "g-2", "g-1",
                         "self-abstention")

    assert seen["gate_id"] == svg.GATE_ID
    assert seen["decision"] == "override"
    assert "payload" not in seen, "identifying fields must not be hashed away"
    extra = seen["extra"]
    assert extra["scorer_top"] == "g-1"      # the skipped goal — the point
    assert extra["claimed"] == "g-2"
    assert extra["deviation"] == "self-abstention"
    assert extra["decision_path"] == "sanctioned_deviation"
    assert seen["override_reason"] == "self-abstention"


def test_override_reason_only_set_on_sanctioned_branch():
    """`override_reason` names the bypass actually used. A stray --deviation
    string on a non-override branch would inflate the override count and
    corrupt the FP ratio this instrumentation exists to make measurable."""
    import importlib
    gate_log = importlib.import_module("_gate_log")
    seen = []
    orig = gate_log.log
    try:
        gate_log.log = lambda gid, dec, **kw: seen.append((dec, kw.get("override_reason")))
        # a deviation code present on a branch that is NOT the sanctioned one
        svg._log_gate_firing("stale_verdict", "alpha", "g-2", "g-1", "self-abstention")
        svg._log_gate_firing("sanctioned_deviation", "alpha", "g-2", "g-1", "self-abstention")
        svg._log_gate_firing("walk_dropped_top", "alpha", "g-2", "g-1", "self-abstention")
        # a refused claim of a yielded goal that named a code: a block, never an override
        svg._log_gate_firing("claimed_yielded_goal", "alpha", "g-2", "g-1", "meta-tiebreaker")
    finally:
        gate_log.log = orig
    assert seen[0] == ("fail_open", None)
    assert seen[1] == ("override", "self-abstention")
    assert seen[2] == ("override", "self-abstention")
    assert seen[3] == ("block", None)


# ── the walk's census as evidence () ──────────────────────────
#
# Measured 2026-10-03..05 on the zc worker Bodies: the scorer's top pick was a
# row the worker's select-walk had dropped (a structural no_claim), so the
# walk's first kept row drew this gate's deny, and the Body chased the top it
# could never take. The census select-walk writes is the evidence that lets the
# gate tell that claim apart from a real unsanctioned divergence.

def test_a_kept_row_over_a_top_the_walk_dropped_passes_with_no_code():
    path, rc, msg, ev = svg._classify(_verdict("g-1"), "g-2", "", NOW,
                                      census=_census(), census_now=NOW)
    assert (path, rc, msg) == ("walk_dropped_top", 0, "")
    assert ev == {"claimed": "g-2", "scorer_top": "g-1", "code": "self-abstention"}
    assert ev["code"] in svg.VALID_DEVIATION_CODES, "the logged code is one the audit knows"


@pytest.mark.parametrize("census, why", [
    (None, "no census"),
    ("not-a-mapping", "a census that is not a mapping"),
    (_census(top="g-9"), "the census judged a different top"),
    (_census(dropped=False), "the walk kept the top"),
    (dict(_census(), scorer_top_dropped="yes"), "dropped must be the boolean true"),
    (_census(rows=("g-3",)), "the claimed goal is not a kept row"),
    (dict(_census(), rows="g-2"), "rows that are not a list"),
    (_census(age_s=11 * 60), "a census older than the verdict window"),
    (dict(_census(), ts="not-a-timestamp"), "a census with no readable ts"),
])
def test_without_every_piece_of_walk_evidence_the_deny_stands(census, why):
    path, rc, msg, ev = svg._classify(_verdict("g-1"), "g-2", "", NOW,
                                      census=census, census_now=NOW)
    assert (path, rc, ev) == ("unsanctioned_deviation", 2, None), why
    assert "g-1" in msg and "g-2" in msg


def test_the_census_ages_on_its_own_utc_clock():
    """The census is stamped in naive UTC; `census_now` is what it is aged against,
    so a box whose local clock is not UTC cannot age it wrongly. At the window's
    edge it is still fresh, one second past it is not."""
    edge = _census(age_s=10 * 60)
    assert svg._classify(_verdict("g-1"), "g-2", "", NOW, census=edge,
                         census_now=NOW)[0] == "walk_dropped_top"
    later = NOW + timedelta(seconds=1)
    assert svg._classify(_verdict("g-1"), "g-2", "", NOW, census=edge,
                         census_now=later)[0] == "unsanctioned_deviation"


def test_a_census_with_no_clock_to_age_it_by_is_no_evidence():
    """A caller that passes a census but no `census_now` gets the deny: the census is
    never aged on `now`, the verdict's local clock, in its place."""
    path, rc, _, ev = svg._classify(_verdict("g-1"), "g-2", "", NOW, census=_census())
    assert (path, rc, ev) == ("unsanctioned_deviation", 2, None)


def test_a_code_the_caller_passes_still_decides():
    """The census sanctions only the claim that names NO code. A valid code takes
    the ordinary sanctioned branch with the caller's own code; an unknown code is
    still refused, census or not, so the deny keeps teaching the enum."""
    path, rc, _, ev = svg._classify(_verdict("g-1"), "g-2", "partner-claim", NOW,
                                    census=_census(), census_now=NOW)
    assert (path, rc, ev["code"]) == ("sanctioned_deviation", 0, "partner-claim")
    path, rc, msg, _ = svg._classify(_verdict("g-1"), "g-2", "nope", NOW,
                                     census=_census(), census_now=NOW)
    assert (path, rc) == ("unsanctioned_deviation", 2) and "nope" in msg


def test_the_census_changes_no_other_branch():
    census = _census()
    assert svg._classify(_verdict("g-1"), "g-1", "", NOW, census=census,
                         census_now=NOW)[0] == "top_pick_match"
    stale = _verdict("g-1", ts=NOW - timedelta(minutes=11))
    assert svg._classify(stale, "g-2", "", NOW, census=census,
                         census_now=NOW)[0] == "stale_verdict"
    assert svg._classify(None, "g-2", "", NOW, census=census,
                         census_now=NOW)[0] == "no_verdict"


def test_the_census_file_name_is_the_walk_writer_s():
    """The gate keeps its own copy of the name (it does not import worker_execute
    on the claim path); this pins the two equal."""
    import worker_execute as we
    assert svg.SELECT_CENSUS_FILENAME == we.SELECT_CENSUS_FILENAME


def _run_main(tmp_path, monkeypatch, census, claimed="g-2", top="g-1", code=""):
    """main() with an explicit verdict and census and the two loggers captured, so
    nothing reaches a real diary or gate firing store."""
    vf = tmp_path / "scorer-verdict.json"
    vf.write_text(json.dumps(_verdict(top, ts=datetime.now())), encoding="utf-8")
    argv = ["--agent", "alpha", "--goal-id", claimed, "--verdict-file", str(vf)]
    if census is not None:
        cf = tmp_path / "select-census.json"
        cf.write_text(json.dumps(census), encoding="utf-8")
        argv += ["--census-file", str(cf)]
    if code:
        argv += ["--deviation", code]
    firings, overrides = [], []
    monkeypatch.setattr(svg, "_log_gate_firing", lambda *a: firings.append(a))
    monkeypatch.setattr(svg, "_log_override", lambda ev, agent: overrides.append(ev))
    return svg.main(argv), firings, overrides


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_main_reads_the_census_and_logs_the_walk_branch_as_an_override(tmp_path, monkeypatch):
    rc, firings, overrides = _run_main(tmp_path, monkeypatch, _census(now=_utc_now()))
    assert rc == 0
    assert firings == [("walk_dropped_top", "alpha", "g-2", "g-1", "self-abstention")]
    assert overrides == [{"claimed": "g-2", "scorer_top": "g-1", "code": "self-abstention"}]


def test_main_with_no_census_refuses_exactly_as_before(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MIND_SID", raising=False)
    rc, firings, overrides = _run_main(tmp_path, monkeypatch, None)
    assert rc == 2 and overrides == []
    assert firings == [("unsanctioned_deviation", "alpha", "g-2", "g-1", "")]
    assert "g-1" in capsys.readouterr().err


def test_an_unreadable_or_absent_census_is_no_evidence(tmp_path, monkeypatch):
    cf = tmp_path / "broken.json"
    cf.write_text("{not json", encoding="utf-8")
    assert svg._load_census(str(cf), "alpha") is None
    assert svg._load_census(str(tmp_path / "absent.json"), "alpha") is None
    monkeypatch.delenv("MIND_SID", raising=False)
    assert svg._load_census("", "alpha") is None


def _brief(i, **extra):
    """A row in the selector's brief shape, as select-walk receives it."""
    row = {"goal_id": f"g-900-{i:02d}", "source": "world", "title": f"T{i}",
           "score": 10.0 - i / 100, "skill": None, "executable_by_role": None,
           "recurring": False, "routed_to_me": False}
    row.update(extra)
    return row


@pytest.mark.parametrize("top_skill, want_rc, want_path", [
    ("/reflect", 0, "walk_dropped_top"),        # the walk dropped the top
    (None, 2, "unsanctioned_deviation"),        # positive control: the walk kept it
])
def test_round_trip_through_the_real_walk_census(tmp_path, monkeypatch,
                                                 top_skill, want_rc, want_path):
    """The producer and the reader composed: worker_view's census, written by
    write_select_census, read by this gate's main(). A worker claims row 1 with no
    code. Only the walk that DROPPED row 0 sanctions that claim; the same claim
    after a walk that KEPT row 0 is refused as before."""
    import worker_execute as we
    ranked = [_brief(0, skill=top_skill), _brief(1), _brief(2)]
    _, census = we.worker_view(ranked, 10)
    sess = tmp_path / "sessions" / "sid-133"
    sess.mkdir(parents=True)
    we.write_select_census(census, sess)
    vf = tmp_path / "scorer-verdict.json"
    vf.write_text(json.dumps(_verdict("g-900-00", ts=datetime.now())), encoding="utf-8")
    firings = []
    monkeypatch.setattr(svg, "_log_gate_firing", lambda *a: firings.append(a))
    monkeypatch.setattr(svg, "_log_override", lambda ev, agent: None)
    rc = svg.main(["--agent", "alpha", "--goal-id", "g-900-01", "--verdict-file", str(vf),
                   "--census-file", str(sess / we.SELECT_CENSUS_FILENAME)])
    assert (rc, firings[0][0]) == (want_rc, want_path)


# ── the walk's second sanction: a HIGH top left to faster workers () ──
#
# A slow worker's pace forecast leaves a HIGH goal to faster workers when they will
# finish it sooner, so its first kept row is not the scorer's top. That claim is
# sanctioned by the same census evidence as a dropped top, under its own code.

def test_a_kept_row_over_a_top_the_walk_yielded_passes_under_its_own_code():
    path, rc, msg, ev = svg._classify(_verdict("g-1"), "g-2", "", NOW,
                                      census=_census(dropped=False, yielded=True),
                                      census_now=NOW)
    assert (path, rc, msg) == ("walk_yielded_top", 0, "")
    assert ev == {"claimed": "g-2", "scorer_top": "g-1", "code": "pace-yield"}


def test_pace_yield_is_walk_only_and_the_override_audit_classifies_it():
    """Never a code a caller may pass: the deny's menu would invite a worker to claim
    a yield the forecast never made. The audit must still know it, as by-design lane
    discipline rather than a weights signal, or every yield reads as `other`."""
    import importlib.util
    assert svg.WALK_YIELDED_CODE not in svg.VALID_DEVIATION_CODES
    path, rc, _, ev = svg._classify(_verdict("g-1"), "g-2", "pace-yield", NOW,
                                    census=_census(dropped=False, yielded=True),
                                    census_now=NOW)
    assert (path, rc, ev) == ("unsanctioned_deviation", 2, None)
    spec = importlib.util.spec_from_file_location(
        "scorer_override_audit", CORE_SCRIPTS / "scorer-override-audit.py")
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    assert audit._classify(svg.WALK_YIELDED_CODE) == "lane_discipline"


@pytest.mark.parametrize("census, why", [
    (_census(dropped=False, yielded=False), "the walk yielded nothing"),
    (_census(top="g-9", dropped=False, yielded=True), "the census judged a different top"),
    (dict(_census(dropped=False), scorer_top_yielded="yes"), "yielded must be the boolean true"),
    (_census(dropped=False, yielded=True, rows=("g-3",)), "the claimed goal is not a kept row"),
    (_census(dropped=False, yielded=True, age_s=11 * 60), "a census older than the window"),
])
def test_a_yield_needs_the_same_evidence_as_a_drop(census, why):
    path, rc, _, ev = svg._classify(_verdict("g-1"), "g-2", "", NOW,
                                    census=census, census_now=NOW)
    assert (path, rc, ev) == ("unsanctioned_deviation", 2, None), why


@pytest.mark.parametrize("yields, want_rc, want_path", [
    (True, 0, "walk_yielded_top"),          # the forecast left the HIGH top to others
    (False, 2, "unsanctioned_deviation"),   # positive control: the walk kept it
])
def test_round_trip_through_a_walk_that_yields_its_top(tmp_path, monkeypatch,
                                                       yields, want_rc, want_path):
    """worker_view with a forecast, its census written and read back by main(). Row 0
    is HIGH; only the walk whose forecast yielded it sanctions the claim of row 1."""
    import worker_execute as we
    ranked = [_brief(0, priority="HIGH"), _brief(1, priority="MEDIUM"), _brief(2)]
    _, census = we.worker_view(
        ranked, 10, pace=lambda k: {"decision": "yield" if yields else "take", "k": k})
    sess = tmp_path / "sessions" / "sid-152"
    sess.mkdir(parents=True)
    we.write_select_census(census, sess)
    vf = tmp_path / "scorer-verdict.json"
    vf.write_text(json.dumps(_verdict("g-900-00", ts=datetime.now())), encoding="utf-8")
    firings = []
    monkeypatch.setattr(svg, "_log_gate_firing", lambda *a: firings.append(a))
    monkeypatch.setattr(svg, "_log_override", lambda ev, agent: None)
    rc = svg.main(["--agent", "alpha", "--goal-id", "g-900-01", "--verdict-file", str(vf),
                   "--census-file", str(sess / we.SELECT_CENSUS_FILENAME)])
    assert (rc, firings[0][0]) == (want_rc, want_path)


# ── a yield binds the claim as well as the skip () ────────────
#
# Measured in the  window 2 census (2026-10-13..16): a session's own pace walk listed a
# HIGH goal as yield and the same session then claimed it,  at 02:06:07 against a walk
# at 02:05:53, and  at 04:36:26 against a walk at 04:03:12. The skip was sanctioned and
# the claim was never refused, so a yield bound nothing. The gate now reads the walk's `forecasts`
# and refuses the claim of a goal a FRESH walk yielded, ahead of the top_pick_match return that
# would otherwise accept the yielded top itself. The skip sanction (walk_yielded_top) is untouched.

def _claim(claimed, census, code="", census_now=NOW, top="g-1"):
    return svg._classify(_verdict(top), claimed, code, NOW, census=census, census_now=census_now)


def test_a_claim_of_the_yielded_top_is_refused_against_a_fresh_walk():
    path, rc, msg, ev = _claim("g-1", _yielded_census())
    assert (path, rc, ev) == ("claimed_yielded_goal", 2, None)
    assert msg.startswith("scorer-sovereignty: g-1 was left to faster sessions")


def test_the_refusal_names_the_walk_and_never_sends_the_session_to_the_top():
    census = _yielded_census(forecasts=[_yield_entry("g-1", k=3, fast=4.25)])
    census["pace"] = {"own_pace_hours": 9.5}
    msg = _claim("g-1", census)[2]
    assert f"{svg.SELECT_CENSUS_FILENAME} at {census['ts']} UTC" in msg      # which walk
    assert "k=3" in msg and "4.25 h" in msg and "9.5 h here" in msg          # what it measured
    assert "the first is g-2" in msg                                         # the way on
    assert f"--deviation {svg.YIELD_OVERRIDE_CODE}" in msg                   # the audited exit
    #  measured where "claim the top" leads: a Body chases a goal it can never take
    assert "claim the top" not in msg.lower() and "top pick" not in msg


def test_a_walk_that_kept_no_row_is_told_to_run_again_not_to_claim_one():
    msg = _claim("g-1", _yielded_census(rows=()))[2]
    assert "That walk kept no row, so run it again" in msg
    assert "the first is" not in msg and "Claim a row" not in msg


def test_the_refusal_binds_only_while_the_walk_is_fresh():
    """Aged on the census's own UTC clock against the verdict's window: at the edge the walk still
    binds, one second past it the walk names no yield and the claim of the top is the ordinary
    top_pick_match, and an 11-minute-old walk never binds."""
    edge = _yielded_census(age_s=10 * 60)
    assert _claim("g-1", edge)[0] == "claimed_yielded_goal"
    assert _claim("g-1", edge, census_now=NOW + timedelta(seconds=1))[:2] == ("top_pick_match", 0)
    assert _claim("g-1", _yielded_census(age_s=11 * 60))[:2] == ("top_pick_match", 0)


def test_a_walk_with_no_clock_to_age_it_by_names_no_yield():
    """The census is never aged on `now`, the verdict's local clock, in place of its own."""
    assert _claim("g-1", _yielded_census(), census_now=None)[:2] == ("top_pick_match", 0)


@pytest.mark.parametrize("forecasts, why", [
    ([_yield_entry("g-1", decision="take")], "the walk took the top"),
    ([_yield_entry("g-1", decision=None)], "a decision that is not a yield"),
    ([_yield_entry("g-5")], "the walk yielded a different goal"),
    ([], "the walk forecast nothing"),
    (None, "an older walk that wrote no forecasts at all"),
])
def test_a_top_the_walk_did_not_yield_still_passes_as_top_pick_match(forecasts, why):
    assert _claim("g-1", _yielded_census(forecasts=forecasts)) == ("top_pick_match", 0, "", None), why


@pytest.mark.parametrize("census, why", [
    (None, "no census"),
    ("not-a-mapping", "a census that is not a mapping"),
    (dict(_yielded_census(), forecasts="g-1"), "forecasts that are not a list"),
    (dict(_yielded_census(), forecasts={"g-1": "yield"}), "forecasts that are a mapping"),
    (dict(_yielded_census(), forecasts=["g-1", None, 7]), "entries that are not mappings"),
    (dict(_yielded_census(), forecasts=[{"decision": "yield"}]), "an entry naming no goal"),
    (dict(_yielded_census(), ts="not-a-timestamp"), "a census with no readable ts"),
    ({k: v for k, v in _yielded_census().items() if k != "ts"}, "a census with no ts at all"),
])
def test_a_census_that_cannot_be_read_as_a_yield_changes_nothing(census, why):
    assert _claim("g-1", census)[:2] == ("top_pick_match", 0), why


@pytest.mark.parametrize("code", ["", "meta-tiebreaker", "self-abstention", "no-such-code",
                                  svg.WALK_YIELDED_CODE])
def test_a_yielded_goal_below_the_top_is_refused_with_or_without_an_ordinary_code(code):
    """A walk lists every HIGH row it forecast, not only the top, so the refusal covers each of
    them, and no ordinary deviation code is a way past a yield: a coded claim of g-4 over the top
    g-1 took sanctioned_deviation before this."""
    census = _yielded_census(forecasts=[_yield_entry("g-1"), _yield_entry("g-4", k=2)])
    path, rc, msg, ev = _claim("g-4", census, code=code)
    assert (path, rc, ev) == ("claimed_yielded_goal", 2, None)
    assert msg.startswith("scorer-sovereignty: g-4 was left to faster sessions") and "k=2" in msg


def test_the_same_claims_pass_or_fall_on_the_ordinary_rules_when_that_goal_was_not_yielded():
    """Positive control for the test above: with g-4 listed as a take, the coded claim is the
    ordinary sanctioned deviation and the uncoded one the ordinary deny, which does say to claim
    the top pick (the yield deny never does)."""
    census = _yielded_census(forecasts=[_yield_entry("g-1"), _yield_entry("g-4", decision="take")])
    path, rc, _, ev = _claim("g-4", census, code="meta-tiebreaker")
    assert (path, rc, ev["code"]) == ("sanctioned_deviation", 0, "meta-tiebreaker")
    path, rc, msg, _ = _claim("g-4", census)
    assert (path, rc) == ("unsanctioned_deviation", 2) and "top pick g-1" in msg


def test_force_override_is_the_one_audited_way_past_a_yield():
    assert svg.YIELD_OVERRIDE_CODE in svg.VALID_DEVIATION_CODES, "a code the override audit knows"
    census = _yielded_census(forecasts=[_yield_entry("g-1"), _yield_entry("g-4", k=2)])
    for claimed in ("g-1", "g-4"):
        path, rc, msg, ev = _claim(claimed, census, code=svg.YIELD_OVERRIDE_CODE)
        assert (path, rc, msg) == ("sanctioned_deviation", 0, "")
        assert ev == {"claimed": claimed, "scorer_top": "g-1", "code": "force-override"}


def test_a_kept_row_still_passes_beside_the_goal_the_same_walk_yielded():
    """The skip's own sanction is unchanged: the census that refuses the yielded top is the one
    that lets the session claim the row it kept, under its own code."""
    census = _yielded_census()
    assert _claim("g-1", census)[0] == "claimed_yielded_goal"
    path, rc, msg, ev = _claim("g-2", census)
    assert (path, rc, msg) == ("walk_yielded_top", 0, "")
    assert ev == {"claimed": "g-2", "scorer_top": "g-1", "code": svg.WALK_YIELDED_CODE}


@pytest.mark.parametrize("verdict, want", [
    (None, "no_verdict"),
    ({"ts": NOW.strftime("%Y-%m-%dT%H:%M:%S")}, "malformed_verdict"),
    (_verdict("g-1", ts=NOW - timedelta(minutes=11)), "stale_verdict"),
])
def test_the_binding_never_outranks_the_gates_fail_open_invariants(verdict, want):
    """A gate that cannot judge the claim at all still allows it: a broken selector must never
    wedge claiming, and the yield binds only where the verdict can be read."""
    path, rc, _, _ = svg._classify(verdict, "g-1", "", NOW, census=_yielded_census(), census_now=NOW)
    assert (path, rc) == (want, 0)


def test_main_refuses_a_claim_of_the_yielded_top_and_logs_a_block(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MIND_SID", raising=False)
    rc, firings, overrides = _run_main(tmp_path, monkeypatch, _yielded_census(now=_utc_now()),
                                       claimed="g-1")
    assert rc == 2 and overrides == []
    assert firings == [("claimed_yielded_goal", "alpha", "g-1", "g-1", "")]
    assert "g-1 was left to faster sessions" in capsys.readouterr().err


def test_main_lets_force_override_through_and_audits_it(tmp_path, monkeypatch):
    rc, firings, overrides = _run_main(tmp_path, monkeypatch, _yielded_census(now=_utc_now()),
                                       claimed="g-1", code="force-override")
    assert rc == 0
    assert firings == [("sanctioned_deviation", "alpha", "g-1", "g-1", "force-override")]
    assert overrides == [{"claimed": "g-1", "scorer_top": "g-1", "code": "force-override"}]


@pytest.mark.parametrize("claimed, yields, want_rc, want_path", [
    ("g-900-00", True, 2, "claimed_yielded_goal"),   # the goal the walk yielded is refused
    ("g-900-01", True, 0, "walk_yielded_top"),        # the row the same walk kept still passes
    ("g-900-00", False, 0, "top_pick_match"),         # positive control: the walk took it
])
def test_round_trip_a_walk_that_yields_its_top_binds_the_claim(tmp_path, monkeypatch, claimed,
                                                               yields, want_rc, want_path):
    """The real producer and this reader composed: worker_view's forecast census, written by
    write_select_census, read by main()."""
    import worker_execute as we
    ranked = [_brief(0, priority="HIGH"), _brief(1, priority="MEDIUM"), _brief(2)]
    _, census = we.worker_view(
        ranked, 10, pace=lambda k: {"decision": "yield" if yields else "take", "k": k})
    sess = tmp_path / "sessions" / "sid-182"
    sess.mkdir(parents=True)
    we.write_select_census(census, sess)
    vf = tmp_path / "scorer-verdict.json"
    vf.write_text(json.dumps(_verdict("g-900-00", ts=datetime.now())), encoding="utf-8")
    firings = []
    monkeypatch.setattr(svg, "_log_gate_firing", lambda *a: firings.append(a))
    monkeypatch.setattr(svg, "_log_override", lambda ev, agent: None)
    rc = svg.main(["--agent", "alpha", "--goal-id", claimed, "--verdict-file", str(vf),
                   "--census-file", str(sess / we.SELECT_CENSUS_FILENAME)])
    assert (rc, firings[0][0]) == (want_rc, want_path)


# ── : the two ends of override_event handling ─────────────────────

def test_main_fails_open_and_logs_path_resolution_failed_when_paths_cannot_import(monkeypatch):
    """The one DECISION_BY_PATH label no direct _classify call reaches: the completeness test
    only NAMES it. An unimportable _paths leaves main() no verdict path, so it logs the branch
    and allows."""
    firings = []
    monkeypatch.setattr(svg, "_log_gate_firing", lambda *a: firings.append(a))
    monkeypatch.setattr(svg, "_log_override", lambda ev, agent: firings.append(("override", ev)))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setitem(sys.modules, "_paths", types.ModuleType("_paths"))  # no agent_state_dir
    assert svg.main(["--agent", "alpha", "--goal-id", "g-2"]) == 0
    assert firings == [("path_resolution_failed", "alpha", "g-2", None, "")]


@pytest.mark.parametrize("code", list(svg.VALID_DEVIATION_CODES) + [svg.WALK_YIELDED_CODE])
def test_the_diary_row_the_gate_writes_is_the_row_the_audit_reads(code, monkeypatch):
    """The producer's content string and the audit's _OVERRIDE_RE are two copies of one format.
    Each side's own tests pinned its copy: this file stubs _log_override, and the audit's tests
    build rows from a hand-written literal, so a reworded producer left both green while the
    audit read zero overrides. This runs the real _log_override and reads what it sends with
    the audit's live regex (rb-7394)."""
    audit = _load("scorer_override_audit_svg", "scorer-override-audit.py")
    sent = []
    monkeypatch.setattr(svg.subprocess, "run", lambda cmd, **kw: sent.append(kw.get("input")))
    svg._log_override({"claimed": "g-2", "scorer_top": "g-1", "code": code}, "alpha")
    assert len(sent) == 1, "_log_override handed the diary writer nothing (it swallows its own failures)"
    row = json.loads(sent[0])
    assert row["entry_type"] == "scorer_override" and row["goal_id"] == "g-2"
    m = audit._OVERRIDE_RE.search(row["content"])
    assert m is not None and m.groups() == ("g-2", "g-1", code)


# ── a claim the caller already holds is a resume, not a selection () ──
#
# A Mind compacted mid-job claimed its own in-progress goal again while the scorer's top was a
# recurring report. The gate refused, and the Mind dropped the job.

def _asked(answer):
    calls = []

    def ask():
        calls.append(1)
        return answer

    return ask, calls


def test_a_held_goal_is_claimed_again_with_no_code():
    ask, calls = _asked(True)
    assert svg._classify(_verdict("g-1"), "g-2", "", NOW, held=ask) == ("resume_held_claim", 0, "", None)
    assert calls == [1]
    assert svg.evaluate(_verdict("g-1"), "g-2", "", NOW, held=lambda: True) == (0, "", None)


def test_a_goal_not_held_is_refused_as_before():
    ask, calls = _asked(False)
    path, rc, msg, ev = svg._classify(_verdict("g-1"), "g-2", "", NOW, held=ask)
    assert (path, rc, ev) == ("unsanctioned_deviation", 2, None)
    assert "g-1" in msg and "g-2" in msg and calls == [1]


@pytest.mark.parametrize("verdict, claimed, code", [
    (_verdict("g-1"), "g-1", ""),                                     # the top pick
    (_verdict("g-1"), "g-2", "partner-claim"),                        # a sanctioned code
    (_verdict("g-1", ts=NOW - timedelta(minutes=11)), "g-2", ""),     # stale: fail-open
    (None, "g-2", ""),                                                # no verdict: fail-open
])
def test_the_held_check_is_asked_only_before_a_refusal(verdict, claimed, code):
    ask, calls = _asked(True)
    assert svg._classify(verdict, claimed, code, NOW, held=ask)[1] == 0
    assert calls == []


@pytest.mark.parametrize("held, want_path, want_rc", [
    (True, "resume_held_claim", 0),
    (False, "claimed_yielded_goal", 2),   # positive control: the yield still binds a new claim
])
def test_a_yield_does_not_bind_a_goal_already_held(held, want_path, want_rc):
    path, rc, _, _ = svg._classify(_verdict("g-1"), "g-1", "", NOW, census=_yielded_census(),
                                   census_now=NOW, held=lambda: held)
    assert (path, rc) == (want_path, want_rc)


@pytest.mark.parametrize("held, want_rc, want_path", [
    (True, 0, "resume_held_claim"),
    (False, 2, "unsanctioned_deviation"),
])
def test_main_asks_about_the_claimed_goal_in_its_source(tmp_path, monkeypatch, held, want_rc,
                                                        want_path):
    asked, firings = [], []
    monkeypatch.setattr(svg, "_held_by_this_session",
                        lambda goal_id, source: asked.append((goal_id, source)) or held)
    monkeypatch.setattr(svg, "_log_gate_firing", lambda *a: firings.append(a))
    monkeypatch.setattr(svg, "_log_override", lambda ev, agent: pytest.fail("a resume is no override"))
    monkeypatch.delenv("MIND_SID", raising=False)
    vf = tmp_path / "scorer-verdict.json"
    vf.write_text(json.dumps(_verdict("g-1", ts=datetime.now())), encoding="utf-8")
    rc = svg.main(["--agent", "alpha", "--goal-id", "g-2", "--source", "agent",
                   "--verdict-file", str(vf)])
    assert (rc, firings[0][0]) == (want_rc, want_path)
    assert asked == [("g-2", "agent")]


@pytest.mark.parametrize("stdout, want", [
    ('{"goal": "g-2", "verdict": "held", "branch": "continue"}\n', True),
    ('{"goal": "g-2", "verdict": "cleared", "branch": "re-assert"}\n', False),
    ('{"goal": "g-2", "verdict": "taken", "branch": "salvage"}\n', False),
    ('{"goal": "g-2", "verdict": "unknown", "branch": "continue"}\n', False),
    ("", False),
    ("Traceback (most recent call last):\n", False),
])
def test_only_the_resolver_s_held_answer_counts(monkeypatch, stdout, want):
    monkeypatch.setenv("MIND_SID", "sid-2838")
    sent = []

    def run(cmd, **kw):
        sent.append(cmd)
        return types.SimpleNamespace(stdout=stdout, returncode=1)

    monkeypatch.setattr(svg.subprocess, "run", run)
    assert _REAL_HELD_CHECK("g-2", "agent") is want
    cmd = sent[0]
    assert cmd[1].endswith("goal-store-resolve.py") and "--still-mine" in cmd
    assert cmd[cmd.index("--goal") + 1] == "g-2"
    assert cmd[cmd.index("--sid") + 1] == "sid-2838"
    assert cmd[cmd.index("--source") + 1] == "agent"


def test_with_no_session_id_nothing_is_read(monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.setattr(svg.subprocess, "run",
                        lambda *a, **k: pytest.fail("read the queue with no session id"))
    assert _REAL_HELD_CHECK("g-2", "world") is False


def test_a_resolver_that_cannot_run_is_not_held(monkeypatch):
    monkeypatch.setenv("MIND_SID", "sid-2838")

    def run(cmd, **kw):
        raise OSError("no interpreter")

    monkeypatch.setattr(svg.subprocess, "run", run)
    assert _REAL_HELD_CHECK("g-2", "world") is False


# ── the reducer's own policy pick () ──────────────────────────
#
# With enough live workers the reducer selection policy yields its top slot to a prior hoist, and a
# reducer taking its reducer-only nominee over that top had only force-override.

def _policy(nominees=("g-2",), branch="prefer-reducer-only", ts=NOW):
    return {"ts": ts.strftime(svg.TS_FMT), "sid": "sid-r", "branch": branch,
            "nominees": list(nominees), "picked": None, "yielded": True}


def test_a_policy_nominee_over_a_hoisted_top_is_a_pass_not_an_override():
    path, rc, msg, ev = svg._classify(_verdict("g-1"), "g-2", "reducer-policy", NOW,
                                      reducer_policy=_policy())
    assert (path, rc, msg, ev) == ("reducer_policy_pick", 0, "", None)
    assert svg.DECISION_BY_PATH[path] == "pass"


@pytest.mark.parametrize("record, why", [
    (None, "no record"),
    (_policy(nominees=("g-9",)), "not a nominee"),
    (_policy(branch="below-threshold"), "the policy did not prefer reducer-only work"),
    (_policy(ts=NOW - timedelta(minutes=11)), "stale"),
    ({**_policy(), "nominees": "g-2"}, "malformed nominees"),
])
def test_the_code_alone_is_refused_without_this_sessions_record(record, why):
    path, rc, msg, ev = svg._classify(_verdict("g-1"), "g-2", "reducer-policy", NOW,
                                      reducer_policy=record)
    assert (path, rc, ev) == ("unverified_reducer_policy", 2, None), why
    assert "reducer-policy" in msg and "g-2" in msg and "g-1" in msg


def test_a_walk_yield_still_binds_a_policy_nominee():
    census = _yielded_census(forecasts=[_yield_entry("g-2")])
    path = svg._classify(_verdict("g-1"), "g-2", "reducer-policy", NOW, census=census,
                         census_now=NOW, reducer_policy=_policy())[0]
    assert path == "claimed_yielded_goal"


def test_a_held_goal_is_resumed_without_the_record():
    path, rc, _, _ = svg._classify(_verdict("g-1"), "g-2", "reducer-policy", NOW,
                                   held=lambda: True)
    assert (path, rc) == ("resume_held_claim", 0)


def test_the_record_name_and_branch_are_the_writers_own():
    import reducer_selection_policy as rsp
    assert svg.REDUCER_POLICY_RECORD_FILENAME == gs.REDUCER_POLICY_RECORD_FILENAME
    assert svg.REDUCER_POLICY_BRANCH == rsp.BRANCH_PREFER_REDUCER_ONLY


def _main_with_code(tmp_path, monkeypatch, record):
    """main() claiming g-2 over top g-1 with --deviation reducer-policy; the gate-log and
    diary writers are captured, so nothing reaches a real store."""
    import importlib
    vf = tmp_path / "scorer-verdict.json"
    vf.write_text(json.dumps(_verdict("g-1", ts=datetime.now())), encoding="utf-8")
    argv = ["--agent", "alpha", "--goal-id", "g-2", "--verdict-file", str(vf),
            "--deviation", "reducer-policy"]
    if record is not None:
        rf = tmp_path / "reducer-policy.json"
        rf.write_text(json.dumps(record), encoding="utf-8")
        argv += ["--reducer-policy-file", str(rf)]
    firings, overrides = [], []
    monkeypatch.setattr(importlib.import_module("_gate_log"), "log",
                        lambda gate_id, decision, **kw: firings.append((decision, kw)))
    monkeypatch.setattr(svg, "_log_override", lambda ev, agent: overrides.append(ev))
    monkeypatch.delenv("MIND_SID", raising=False)
    return svg.main(argv), firings, overrides


def test_main_reads_the_record_and_the_firing_names_the_policy(tmp_path, monkeypatch):
    rc, firings, overrides = _main_with_code(tmp_path, monkeypatch, _policy(ts=datetime.now()))
    assert rc == 0 and overrides == []
    (decision, kw), = firings
    assert decision == "pass" and kw["override_reason"] is None
    assert kw["extra"]["policy"] == "reducer_selection_policy"
    assert (kw["extra"]["claimed"], kw["extra"]["scorer_top"]) == ("g-2", "g-1")


def test_main_with_no_record_blocks_and_names_no_policy(tmp_path, monkeypatch, capsys):
    rc, firings, overrides = _main_with_code(tmp_path, monkeypatch, None)
    assert rc == 2 and overrides == []
    (decision, kw), = firings
    assert decision == "block" and "policy" not in kw["extra"]
    assert "reducer-policy" in capsys.readouterr().err
