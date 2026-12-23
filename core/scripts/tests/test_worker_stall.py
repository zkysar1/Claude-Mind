"""Tests for peer-side worker-stall detection ().

The load-bearing case is the NEGATIVE one: a cleanly-finished body leaves a
carrier that is stale forever, and a detector that alerts on staleness alone
fires on it every tick until someone deletes the file. Measured on the live
fleet at build time: 9 carriers, 7 live bodies and 2 dead ones aged 25.4h and
28.7h. `test_stale_without_claim_never_alerts` and
`test_scan_dead_body_is_silent` are that case.
"""
import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import worker_stall as ws  # noqa: E402

CORE_SCRIPTS = Path(__file__).resolve().parent.parent


def _enum(rows, complete=True, read_via="authoritative", agents=1, reason=None,
          read_errors=0, first_read_error=None):
    """Build the (rows, meta) pair enumerate_carriers now returns.

    The pair exists because a bare list could mean BOTH "no carriers" and "I
    could not enumerate" -- three routes reached `[]` and only one raised, so
    an exception-scoped fix would have covered 1 of 3 (guard-2521).
    """
    return rows, {
        "read_via": read_via,
        "complete": complete,
        "agents_enumerated": agents,
        "reason": reason,
        "carrier_read_errors": read_errors,
        "first_carrier_read_error": first_read_error,
    }


def _load_watchdog():
    # agent-watchdog.py is hyphenated -- load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog", CORE_SCRIPTS / "agent-watchdog.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()


# ---------------------------------------------------------------- classify_body

def test_fresh_carrier_is_alive_regardless_of_claim():
    # Freshness alone CLEARS a body -- no claim lookup can override it.
    assert ws.classify_body(0.0, True) == ws.V_ALIVE
    assert ws.classify_body(0.0, False) == ws.V_ALIVE
    assert ws.classify_body(59.9, True) == ws.V_ALIVE


def test_stale_with_live_claim_is_the_alert():
    assert ws.classify_body(60.1, True) == ws.V_STALLED_WITH_CLAIM
    assert ws.classify_body(10_000.0, True) == ws.V_STALLED_WITH_CLAIM


def test_stale_without_claim_never_alerts():
    """THE LOAD-BEARING NEGATIVE. A finished body's carrier is stale forever.

    Now stated with the evidence that MAKES it benign (g-306-319): the carrier
    says the Body closed. Before that field existed this assertion held for
    every stale claimless body indiscriminately, which is precisely why a Body
    that died between units was invisible.
    """
    for closed in sorted(ws.CLOSED_BODY_STATES):
        for age in (60.1, 120.0, 1524.6, 1724.0, 100_000.0):
            v = ws.classify_body(age, False, body_state=closed)
            assert v == ws.V_STALE_NO_CLAIM
            assert not ws.is_alerting(v), f"{closed} age={age} must never alert"


def test_stale_claimless_but_never_closed_is_the_second_alert():
    """THE DEFECT  CLOSES. A worker that text-dies BETWEEN units --
    after releasing unit N, before claiming N+1 -- holds no claim, so the
    claim-join cannot condemn it. Its carrier's last tick still says `active`,
    and that is what separates it from a Body that finished."""
    for age in (60.1, 120.0, 409.0, 100_000.0):
        v = ws.classify_body(age, False, body_state="active")
        assert v == ws.V_STALLED_NO_CLOSE
        assert ws.is_alerting(v), f"age={age} active-but-stale must alert"


def test_parked_body_is_dormant_by_design_not_stalled():
    """A park is resumable and deliberately quiet; its re-poll cadence is ~= the
    staleness threshold, so alerting would fire on the normal case."""
    v = ws.classify_body(1000.0, False, body_state=ws.PARKED_BODY_STATE)
    assert v == ws.V_STALE_PARKED
    assert not ws.is_alerting(v)


def test_parked_past_the_park_cap_is_the_third_alert_and_inside_it_never_is():
    """. The parked branch used to return benign WITHOUT reading age
    (guard-4000), so a Body that parked and never re-entered -- a dead process,
    or a live one whose wake-up chain broke -- was benign forever.

    POSITIVE CONTROL in the same test (guard-4166): every age a HEALTHY park can
    show stays silent, the cap itself included, even with the second signal
    saying nothing was staged. Each exceeds the staleness threshold, so the
    PARKED branch answers rather than V_ALIVE (guard-5948).
    """
    healthy = (ws.DEFAULT_STALE_MINUTES + 0.1,  # just stale: first re-poll late
               3 * 60.0,                          # between orbits
               4 * 60.0 + 30.0,                   # backoff cap + wake-up latency
               617.0,                             # b34aa80f's reading when filed
               ws.PARK_MAX_MINUTES)               # the cap itself: not yet past
    for age in healthy:
        assert age > ws.DEFAULT_STALE_MINUTES, age
        for reached in (False, True, None):
            v = ws.classify_body(age, False, body_state=ws.PARKED_BODY_STATE,
                                 wm_reached_reducer=reached)
            assert v == ws.V_STALE_PARKED, (age, reached)
            assert not ws.is_alerting(v), f"a park {age}m quiet must never alert"
    for age in (ws.PARK_MAX_MINUTES + 0.1, 5_000.0, 100_000.0):
        v = ws.classify_body(age, False, body_state=ws.PARKED_BODY_STATE,
                             wm_reached_reducer=False)
        assert v == ws.V_STALLED_PARKED, age
        assert ws.is_alerting(v), f"a park {age}m past its last re-entry must alert"


def test_age_alone_never_condemns_a_park_past_the_cap():
    """THE MEASURED FALSE-POSITIVE CLASS (2026-09-27: 21 of 22 parked carriers
    past the cap). A close on a non-claim box cannot publish its carrier, so a
    Body the reducer already MERGED keeps reading `parked` forever. Its staged or
    consumed WM is the evidence it closed (True), and an unreadable listing is
    no evidence at all (None): neither may alert, however old the carrier."""
    for reached in (True, None):
        for age in (ws.PARK_MAX_MINUTES + 0.1, 27_000.0):
            v = ws.classify_body(age, False, body_state=ws.PARKED_BODY_STATE,
                                 wm_reached_reducer=reached)
            assert v == ws.V_STALE_PARKED, (age, reached)
            assert not ws.is_alerting(v)


def test_absent_state_is_unknown_not_an_alert_and_not_a_clean_bill():
    """A carrier written before the field existed, or by a box that has not
    pulled the writer yet. Benign -- alerting would flood for the whole rollout
    -- but it gets its OWN verdict so scan() can count what it could not judge
    (guard-4000: a fail-safe KEEP that never reports grows unbounded)."""
    for missing in (None, "", "   "):
        v = ws.classify_body(120.0, False, body_state=missing)
        assert v == ws.V_STALE_STATE_UNKNOWN
        assert not ws.is_alerting(v)
        # It must NOT be laundered into the earned-benign verdict: the two mean
        # different things and only one of them is evidence.
        assert v != ws.V_STALE_NO_CLAIM


def test_unrecognised_state_defaults_to_alerting():
    """Fail-safe direction: any future non-closed, non-parked state is by
    construction a LIVE state, and a live Body that stopped ticking is the
    condition this module hunts."""
    v = ws.classify_body(120.0, False, body_state="some-future-live-state")
    assert v == ws.V_STALLED_NO_CLOSE
    assert ws.is_alerting(v)


def test_a_held_claim_still_outranks_body_state():
    """The original alert is unchanged: a stale body holding a live claim is
    `stalled_with_claim` whatever its state says. A closed Body that still holds
    a claim is a stranded claim, which is a stall by a different route."""
    for state in (None, "active", "parked", "merged", "closed-pending-merge"):
        assert ws.classify_body(120.0, True, body_state=state) == \
            ws.V_STALLED_WITH_CLAIM


def test_state_partition_matches_body_manifest():
    """DRIFT PIN. worker_stall mirrors body-manifest's CLOSED_STATES rather than
    importing it (a probe module agent-watchdog loads every tick must not
    acquire an import that can fail). This test is what makes that safe: it
    loads the REAL module and fails loudly if the partition moves -- the same
    technique test_reducer_self_fence.py uses against its sibling.
    """
    spec = importlib.util.spec_from_file_location(
        "body_manifest_for_drift_check", CORE_SCRIPTS / "body-manifest.py")
    bm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bm)

    assert ws.CLOSED_BODY_STATES == frozenset(bm.CLOSED_STATES), (
        "worker_stall.CLOSED_BODY_STATES has drifted from body-manifest."
        "CLOSED_STATES -- update the mirror in worker_stall.py")
    assert ws.PARKED_BODY_STATE in bm.CLOSEABLE_STATES
    # : the park-cap alert mirrors the Body's own expiry cap.
    assert ws.PARK_MAX_MINUTES == bm.PARK_MAX_HOURS * 60.0, (
        "worker_stall.PARK_MAX_MINUTES has drifted from body-manifest."
        "PARK_MAX_HOURS -- update the mirror in worker_stall.py")
    # ...and its second signal reads the names the close and the merge write.
    assert ws.STAGED_WM_DIRNAME == bm._WORLD_STAGED_DIRNAME
    assert ws.WM_REACHED_SUFFIXES == (bm._STAGED_WM_SUFFIX, bm._STAGED_CONSUMED_SUFFIX)
    # EXHAUSTIVE, not merely consistent (guard-3948): every declared state must
    # land in exactly one branch of classify_body. A sixth state added to
    # VALID_STATES without a decision here would otherwise silently inherit the
    # alerting default, which is safe but unconsidered.
    for state in bm.VALID_STATES:
        v = ws.classify_body(120.0, False, body_state=state)
        if state in bm.CLOSED_STATES:
            assert v == ws.V_STALE_NO_CLAIM, state
        elif state == ws.PARKED_BODY_STATE:
            assert v == ws.V_STALE_PARKED, state
        else:
            assert v == ws.V_STALLED_NO_CLOSE, state


def test_boundary_is_inclusive_at_threshold():
    # At exactly the threshold the body is not YET stale (mirrors the
    # strict-greater boundary the sibling stalled classifier uses).
    assert ws.classify_body(60.0, True) == ws.V_ALIVE
    assert ws.classify_body(60.0000001, True) == ws.V_STALLED_WITH_CLAIM


def test_unreadable_carrier_is_never_a_stall():
    """An instrument fault must not present as the condition being hunted."""
    v = ws.classify_body(None, True)
    assert v == ws.V_UNREADABLE
    assert not ws.is_alerting(v)
    assert not ws.is_alerting(ws.classify_body(None, False))


def test_custom_threshold_is_honoured():
    assert ws.classify_body(30.0, True, stale_minutes=15.0) == ws.V_STALLED_WITH_CLAIM
    assert ws.classify_body(30.0, True, stale_minutes=45.0) == ws.V_ALIVE


def test_is_alerting_is_the_only_escalation_predicate():
    alerting = [v for v in (ws.V_ALIVE, ws.V_STALLED_WITH_CLAIM,
                            ws.V_STALE_NO_CLAIM, ws.V_UNREADABLE)
                if ws.is_alerting(v)]
    assert alerting == [ws.V_STALLED_WITH_CLAIM]


# -------------------------------------------------------------- live_claim_sids

def _write_store(p: Path, goals):
    p.write_text(json.dumps({"id": "asp-999", "goals": goals}) + "\n", encoding="utf-8")


def test_live_claim_sids_excludes_terminal_goals(tmp_path):
    store = tmp_path / "aspirations.jsonl"
    _write_store(store, [
        {"id": "g-1", "status": "in-progress", "claimed_by_sid": "live-sid"},
        {"id": "g-2", "status": "completed", "claimed_by_sid": "done-sid"},
        {"id": "g-3", "status": "skipped", "claimed_by_sid": "skip-sid"},
        {"id": "g-4", "status": "expired", "claimed_by_sid": "exp-sid"},
    ])
    m = ws.live_claim_sids(store)
    assert m == {"live-sid": "g-1"}


def test_live_claim_sids_fails_open_to_empty(tmp_path):
    # Fail-open direction is load-bearing: an empty map can only SUPPRESS
    # alerts, never manufacture one.
    assert ws.live_claim_sids(tmp_path / "nope.jsonl") == {}
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not json\n", encoding="utf-8")
    assert ws.live_claim_sids(bad) == {}


def test_live_claim_sids_skips_unclaimed(tmp_path):
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-1", "status": "pending"}])
    assert ws.live_claim_sids(store) == {}


# ------------------------------------------------------------------------ scan

def _carrier(agents_root: Path, agent: str, sid: str, host: str, ts: dt.datetime):
    d = agents_root / agent / "session"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"body-heartbeat-{sid}.json").write_text(
        json.dumps({"sid": sid, "agent": agent, "host": host,
                    "ts": ts.strftime("%Y-%m-%dT%H:%M:%S")}),
        encoding="utf-8",
    )


def test_scan_dead_body_is_silent(tmp_path, monkeypatch):
    """A 25h-old carrier with no claim -- the live-measured dead-body shape.

    Carries `body_state: merged` because that is what a genuinely-finished
    Body's carrier says once the close path mirrors its state (g-306-319). The
    silence is now EARNED from evidence rather than assumed from staleness.
    """
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "alpha", "sid": "b18c61fa", "read_via": "authoritative",
         "doc": {"sid": "b18c61fa", "host": "DESKTOP-X", "body_state": "merged",
                 "ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=1524.6)).strftime("%Y-%m-%dT%H:%M:%S")}},
    ]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-1", "status": "pending"}])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["scanned"] == 1
    assert rep["alerts"] == []
    assert rep["bodies"][0]["verdict"] == ws.V_STALE_NO_CLAIM
    # Coverage is reported, so a clean bill can be told from an unjudgeable one.
    assert rep["state_known"] == 1
    assert rep["state_unknown"] == 0


def test_scan_alerts_on_a_body_that_died_between_units(tmp_path, monkeypatch):
    """THE  CASE, end to end. Same carrier age and same absent claim as
    the dead-body test above -- the ONLY difference is that this Body never
    wrote a close. Before this change the two were byte-identical to the probe.
    """
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "alpha", "sid": "d1aec55b", "read_via": "authoritative",
         "doc": {"sid": "d1aec55b", "host": "cc-07", "body_state": "active",
                 "ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=1524.6)).strftime("%Y-%m-%dT%H:%M:%S")}},
    ]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-1", "status": "pending"}])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["scanned"] == 1
    assert len(rep["alerts"]) == 1
    a = rep["alerts"][0]
    assert a["verdict"] == ws.V_STALLED_NO_CLOSE
    assert a["held_goal"] is None, "the whole point: it holds no claim"
    assert a["body_state"] == "active"
    assert a["host"] == "cc-07"
    assert rep["state_known"] == 1


_PARK_NOW = dt.datetime(2026, 9, 29, 8, 0)


def _parked_carrier(sid, minutes, host="cc-10"):
    return {"agent": "alpha", "sid": sid, "read_via": "authoritative",
            "doc": {"sid": sid, "host": host, "body_state": "parked",
                    "ts": (_PARK_NOW - dt.timedelta(minutes=minutes)).strftime(
                        "%Y-%m-%dT%H:%M:%S")}}


def test_scan_alerts_only_on_a_park_whose_wm_never_reached_the_reducer(
        tmp_path, monkeypatch):
    """THE  CASE, end to end, in ONE scan (guard-4166):
      0rbit000 -- inside the cap, between orbits: the positive control, silent;
      c1osed00 -- past the cap, but its WM was merged: a Body that closed on a
                  box that could not publish its carrier (the measured 21), silent;
      b34aa80f -- past the cap and nothing staged or consumed: THE ALERT.
    The staged listing is read once, and only because a carrier is past the cap.
    """
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        _parked_carrier("0rbit000", 3 * 60.0),
        _parked_carrier("c1osed00", ws.PARK_MAX_MINUTES + 600.0),
        _parked_carrier("b34aa80f", ws.PARK_MAX_MINUTES + 37.5),
    ]))
    reads = []

    def _staged(world_root, agent):
        reads.append((world_root, agent))
        return {"c1osed00", "someone-else"}, "authoritative"

    monkeypatch.setattr(ws, "read_staged_units", _staged)
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-1", "status": "pending"}])
    rep = ws.scan(tmp_path, store, now=_PARK_NOW)
    by_sid = {b["sid"]: (b["verdict"], b["wm_reached_reducer"]) for b in rep["bodies"]}
    assert by_sid == {"0rbit000": (ws.V_STALE_PARKED, None),
                      "c1osed00": (ws.V_STALE_PARKED, True),
                      "b34aa80f": (ws.V_STALLED_PARKED, False)}
    assert [a["sid"] for a in rep["alerts"]] == ["b34aa80f"]
    assert rep["alerts"][0]["held_goal"] is None
    assert reads == [(tmp_path, "alpha")], "one read per agent, world-rooted"
    assert rep["parked_past_cap_unjudged"] == 0
    assert rep["state_known"] == 3 and rep["state_unknown"] == 0


def test_scan_reads_no_staged_listing_when_no_park_is_past_the_cap(tmp_path, monkeypatch):
    """The second signal costs a store read, so it must stay off the common path."""
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        _parked_carrier("0rbit000", 3 * 60.0)]))

    def _must_not_read(*a):
        raise AssertionError("staged listing read with no park past the cap")

    monkeypatch.setattr(ws, "read_staged_units", _must_not_read)
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-1", "status": "pending"}])
    rep = ws.scan(tmp_path, store, now=_PARK_NOW)
    assert rep["alerts"] == [] and rep["rows_dropped"] == 0


def test_scan_never_condemns_a_park_on_an_unreadable_staged_listing(tmp_path, monkeypatch):
    """A blind read is not evidence of absence: silent, but COUNTED (guard-3489)."""
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        _parked_carrier("b34aa80f", ws.PARK_MAX_MINUTES + 37.5),
        _parked_carrier("68a6619f", ws.PARK_MAX_MINUTES + 900.0, host="cc-13"),
    ]))
    monkeypatch.setattr(ws, "read_staged_units",
                        lambda world_root, agent: (None, "unreadable: OSError: x"))
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-1", "status": "pending"}])
    rep = ws.scan(tmp_path, store, now=_PARK_NOW)
    assert rep["alerts"] == []
    assert {b["verdict"] for b in rep["bodies"]} == {ws.V_STALE_PARKED}
    assert rep["parked_past_cap_unjudged"] == 2


def test_read_staged_units_counts_only_a_staged_or_consumed_wm(tmp_path, monkeypatch):
    """Only `-wm.yaml` (staged) and `-wm.consumed` (merged) prove the WM reached
    the reducer; a baseline, hash or eviction archive alone does not."""
    seen = []

    class _Backend:
        def list_dir(self, path):
            seen.append(Path(path))
            return ["aaaa-wm.yaml", "bbbb-wm.consumed", "cccc-wm-baseline.yaml",
                    "dddd-wm.hash", "eeee-capture-evictions-archive.jsonl"]

    mod = type(sys)("storage_backend")
    mod.get_backend = lambda: _Backend()
    monkeypatch.setitem(sys.modules, "storage_backend", mod)
    units, via = ws.read_staged_units(tmp_path, "alpha")
    assert units == {"aaaa", "bbbb"} and via == "authoritative"
    assert seen == [(tmp_path / "body-staged-wm" / "alpha").resolve()]

    class _Broken:
        def list_dir(self, path):
            raise OSError("store unreachable")

    mod.get_backend = lambda: _Broken()
    units, via = ws.read_staged_units(tmp_path, "alpha")
    assert units is None and via.startswith("unreadable: OSError")


def test_scan_counts_bodies_it_could_not_judge(tmp_path, monkeypatch):
    """A pre-rollout carrier is silent -- and SAID to be unjudged. Without the
    count, an all-legacy fleet reports `alerts: []` in the same bytes as a fleet
    with nothing wrong (guard-3489)."""
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "alpha", "sid": "old00001", "read_via": "authoritative",
         "doc": {"sid": "old00001", "host": "cc-01",
                 "ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=900)).strftime("%Y-%m-%dT%H:%M:%S")}},
    ]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-1", "status": "pending"}])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["alerts"] == []
    assert rep["bodies"][0]["verdict"] == ws.V_STALE_STATE_UNKNOWN
    assert rep["state_unknown"] == 1
    assert rep["state_known"] == 0

    # The legacy population must NOT flip degraded_read -- it would be true on
    # every box until the writer propagates fleet-wide, and a flag that fires
    # constantly stops being read. Asserted DIFFERENTIALLY against a control
    # identical but for the one variable, because degraded_read is a disjunction
    # over five legs and this fixture already trips one of them
    # (claims_read_via == "none", a property of the tmp claim store). An absolute
    # `is False` here would test that unrelated leg and fail for a reason that
    # has nothing to do with state coverage.
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "alpha", "sid": "old00001", "read_via": "authoritative",
         "doc": {"sid": "old00001", "host": "cc-01", "body_state": "merged",
                 "ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=900)).strftime("%Y-%m-%dT%H:%M:%S")}},
    ]))
    control = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert control["state_unknown"] == 0, "control must differ in the variable"
    assert control["degraded_read"] == rep["degraded_read"], (
        "an unjudgeable state changed degraded_read; it must not")


def test_scan_stalled_worker_alerts_and_names_the_goal(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "foxtrot", "sid": "3ebc753b", "read_via": "authoritative",
         "doc": {"sid": "3ebc753b", "host": "cc-08",
                 "ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=125)).strftime("%Y-%m-%dT%H:%M:%S")}},
    ]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [
        {"id": "g-306-240", "status": "in-progress", "claimed_by_sid": "3ebc753b"},
    ])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert len(rep["alerts"]) == 1
    a = rep["alerts"][0]
    assert a["verdict"] == ws.V_STALLED_WITH_CLAIM
    assert a["held_goal"] == "g-306-240"
    assert a["host"] == "cc-08"
    assert a["carrier_age_minutes"] == pytest.approx(125.0, abs=0.2)


def test_scan_fires_before_the_stranded_claim_grace(tmp_path, monkeypatch):
    """The whole point of the threshold: alert BEFORE the 120m silent release,
    and before the ~89m at which a human noticed in the motivating incident."""
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "foxtrot", "sid": "s1", "read_via": "authoritative",
         "doc": {"sid": "s1", "host": "cc-08",
                 "ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=61)).strftime("%Y-%m-%dT%H:%M:%S")}},
    ]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g-x", "status": "in-progress", "claimed_by_sid": "s1"}])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert len(rep["alerts"]) == 1
    assert rep["alerts"][0]["carrier_age_minutes"] < 89.0
    assert rep["alerts"][0]["carrier_age_minutes"] < 120.0


def test_scan_reports_degraded_read(tmp_path, monkeypatch):
    """A local-mirror scan must be distinguishable from a complete one -- a
    degraded all-clear is not an all-clear (guard-1760)."""
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "zeta", "sid": "s", "read_via": "local-mirror",
         "doc": {"sid": "s", "host": "cc-02",
                 "ts": dt.datetime(2026, 8, 6, 16, 0).strftime("%Y-%m-%dT%H:%M:%S")}},
    ]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["degraded_read"] is True


def test_scan_unreadable_carrier_does_not_alert(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "zeta", "sid": "s", "read_via": "authoritative", "doc": {"sid": "s"}},
    ]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g", "status": "in-progress", "claimed_by_sid": "s"}])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["alerts"] == []
    assert rep["bodies"][0]["verdict"] == ws.V_UNREADABLE


def test_scan_local_mirror_enumeration_finds_carriers(tmp_path):
    """Exercise the real fallback enumerator, not a monkeypatch.

    The `or rows == []` escape this assertion used to carry is DELETED. It made
    the test pass on exactly the defect the enumerator had -- a silent empty
    result -- so the corpus itself sanctioned the bug (guard-1639: assert the
    collection is non-empty before trusting what you conclude from it). The
    carrier is on disk, so finding it is the only acceptable outcome; if the
    authoritative path is what answers in this env, `complete` is True and the
    row is still there.
    """
    agents = tmp_path / "agents"
    _carrier(agents, "zeta", "sid-a", "cc-02", dt.datetime(2026, 8, 6, 15, 55))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rows, meta = ws.enumerate_carriers(agents)
    assert rows, f"carrier is on disk but enumeration returned empty; meta={meta}"
    assert any(r["sid"] == "sid-a" for r in rows), rows
    assert meta["read_via"] in ("authoritative", "local-mirror"), meta


# ── Fresh-eyes regressions (found reviewing this file's own first version) ───

def test_partial_pagination_failure_does_not_duplicate(tmp_path, monkeypatch):
    """Fail on the SECOND page, not the first.

    The original enumerate_carriers appended authoritative rows into the same
    list the local-mirror fallback then extended, so a mid-pagination failure
    yielded the same sid twice -- once per read path -- and double-counted it in
    alerts. Total-success and total-failure both hide this, which is exactly
    what the first test pass exercised.
    """
    agents = tmp_path / "agents"
    _carrier(agents, "zeta", "sid-a", "cc-02", dt.datetime(2026, 8, 6, 15, 55))

    class _Pag:
        def paginate(self, **kw):
            yield {"Contents": [{"Key": "e/agents/zeta/session/body-heartbeat-sid-a.json"}]}
            raise RuntimeError("throttled on page 2")

    class _S3:
        def list_objects_v2(self, **kw):
            return {"CommonPrefixes": [{"Prefix": "e/agents/zeta/"}]}

        def get_paginator(self, _n):
            return _Pag()

        def get_object(self, **kw):
            raise RuntimeError("unused")

    class _B:
        bucket = "b"
        s3 = _S3()

        def _s3_key(self, p):
            return "e/agents/_probe/session/body-heartbeat-x.json"

    import types
    monkeypatch.setitem(
        sys.modules, "storage_backend",
        types.SimpleNamespace(get_backend=lambda: _B()),
    )
    rows, meta = ws.enumerate_carriers(agents)
    sids = [r["sid"] for r in rows]
    assert len(sids) == len(set(sids)), f"duplicate carriers after partial failure: {sids}"
    assert all(r["read_via"] == "local-mirror" for r in rows), rows
    # A mirror answer is never `complete` -- it is a read-through cache, so it
    # cannot see a carrier this box never pulled (guard-980).
    assert meta["read_via"] == "local-mirror"
    assert meta["complete"] is False, meta


def test_read_claims_reports_provenance(tmp_path):
    """The condemning half of the join must say which layer produced it.

    A stale local store is fully readable and confidently wrong, so 'I got a
    claim map' is not the same as 'I got the current claim map' (guard-1753).
    """
    store = tmp_path / "a.jsonl"
    _write_store(store, [{"id": "g", "status": "in-progress", "claimed_by_sid": "s"}])
    claims, via = ws.read_claims(store)
    assert claims == {"s": "g"}
    assert via in ("authoritative", "local-mirror"), via
    empty, via2 = ws.read_claims(tmp_path / "missing.jsonl")
    assert empty == {}
    assert via2 in ("authoritative", "none"), via2


@pytest.mark.parametrize("read", ["queue", "carriers"])
def test_a_store_under_another_checkout_does_not_bring_its_code(tmp_path, monkeypatch, read):
    """A linked worktree reads the main checkout's world. Both reads used to take core/scripts from the
    path of the data and put it first on sys.path, so a later import or reload in the same process ran the
    other checkout's code: after test_body_row_reaper.py, importlib.reload(_paths) gave the LIVE root."""
    other = tmp_path / "main-checkout"
    foreign = other / "core" / "scripts"
    foreign.mkdir(parents=True)
    (other / "agents").mkdir()
    store = other / ".mind-data" / "world" / "aspirations.jsonl"
    store.parent.mkdir(parents=True)
    _write_store(store, [{"id": "g", "status": "in-progress", "claimed_by_sid": "s"}])
    monkeypatch.setattr(sys, "path", list(sys.path))

    if read == "queue":
        assert ws.read_claims(store)[0] == {"s": "g"}, "positive control: the store was read"
    else:
        ws.enumerate_carriers(other / "agents")

    assert str(foreign) not in sys.path


def test_read_claims_distinguishes_empty_from_unreadable(tmp_path, monkeypatch):
    """An empty map is an ANSWER; provenance must not be keyed off truthiness.

    The first version wrote `"local-mirror" if local else "none"`, so a store
    that was read fine and simply holds no live claims reported the SAME
    `"none"` as a store that could not be opened at all. That defeats the one
    question the field exists to answer (guard-1753). Force the authoritative
    leg to fail so both cases take the local path, which is where they were
    indistinguishable.
    """
    import types
    monkeypatch.setitem(
        sys.modules, "storage_backend",
        types.SimpleNamespace(
            get_backend=lambda: (_ for _ in ()).throw(RuntimeError("backend down"))),
    )
    readable_but_empty = tmp_path / "empty.jsonl"
    _write_store(readable_but_empty, [{"id": "g-1", "status": "pending"}])
    claims_a, via_a = ws.read_claims(readable_but_empty)
    claims_b, via_b = ws.read_claims(tmp_path / "does-not-exist.jsonl")

    assert claims_a == {} and claims_b == {}, (claims_a, claims_b)
    assert via_a == "local-mirror", f"a readable store is an answer, got {via_a!r}"
    assert via_b == "none", f"an unreadable store is not, got {via_b!r}"
    assert via_a != via_b, "empty and unreadable must be distinguishable"


def _force_local_leg(monkeypatch):
    """Make read_claims take the local path, as the sibling tests above do."""
    import types
    monkeypatch.setitem(
        sys.modules, "storage_backend",
        types.SimpleNamespace(
            get_backend=lambda: (_ for _ in ()).throw(RuntimeError("backend down"))),
    )


def test_read_claims_union_sees_an_agent_queue_only_claim(tmp_path, monkeypatch):
    """: a SID whose ONLY claim is agent-queue-side still holds a claim.

    This is the whole point of the union. `body_row_reaper` reaps on exactly one
    condition — `holds_live_claim == False` — so a claim the map cannot see is a
    claim that does not protect its Body. Reading the world queue alone made an
    agent-queue-only claim indistinguishable from no claim at all, and the reap
    that follows orphans in-flight work rather than cleaning up after it.
    """
    _force_local_leg(monkeypatch)
    world = tmp_path / "world.jsonl"
    agent = tmp_path / "agent.jsonl"
    _write_store(world, [{"id": "g-1", "status": "in-progress", "claimed_by_sid": "w"}])
    _write_store(agent, [{"id": "g-2", "status": "pending", "claimed_by_sid": "a"}])

    world_only, _ = ws.read_claims(world)
    assert "a" not in world_only, "premise: the world queue cannot see this claim"

    merged, via = ws.read_claims_union(world, agent)
    assert merged == {"w": "g-1", "a": "g-2"}, merged
    assert via == "local-mirror", via

    # And the direction that matters: unioning can only ADD claims, so it can
    # only turn a reap into a keep. Every world-visible claim survives.
    assert set(world_only).issubset(merged), (world_only, merged)


def test_read_claims_union_reports_the_weakest_provenance(tmp_path, monkeypatch):
    """One readable half must never launder an unreadable one.

    The caller declines the reap on `provenance == "none"`, so reporting the
    better half here would hand it a partial map wearing a good-read label —
    which is the guard-1753 masquerade, and would make the union hollow exactly
    when a store is down.
    """
    _force_local_leg(monkeypatch)
    world = tmp_path / "world.jsonl"
    _write_store(world, [{"id": "g-1", "status": "in-progress", "claimed_by_sid": "w"}])

    merged, via = ws.read_claims_union(world, tmp_path / "does-not-exist.jsonl")
    assert merged == {"w": "g-1"}, merged
    assert via == "none", f"an unread half must degrade the verdict, got {via!r}"

    _, via2 = ws.read_claims_union(world, world)
    assert via2 == "local-mirror", via2
    assert ws.read_claims_union()[1] == "none", "no stores answered is not a good read"


def test_read_claims_union_normalises_an_unrecognised_provenance(tmp_path, monkeypatch):
    """An unknown provenance must NORMALISE to "none", not pass through.

    Found by the fresh-eyes pass on the commit that added the union. Ranking an
    unknown value lowest is only half the job: the caller declines on the VALUE
    (`via == "none"` in stranded-claim-sweep), so propagating the raw string
    would rank it weakest AND clear the decline test — the ranking and the
    predicate disagreeing about what "untrusted" means. Unreachable today
    (read_claims returns three literals) and pinned anyway, because the two
    halves live in different files and only this test couples them.
    """
    world = tmp_path / "world.jsonl"
    _write_store(world, [{"id": "g-1", "status": "in-progress", "claimed_by_sid": "w"}])
    monkeypatch.setattr(ws, "read_claims", lambda p: ({"w": "g-1"}, "some-future-layer"))

    merged, via = ws.read_claims_union(world)
    assert merged == {"w": "g-1"}, "claims still merge — only the label is normalised"
    assert via == "none", f"an unrecognised provenance must not be trusted, got {via!r}"

    # And the ranking half still holds: an unknown half degrades a good one.
    seen = iter(["authoritative", "some-future-layer"])
    monkeypatch.setattr(ws, "read_claims", lambda p: ({}, next(seen)))
    assert ws.read_claims_union(world, world)[1] == "none"


def test_scan_marks_degraded_when_claims_are_not_authoritative(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "zeta", "sid": "s", "read_via": "authoritative",
         "doc": {"sid": "s", "ts": "2026-08-06T15:59:00"}},
    ]))
    monkeypatch.setattr(ws, "read_claim_pairs_union", lambda *s: ({}, "local-mirror"))
    rep = ws.scan(tmp_path, tmp_path / "a.jsonl", now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["claims_read_via"] == "local-mirror"
    assert rep["degraded_read"] is True


# ── Fresh-eyes round 2: the silent all-clear () ────────────────────
# guard-2521: the defect was "a wrong VALUE reaches the caller", so these are
# parametrized per ROUTE to that value, not per fix. THREE routes reached a
# bare `[]` and only ONE of them raised, so widening the fallback's exception
# trigger -- the obvious fix -- would have covered 1 of 3.

def _backend(monkeypatch, s3_obj):
    import types
    monkeypatch.setitem(
        sys.modules, "storage_backend",
        types.SimpleNamespace(get_backend=lambda: types.SimpleNamespace(
            bucket="b", s3=s3_obj,
            _s3_key=lambda p: "e/agents/_probe/session/body-heartbeat-x.json")),
    )


class _OkPag:
    def paginate(self, **kw):
        return iter(())


@pytest.mark.parametrize("route", ["empty_roster", "bad_probe_key", "mirror_empty"])
def test_no_route_returns_a_bare_empty_claiming_completeness(route, tmp_path, monkeypatch):
    """Every route to `[]` must state that it could not answer.

    Production shape matters here: real boto3 ALWAYS returns a paginator from
    get_paginator, so a mock that raises there triggers the fallback and gives
    a FALSE CLEAR. That is how the first probe of this defect exonerated it
    (rb-5235 -- canonical INVOCATION, not just canonical binary).
    """
    agents = tmp_path / "agents"
    if route == "mirror_empty":
        agents.mkdir(parents=True)          # exists, but holds no agent dirs
    else:
        (agents / "zeta" / "session").mkdir(parents=True)

    import types
    if route == "bad_probe_key":
        monkeypatch.setitem(
            sys.modules, "storage_backend",
            types.SimpleNamespace(get_backend=lambda: types.SimpleNamespace(
                bucket="b", s3=types.SimpleNamespace(),
                _s3_key=lambda p: "no-probe-segment-here.json")),
        )
    else:
        _backend(monkeypatch, types.SimpleNamespace(
            list_objects_v2=lambda **kw: {"IsTruncated": False, "KeyCount": 0},
            get_paginator=lambda _n: _OkPag(),
            get_object=lambda **kw: (_ for _ in ()).throw(AssertionError("unreached")),
        ))

    rows, meta = ws.enumerate_carriers(agents)
    assert rows == [], f"route {route} unexpectedly found carriers: {rows}"
    assert meta["complete"] is False, (
        f"route {route} returned an EMPTY list marked complete -- that is the "
        f"confident all-clear this fix exists to remove; meta={meta}")
    assert meta["reason"], f"route {route} gave no reason for an unanswerable scan"


def test_authoritative_roster_with_no_carriers_is_a_real_answer(tmp_path, monkeypatch):
    """The other side of the ranking (guard-1686): do NOT fall through on a
    merely-empty result. A fleet with zero live bodies is a legitimate empty,
    and treating it as failure would make `complete` meaningless."""
    import types
    agents = tmp_path / "agents"
    (agents / "zeta" / "session").mkdir(parents=True)
    _backend(monkeypatch, types.SimpleNamespace(
        list_objects_v2=lambda **kw: {"CommonPrefixes": [{"Prefix": "e/agents/zeta/"}]},
        get_paginator=lambda _n: _OkPag(),
        get_object=lambda **kw: (_ for _ in ()).throw(AssertionError("unreached")),
    ))
    rows, meta = ws.enumerate_carriers(agents)
    assert rows == []
    assert meta["complete"] is True, meta
    assert meta["read_via"] == "authoritative"
    assert meta["agents_enumerated"] == 1


def test_scan_reports_unanswerable_enumeration_as_degraded(tmp_path, monkeypatch):
    """A zero scan must never read as healthy when nothing could be enumerated."""
    monkeypatch.setattr(ws, "enumerate_carriers",
                        lambda root: ([], {"read_via": "none", "complete": False,
                                           "agents_enumerated": 0, "reason": "prefix wrong"}))
    monkeypatch.setattr(ws, "read_claim_pairs_union", lambda *s: ({}, "authoritative"))
    rep = ws.scan(tmp_path, tmp_path / "a.jsonl", now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["scanned"] == 0 and rep["alerts"] == []
    assert rep["degraded_read"] is True, (
        "scanned=0 with an unanswerable enumeration reported as a clean scan")
    assert rep["enumeration"]["complete"] is False


@pytest.mark.parametrize("stamp", ["2026-08-06T14:00:00Z", "2026-08-06T14:00:00z",
                                   "2026-08-06T14:00:00+00:00", "2026-08-06T14:00:00"])
def test_parse_iso_never_returns_an_aware_datetime(stamp):
    """An aware datetime raises TypeError against a naive `now`, and that raise
    escaped the WHOLE scan. Fixed at the value (guard-2521), so no caller can
    receive one regardless of the offset form."""
    parsed = ws._parse_iso(stamp)
    assert parsed is not None, stamp
    assert parsed.tzinfo is None, f"{stamp!r} produced an aware datetime"
    (dt.datetime(2026, 8, 6, 16, 0) - parsed)   # must not raise


def test_one_malformed_carrier_does_not_silence_the_whole_scan(tmp_path, monkeypatch):
    """The blast-radius regression: one bad row must cost one row, not the fleet.

    Before the per-row guard, a single carrier raising took out every other
    body's verdict -- measured with 2 genuinely-stalled bodies producing ZERO
    events. The evidence must survive too (guard-1893): count the drop, keep
    the first error.
    """
    class _Boom:
        # A doc whose .get() raises -- stands in for any malformed shape,
        # without depending on _parse_iso still being the thing that breaks.
        def get(self, *a, **k):
            raise TypeError("malformed carrier doc")

    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "zeta", "sid": "good-1", "read_via": "authoritative",
         "doc": {"ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=200)).strftime("%Y-%m-%dT%H:%M:%S")}},
        {"agent": "foxtrot", "sid": "bad-row", "read_via": "authoritative",
         "doc": _Boom()},
        {"agent": "echo", "sid": "good-2", "read_via": "authoritative",
         "doc": {"ts": (dt.datetime(2026, 8, 6, 16, 0)
                        - dt.timedelta(minutes=300)).strftime("%Y-%m-%dT%H:%M:%S")}},
    ], agents=3))
    store = tmp_path / "a.jsonl"
    _write_store(store, [
        {"id": "g-A", "status": "in-progress", "claimed_by_sid": "good-1"},
        {"id": "g-C", "status": "in-progress", "claimed_by_sid": "good-2"},
    ])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))

    assert rep["scanned"] == 2, "the two good rows must still be scanned"
    assert len(rep["alerts"]) == 2, f"both stalled bodies must alert: {rep['alerts']}"
    assert {a["held_goal"] for a in rep["alerts"]} == {"g-A", "g-C"}
    # The evidence survived rather than being swallowed.
    assert rep["rows_dropped"] == 1
    assert "TypeError" in (rep["first_drop_error"] or ""), rep["first_drop_error"]
    assert rep["degraded_read"] is True


def test_scan_flags_the_asymmetry_when_every_row_is_lost(tmp_path, monkeypatch):
    """guard-1893's detectable invariant: non-empty IN, empty OUT. An empty
    fleet and a fleet whose every row raised produce the same `bodies` list
    and must not read the same."""
    class _Boom:
        def get(self, *a, **k):
            raise ValueError("bad")

    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([
        {"agent": "zeta", "sid": "x", "read_via": "authoritative", "doc": _Boom()},
    ]))
    monkeypatch.setattr(ws, "read_claim_pairs_union", lambda *s: ({}, "authoritative"))
    rep = ws.scan(tmp_path, tmp_path / "a.jsonl", now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["carriers_found"] == 1 and rep["scanned"] == 0
    assert rep["enumeration_lost_everything"] is True
    assert rep["degraded_read"] is True


def test_probe_emits_a_blind_event_rather_than_going_silent(tmp_path, monkeypatch):
    """The caller half of guard-1893, and guard-1977: a diagnostic added to end
    a silent failure becomes the next silent layer unless its OWN failure mode
    is loud. A blind scan previously emitted zero events -- byte-identical to
    'all bodies healthy'."""
    probe = WD.WorkerStallProbe(WD.WatchdogContext(
        agent_name="zeta", agent_dir=tmp_path / "agents" / "zeta",
        project_root_path=tmp_path))
    probe.initialize()

    blind = {"bodies": [], "alerts": [], "scanned": 0, "carriers_found": 0,
             "rows_dropped": 0, "first_drop_error": None,
             "enumeration_lost_everything": False, "claims_read_via": "authoritative",
             "stale_minutes": 60.0, "degraded_read": True,
             "enumeration": {"read_via": "none", "complete": False,
                             "agents_enumerated": 0, "reason": "prefix wrong"}}
    monkeypatch.setattr(WD, "scan", lambda *a, **k: blind, raising=False)
    import worker_stall as _ws
    monkeypatch.setattr(_ws, "scan", lambda *a, **k: blind)

    names = [e.event for e in probe.check()]
    assert "worker_stall_probe_blind" in names, f"blind scan went silent: {names}"

    # Edge-triggered, not level-triggered: once per episode, not every tick.
    # Written as a plain `not in` rather than an `or`-chain -- an `or` here can
    # pass vacuously, which is the same shape as the `or rows == []` sanction
    # this goal deleted from test_scan_local_mirror_enumeration_finds_carriers.
    second = [e.event for e in probe.check()]
    assert "worker_stall_probe_blind" not in second, f"re-fired on tick 2: {second}"

    # And it must CLEAR: a blind probe that can never go healthy again is a
    # stuck alarm, which trains the reader to ignore it.
    healthy = dict(blind, degraded_read=False, enumeration={
        "read_via": "authoritative", "complete": True,
        "agents_enumerated": 3, "reason": None})
    monkeypatch.setattr(_ws, "scan", lambda *a, **k: healthy)
    assert "worker_stall_probe_blind_cleared" in [e.event for e in probe.check()]


# ── Unreadable carriers () ─────────────────────────────────────────
# The swallow at the per-object GET (`except Exception: doc = {}`) turned an
# unfetchable carrier into an `unreadable` VERDICT that no completeness field
# could see: the ROSTER listing succeeds, so `complete` stays True; nothing
# raises, so `rows_dropped` is 0; the rows survive into `bodies`, so
# `enumeration_lost_everything` is False. A fleet where NOT ONE carrier could
# be read therefore reported `alerts: [], degraded_read: false` -- a confident
# all-clear from a probe that had seen nothing.


def _pin_claims(monkeypatch, claims=None):
    """Hold the CLAIMS leg at authoritative so `degraded_read` reflects only the
    carrier terms. Without this the assertions below pass for the wrong reason:
    a tmp store is not in the object store, so the claim read falls back to the
    mirror and `claims_via != 'authoritative'` flips `degraded_read` on its own
    (measured while building these tests -- it made a one-bad-carrier scan read
    True and would have masked the outcome-3 case entirely). Pins the reader
    scan() joins on, `read_claim_pairs_union`; `claims` is a sid -> goal map and
    becomes wildcard (None, sid) pairs, which match any agent."""
    pairs = {(None, sid): goal for sid, goal in (claims or {}).items()}
    monkeypatch.setattr(ws, "read_claim_pairs_union", lambda *s: (pairs, "authoritative"))


def _blank(sid, agent="a"):
    """A carrier whose GET failed: the swallow leaves an empty doc behind."""
    return {"agent": agent, "sid": sid, "read_via": "authoritative", "doc": {}}


def _live(sid, now, age_minutes, agent="a"):
    return {"agent": agent, "sid": sid, "read_via": "authoritative",
            "doc": {"host": "h",
                    "ts": (now - dt.timedelta(minutes=age_minutes)
                           ).strftime("%Y-%m-%dT%H:%M:%S")}}


def test_all_unreadable_carriers_are_not_a_clean_scan(tmp_path, monkeypatch):
    """Outcome 1. Every OTHER degradation term is deliberately held clean here --
    complete=True, dropped=0, lost_everything=False, claims authoritative, no
    mirror row -- so the flag can only be carried by the all-unreadable term.
    A test that let another term fire would pass without the fix."""
    _pin_claims(monkeypatch)
    now = dt.datetime(2026, 8, 6, 16, 0)
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum(
        [_blank("s1"), _blank("s2"), _blank("s3")],
        read_errors=3, first_read_error="ClientError: AccessDenied"))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rep = ws.scan(tmp_path, store, now=now)

    assert rep["all_carriers_unreadable"] is True
    assert rep["degraded_read"] is True, rep
    # The pre-fix shape, pinned so a future refactor cannot quietly restore it:
    # these three read exactly as they did when the bug shipped.
    assert rep["enumeration"]["complete"] is True
    assert rep["rows_dropped"] == 0
    assert rep["enumeration_lost_everything"] is False
    # And the rows are still REPORTED -- suppressing them would trade one silent
    # failure for another.
    assert rep["scanned"] == 3
    assert all(b["verdict"] == ws.V_UNREADABLE for b in rep["bodies"])


def test_one_unreadable_carrier_does_not_void_the_scan(tmp_path, monkeypatch):
    """Outcome 3. Two healthy bodies still bound the fleet, so one dead carrier
    must not discount the whole report -- a finished body's carrier can be
    unreadable, and a flag that fires on the common case stops being read.

    The `carrier_read_errors == 1` assertion is the POSITIVE CONTROL (guard-2791):
    without it, `degraded_read is False` would pass identically if the counter
    were dead, which is the outcome most likely to be built on."""
    _pin_claims(monkeypatch)
    now = dt.datetime(2026, 8, 6, 16, 0)
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum(
        [_live("s1", now, 5), _live("s2", now, 5), _blank("s3")],
        read_errors=1, first_read_error="ClientError: SlowDown"))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rep = ws.scan(tmp_path, store, now=now)

    assert rep["carrier_read_errors"] == 1, "counter is dead -- the False below proves nothing"
    assert rep["all_carriers_unreadable"] is False
    assert rep["degraded_read"] is False, rep


def test_unreadable_by_corrupt_timestamp_voids_with_zero_read_errors(tmp_path, monkeypatch):
    """guard-345: the same symptom via a route with NO read failure at all. The
    GET succeeded, the JSON parsed, and `ts` is junk -- `_parse_iso` returns None
    and the verdict is `unreadable` all the same. This is why the asymmetry is
    keyed on the VERDICT and not on `carrier_read_errors`; a counter-keyed fix
    would leave this route (and the missing-`ts` route) exactly as silent as
    before."""
    _pin_claims(monkeypatch)
    now = dt.datetime(2026, 8, 6, 16, 0)
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum(
        [{"agent": "a", "sid": "s1", "read_via": "authoritative",
          "doc": {"host": "h", "ts": "not-a-date"}}]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rep = ws.scan(tmp_path, store, now=now)

    assert rep["carrier_read_errors"] == 0, "no GET failed -- the counter must not claim one"
    assert rep["all_carriers_unreadable"] is True
    assert rep["degraded_read"] is True


def test_empty_fleet_is_not_reported_as_unreadable(tmp_path, monkeypatch):
    """The `bool(bodies)` guard. An empty fleet is a real answer, and flagging it
    would make the fix a false-alarm generator -- the mirror of the bug."""
    _pin_claims(monkeypatch)
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([]))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rep = ws.scan(tmp_path, store, now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["all_carriers_unreadable"] is False
    assert rep["degraded_read"] is False, rep


def test_read_error_count_surfaces_in_both_meta_and_scan(tmp_path, monkeypatch):
    """Outcome 2, both halves. A caller reading only the summary must still see
    the failure; a caller reading the enumeration meta must too."""
    _pin_claims(monkeypatch)
    now = dt.datetime(2026, 8, 6, 16, 0)
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum(
        [_live("s1", now, 5), _blank("s2")],
        read_errors=1, first_read_error="EndpointConnectionError: could not connect"))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rep = ws.scan(tmp_path, store, now=now)

    assert rep["enumeration"]["carrier_read_errors"] == 1
    assert "EndpointConnectionError" in rep["enumeration"]["first_carrier_read_error"]
    assert rep["carrier_read_errors"] == 1
    assert "EndpointConnectionError" in rep["first_carrier_read_error"]


def test_mirror_enumeration_counts_an_unreadable_carrier_file(tmp_path):
    """Exercise the REAL enumerator against the second swallow site, not a
    monkeypatch. A carrier file that is not valid JSON is the on-disk twin of a
    failed GET, and it was swallowed identically."""
    agents = tmp_path / "agents"
    _carrier(agents, "zeta", "good", "cc-02", dt.datetime(2026, 8, 6, 15, 55))
    bad = agents / "zeta" / "session" / "body-heartbeat-corrupt.json"
    bad.write_text("{not json at all", encoding="utf-8")

    rows, meta = ws.enumerate_carriers(agents)
    assert rows, f"carriers are on disk but enumeration returned empty; meta={meta}"
    if meta["read_via"] == "local-mirror":
        assert meta["carrier_read_errors"] >= 1, meta
        assert meta["first_carrier_read_error"], meta
    # Either path must expose the keys -- a caller cannot branch on read_via.
    assert "carrier_read_errors" in meta and "first_carrier_read_error" in meta


def test_probe_goes_blind_when_every_carrier_is_unreadable(tmp_path, monkeypatch):
    """The consumer half. The watchdog re-derives its own `blind` predicate
    rather than reading `degraded_read`, so it missed this case for the identical
    reason -- and a probe that emits no events on a fleet it cannot see is the
    silent all-clear one layer up."""
    probe = WD.WorkerStallProbe(WD.WatchdogContext(
        agent_name="zeta", agent_dir=tmp_path / "agents" / "zeta",
        project_root_path=tmp_path))
    probe.initialize()

    unreadable = {
        "bodies": [{"agent": "a", "sid": "s1", "host": None,
                    "carrier_age_minutes": None, "held_goal": None,
                    "verdict": ws.V_UNREADABLE, "read_via": "authoritative"}],
        "alerts": [], "scanned": 1, "carriers_found": 1,
        "rows_dropped": 0, "first_drop_error": None,
        "enumeration_lost_everything": False, "claims_read_via": "authoritative",
        "stale_minutes": 60.0, "degraded_read": True,
        "carrier_read_errors": 1,
        "first_carrier_read_error": "ClientError: AccessDenied",
        "all_carriers_unreadable": True,
        # complete=True is the point: every field the probe checked BEFORE the
        # fix reads clean here.
        "enumeration": {"read_via": "authoritative", "complete": True,
                        "agents_enumerated": 1, "reason": None,
                        "carrier_read_errors": 1,
                        "first_carrier_read_error": "ClientError: AccessDenied"},
    }
    import worker_stall as _ws
    monkeypatch.setattr(_ws, "scan", lambda *a, **k: unreadable)

    events = probe.check()
    names = [e.event for e in events]
    assert "worker_stall_probe_blind" in names, f"unreadable fleet went silent: {names}"
    # And the diagnostic must NAME its cause. Before the fix the two-term
    # fallback chain rendered it as the literal "None" here, because the roster
    # listing succeeded (reason=None) and nothing raised (first_drop_error=None).
    blind_ev = [e for e in events if e.event == "worker_stall_probe_blind"][0]
    assert "None)" not in blind_ev.summary, blind_ev.summary
    assert "AccessDenied" in blind_ev.summary, blind_ev.summary


# ── Registration ────────────────────────────────────────────────────────────
# The whole point of this goal is that a probe can be well-written and never
# execute. A probe absent from build_probes() is exactly that failure in its
# purest form (the orphan-sweep class), so it gets the same pin every sibling
# probe carries: test_clock_skew_probe, test_agent_watchdog_stalled and
# test_agent_watchdog_memory each assert their own registration.

def test_probe_is_registered(tmp_path):
    """A probe absent from build_probes never runs (the orphan-sweep class)."""
    probes = WD.build_probes(
        WD.WatchdogContext(
            agent_name="delta",
            agent_dir=tmp_path / "agents" / "delta",
            project_root_path=tmp_path,
        )
    )
    assert any(isinstance(x, WD.WorkerStallProbe) for x in probes)
    assert "worker-stall" in [x.name for x in probes]


# ── scan()'s claim SCOPE () ─────────────────────────────────────────
# Sibling of the read_claims_union tests above, one layer up. Those pin the
# HELPER; these pin what scan() actually READS, which is a different question
# and was the gap: the helper landed with  and scan() kept calling
# read_claims(world_store) directly.
#
# THESE TESTS HAVE TO MINT THEIR OWN POSITIVE CASE, and that is not incidental.
# Measured on the live fleet 2026-08-08 (11 carriers, 9 agents, authoritative
# read): ZERO carriers whose only non-terminal claim is agent-queue-side. The
# defect is real in the code and dormant in the data, so no live run can supply
# a positive control for it (guard-3122) -- a green scan of the real fleet is
# equally consistent with the fix working and with it doing nothing.

def _stale_carrier_rows(agent, sid, minutes=125, body_state="merged"):
    """Carrier rows for the CLAIM-JOIN family below.

    `body_state` defaults to a CLOSED one on purpose (g-306-319): these tests
    vary the claim and hold everything else fixed, so the state must not be the
    thing that decides them. With a claim they assert `stalled_with_claim`
    (a held claim outranks any state); without one they assert `stale_no_claim`.
    Leaving it absent would make them turn on `stale_state_unknown` instead and
    quietly stop testing the claim join at all.
    """
    ts = (dt.datetime(2026, 8, 6, 16, 0)
          - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    return [{"agent": agent, "sid": sid, "read_via": "authoritative",
             "doc": {"sid": sid, "host": "cc-08", "ts": ts,
                     "body_state": body_state}}]


def test_scan_alerts_when_the_only_claim_is_agent_queue_side(tmp_path, monkeypatch):
    """: the alerting half of the same scope gap  fixed.

    scan() alerts on stale AND holds-a-live-claim, so a claim it cannot see is a
    Body that stalls SILENTLY. The failure direction is the mirror of the
    reaper's: there a missed claim orphans in-flight work, here it suppresses the
    only warning anyone gets.
    """
    monkeypatch.setattr(ws, "enumerate_carriers",
                        lambda root: _enum(_stale_carrier_rows("foxtrot", "3ebc753b")))
    world = tmp_path / "world.jsonl"
    _write_store(world, [{"id": "g-other", "status": "in-progress",
                          "claimed_by_sid": "someone-else"}])
    agent_q = tmp_path / "foxtrot" / "aspirations.jsonl"
    agent_q.parent.mkdir(parents=True, exist_ok=True)
    _write_store(agent_q, [{"id": "g-335-989", "status": "pending",
                            "claimed_by_sid": "3ebc753b"}])

    # PREMISE, asserted rather than assumed: the world queue genuinely cannot
    # see this claim, so the test is exercising the union and not a world hit.
    world_only, _ = ws.read_claims(world)
    assert "3ebc753b" not in world_only, world_only

    rep = ws.scan(tmp_path, world, now=dt.datetime(2026, 8, 6, 16, 0))
    assert len(rep["alerts"]) == 1, rep["bodies"]
    a = rep["alerts"][0]
    assert a["verdict"] == ws.V_STALLED_WITH_CLAIM
    assert a["held_goal"] == "g-335-989", "the agent-queue claim must reach the verdict"


def test_scan_still_stays_silent_when_NO_queue_holds_the_claim(tmp_path, monkeypatch):
    """Anti-vacuity for the test above (guard-1793).

    Identical carrier and identical world queue; the ONLY difference is that the
    agent queue does not carry the claim either. A change that made scan() alert
    on every stale carrier -- or a union that silently matched the wrong sid --
    passes the test above and fails this one. Without this pair, "it alerted" is
    not evidence the agent queue was read.
    """
    monkeypatch.setattr(ws, "enumerate_carriers",
                        lambda root: _enum(_stale_carrier_rows("foxtrot", "3ebc753b")))
    world = tmp_path / "world.jsonl"
    _write_store(world, [{"id": "g-other", "status": "in-progress",
                          "claimed_by_sid": "someone-else"}])
    agent_q = tmp_path / "foxtrot" / "aspirations.jsonl"
    agent_q.parent.mkdir(parents=True, exist_ok=True)
    _write_store(agent_q, [{"id": "g-unrelated", "status": "pending",
                            "claimed_by_sid": "a-different-sid"}])

    rep = ws.scan(tmp_path, world, now=dt.datetime(2026, 8, 6, 16, 0))
    assert rep["alerts"] == [], rep["bodies"]
    assert rep["bodies"][0]["verdict"] == ws.V_STALE_NO_CLAIM


def test_scan_claim_stores_are_scoped_to_the_agents_that_OWN_carriers(tmp_path, monkeypatch):
    """The store set is bounded by DISTINCT OWNING AGENTS, not by carriers.

    Two carriers for one agent must not read that agent's queue twice, and an
    agent with no carrier must not be read at all -- on a 9-agent fleet the
    difference is a per-tick cost that scan()'s own docstring promises to keep
    small. Asserted on the paths actually opened, because a store set that
    happened to be right by accident is not a contract.
    """
    rows = (_stale_carrier_rows("foxtrot", "3ebc753b")
            + _stale_carrier_rows("foxtrot", "7d2cb8dd", minutes=200)
            + _stale_carrier_rows("zeta", "03fda40a", minutes=5))
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum(rows))
    world = tmp_path / "world.jsonl"
    _write_store(world, [{"id": "g-1", "status": "pending"}])

    seen = []
    real = ws._read_queue_lines
    monkeypatch.setattr(ws, "_read_queue_lines",
                        lambda p: (seen.append(str(p).replace("\\", "/")), real(p))[1])

    ws.scan(tmp_path, world, now=dt.datetime(2026, 8, 6, 16, 0))

    assert sum("/foxtrot/" in p for p in seen) == 1, f"foxtrot read once, got {seen}"
    assert sum("/zeta/" in p for p in seen) == 1, f"zeta read once, got {seen}"
    assert any(p.endswith("world.jsonl") for p in seen), seen
    assert not any("/alpha/" in p for p in seen), f"no carrier, must not be read: {seen}"
    assert len(seen) == 3, f"world + 2 distinct owners, got {seen}"


# ------------------------------------------- alert rendering ()

def _probe_with(monkeypatch, tmp_path, body):
    """A WorkerStallProbe whose scan returns exactly one body."""
    probe = WD.WorkerStallProbe(WD.WatchdogContext(
        agent_name="zeta", agent_dir=tmp_path / "agents" / "zeta",
        project_root_path=tmp_path))
    probe.initialize()
    rep = {"bodies": [body], "alerts": [body], "scanned": 1, "carriers_found": 1,
           "rows_dropped": 0, "first_drop_error": None,
           "enumeration_lost_everything": False, "claims_read_via": "authoritative",
           "stale_minutes": 60.0, "degraded_read": False,
           "state_known": 1, "state_unknown": 0,
           "enumeration": {"read_via": "authoritative", "complete": True,
                           "agents_enumerated": 1, "reason": None}}
    monkeypatch.setattr(WD, "scan", lambda *a, **k: rep, raising=False)
    monkeypatch.setattr(ws, "scan", lambda *a, **k: rep)
    return probe


def test_between_units_alert_does_not_say_holding_None(tmp_path, monkeypatch):
    """The new verdict holds NO claim by definition, so the original summary --
    which ends `while holding {held_goal}` unconditionally -- would render
    "while holding None". That reads as a probe bug and buries the actionable
    fact, which is that the Body never recorded a close."""
    probe = _probe_with(monkeypatch, tmp_path, {
        "agent": "alpha", "sid": "d1aec55b", "host": "cc-07",
        "carrier_age_minutes": 409.0, "held_goal": None,
        "body_state": "active", "verdict": ws.V_STALLED_NO_CLOSE,
        "read_via": "authoritative"})
    events = [e for e in probe.check() if e.event == "worker_stall"]
    assert len(events) == 1, [e.event for e in probe.check()]
    s = events[0].summary
    assert "holding None" not in s, s
    assert "died between units" in s, s
    assert "never recorded a close" in s, s
    assert "409.0" in s and "cc-07" in s, s


def test_with_claim_alert_still_names_the_goal(tmp_path, monkeypatch):
    """Anti-vacuity twin: the ORIGINAL alert must be unchanged. A rewrite that
    dropped held_goal from every message would pass the test above."""
    probe = _probe_with(monkeypatch, tmp_path, {
        "agent": "foxtrot", "sid": "3ebc753b", "host": "cc-08",
        "carrier_age_minutes": 125.0, "held_goal": "g-306-240",
        "body_state": "active", "verdict": ws.V_STALLED_WITH_CLAIM,
        "read_via": "authoritative"})
    events = [e for e in probe.check() if e.event == "worker_stall"]
    assert len(events) == 1
    s = events[0].summary
    assert "while holding g-306-240" in s, s
    assert "died between units" not in s, s


def test_parked_past_cap_alert_says_parked_not_between_units(tmp_path, monkeypatch):
    """: the third verdict gets its own sentence. The between-units
    form would misstate what happened -- this Body parked and never re-entered,
    so its WM was never staged -- and would bury the cap it outlived."""
    probe = _probe_with(monkeypatch, tmp_path, {
        "agent": "alpha", "sid": "b34aa80f", "host": "cc-10",
        "carrier_age_minutes": 3637.5, "held_goal": None,
        "body_state": "parked", "verdict": ws.V_STALLED_PARKED,
        "read_via": "authoritative"})
    events = [e for e in probe.check() if e.event == "worker_stall"]
    assert len(events) == 1, [e.event for e in probe.check()]
    s = events[0].summary
    assert "parked past the 60h cap" in s, s
    assert "WM never reached the reducer" in s, s
    assert "3637.5" in s and "cc-10" in s, s
    assert "died between units" not in s and "holding None" not in s, s


# ── read_known_goal_ids: the census the reaper deletes on ABSENCE () ─

def _queue_file(tmp_path, name, goals):
    p = tmp_path / name
    p.write_text(json.dumps({"id": "asp-1", "goals": goals}) + "\n",
                 encoding="utf-8")
    return p


def test_known_ids_are_STATUS_BLIND_unlike_terminal_ids(tmp_path):
    """The two readers must disagree on the same bytes, or one is redundant.

    `known` answers "does a record exist"; `terminal` answers "did it finish".
    Collapsing them would make an id's absence ambiguous between "no such goal"
    and "a goal in a status the filter dropped" — and the caller DELETES a row
    on that absence.
    """
    q = _queue_file(tmp_path, "world-queue.jsonl", [
        {"id": "g-1-1", "status": "completed"},
        {"id": "g-1-2", "status": "pending"},
        {"id": "g-1-3", "status": "blocked"},
    ])
    known, via = ws.read_known_goal_ids(q)
    terminal, _ = ws.read_terminal_goal_ids(q)
    assert known == {"g-1-1", "g-1-2", "g-1-3"}, known
    assert terminal == {"g-1-1"}, terminal
    assert known > terminal, "known must be a strict superset on this input"
    assert via == "local-mirror"


def test_known_ids_union_across_stores_including_the_archive(tmp_path):
    """The union is the safe direction here and the INVERSE of the terminal
    reader's: adding a store can only turn a reap into a KEEP.

    The archive is the layer whose omission inverts the predicate. Measured on
    the live tree (cc-09, 2026-09-04): it held 2,480 of 5,432 known ids, so a
    two-store census would have called every one of those archived goals
    "resolving nowhere". The two-store result is asserted explicitly BECAUSE
    that difference is the whole hazard (guard-3379).
    """
    world = _queue_file(tmp_path, "world-queue.jsonl",
                        [{"id": "g-1-1", "status": "pending"}])
    agent = _queue_file(tmp_path, "agent-queue.jsonl",
                        [{"id": "g-2-2", "status": "pending"}])
    arch = _queue_file(tmp_path, "archived-queue.jsonl",
                       [{"id": "g-3-3", "status": "completed"}])

    two, _ = ws.read_known_goal_ids(world, agent)
    three, _ = ws.read_known_goal_ids(world, agent, arch)
    assert two == {"g-1-1", "g-2-2"}
    assert three == {"g-1-1", "g-2-2", "g-3-3"}
    assert "g-3-3" not in two, (
        "the two-store census misses the archived goal — this difference IS the "
        "mass false-reap the third store prevents")


def test_known_ids_report_the_WEAKEST_provenance(tmp_path):
    """One good read must never launder a failed one.

    The caller declines on `none`, so a reader reporting its most flattering
    half would arm the delete path off a hole in the census.
    """
    world = _queue_file(tmp_path, "world-queue.jsonl",
                        [{"id": "g-1-1", "status": "pending"}])
    ids, via = ws.read_known_goal_ids(world, tmp_path / "not-there.jsonl")
    assert via == "none", via
    assert ids == {"g-1-1"}, (
        "the readable half still parses — it is the PROVENANCE that carries the "
        "failure, which is why the caller must check it and not the set")


def test_known_ids_with_no_stores_is_an_unanswered_census():
    """Empty args is not an empty world."""
    assert ws.read_known_goal_ids() == (set(), "none")


# ── read_goal_meta: the per-goal census the OCCURRENCE-OVER reap needs () ─

def test_goal_meta_extracts_the_three_fields_and_is_STATUS_BLIND(tmp_path):
    """The reader records exactly {recurring, lastAchievedAt, claimed_by_sid} and,
    like read_known, is STATUS-BLIND: a recurring goal lives in `pending` between
    occurrences, so a status filter would drop the very goals this census is for.
    A goal missing the fields reads False/None, never absent — the reaper keys on
    those defaults."""
    q = _queue_file(tmp_path, "world-queue.jsonl", [
        {"id": "g-1-1", "status": "pending", "recurring": True,
         "lastAchievedAt": "2026-09-01T00:00:00", "claimed_by_sid": "sid-A"},
        {"id": "g-1-2", "status": "pending"},   # non-recurring, no fields
    ])
    meta, via = ws.read_goal_meta(q)
    assert via == "local-mirror"
    assert meta["g-1-1"] == {"recurring": True,
                             "lastAchievedAt": "2026-09-01T00:00:00",
                             "claimed_by_sid": "sid-A"}
    assert meta["g-1-2"] == {"recurring": False,
                             "lastAchievedAt": None,
                             "claimed_by_sid": None}


def test_goal_meta_unions_the_live_queues(tmp_path):
    """world + this agent's queue, the same two the TERMINAL reader uses and NOT
    the archive — a still-cycling recurring goal lives in a live queue with its
    current lastAchievedAt; an archive copy would only supply a stale one."""
    world = _queue_file(tmp_path, "world-queue.jsonl",
                        [{"id": "g-1-1", "recurring": True,
                          "lastAchievedAt": "2026-09-01T00:00:00"}])
    agent = _queue_file(tmp_path, "agent-queue.jsonl",
                        [{"id": "g-2-2", "recurring": True,
                          "lastAchievedAt": "2026-09-02T00:00:00"}])
    meta, _ = ws.read_goal_meta(world, agent)
    assert set(meta) == {"g-1-1", "g-2-2"}


def test_goal_meta_reports_the_WEAKEST_provenance(tmp_path):
    """Same provenance discipline as its siblings: an unreadable store degrades
    the reported provenance even though the readable half still parses. The
    caller's decline on `none` is conservatism here (this predicate reaps on
    PRESENCE, so a partial census only ever MISSES), but the reader stays uniform
    with read_terminal/read_known so the contract is one shape."""
    world = _queue_file(tmp_path, "world-queue.jsonl",
                        [{"id": "g-1-1", "recurring": True}])
    meta, via = ws.read_goal_meta(world, tmp_path / "not-there.jsonl")
    assert via == "none", via
    assert "g-1-1" in meta, "the readable half still parses"


def test_goal_meta_with_no_stores_is_unanswered():
    """Empty args is not an empty world."""
    assert ws.read_goal_meta() == ({}, "none")


# --- reading_is_valid: the measurement gate ( unit 35) -------------
#
#  outcome 4 states a four-part validity gate in prose. Two
# independent hand-parses of the same report have produced a WRONG verdict from
# it -- unit 34 guessed the row key names, unit 35 looked for all four terms
# under `enumeration` when two of them sit at the top level. Both failures were
# in the permissive direction or read a healthy fleet as broken; neither was
# caught by the report itself, because a valid-reading gate validates the READ
# and cannot validate the parser above it.

def _gate_report(complete=True, read_via="authoritative", degraded=False, dropped=0):
    """A scan()-shaped report carrying ONLY the gate's four terms, at the two
    levels scan() really puts them at."""
    return {
        "enumeration": {"complete": complete, "read_via": read_via},
        "degraded_read": degraded,
        "rows_dropped": dropped,
    }


def test_reading_is_valid_accepts_an_authoritative_complete_scan():
    v = ws.reading_is_valid(_gate_report())
    assert v["valid"] is True
    assert v["reasons"] == []
    assert v["absent"] == []


@pytest.mark.parametrize("kwargs,term", [
    ({"complete": False}, "enumeration.complete"),
    ({"read_via": "local-mirror"}, "enumeration.read_via"),
    ({"degraded": True}, "degraded_read"),
    ({"dropped": 3}, "rows_dropped"),
])
def test_reading_is_valid_rejects_each_term_independently(kwargs, term):
    v = ws.reading_is_valid(_gate_report(**kwargs))
    assert v["valid"] is False
    assert any(term in r for r in v["reasons"]), (term, v["reasons"])


def test_the_two_top_level_terms_are_not_read_from_enumeration():
    """THE REGRESSION TEST FOR THE MEASURED DEFECT.

    A caller that assumes all four terms are nested puts `degraded_read` and
    `rows_dropped` under `enumeration`. Read at the wrong level they are
    ABSENT, and this gate must call that INVALID -- never sail through on a
    permissive default, which is what `report.get("rows_dropped") or 0` does.
    """
    wrong_level = {
        "enumeration": {"complete": True, "read_via": "authoritative",
                        "degraded_read": False, "rows_dropped": 0},
    }
    v = ws.reading_is_valid(wrong_level)
    assert v["valid"] is False
    assert set(v["absent"]) == {"degraded_read", "rows_dropped"}
    assert all("ABSENT" in r for r in v["reasons"] if "is ABSENT" in r)


def test_absent_terms_are_invalid_not_permissive():
    v = ws.reading_is_valid({})
    assert v["valid"] is False
    # all four terms missing, each named
    assert len(v["absent"]) == 4
    assert "enumeration.complete" in v["absent"]
    assert "rows_dropped" in v["absent"]


def test_an_absent_term_says_ABSENT_and_never_leaks_the_sentinel_repr():
    """What the absent-term pass UNIQUELY buys, isolated so it is testable.

    The per-term comparisons already reject a missing key (a sentinel is not
    True and is not "authoritative"), so `valid` cannot distinguish the absent
    pass being present from it being gone -- mutation-proofing measured exactly
    that and called the first version of this test vacuous. What the pass does
    buy is the READER's half of guard-2223: without it a missing key renders as
    `<object object at 0x...>, not True`, which reads as a corrupt value rather
    than an absent field and sends the next debugger to the wrong place.
    """
    v = ws.reading_is_valid({})
    assert any("is ABSENT from the report" in r for r in v["reasons"]), v["reasons"]
    assert not any("object object" in r for r in v["reasons"]), \
        "a missing term must be reported as ABSENT, not as its sentinel repr"
    for term in ("enumeration.complete", "enumeration.read_via",
                 "degraded_read", "rows_dropped"):
        assert any(term in r and "ABSENT" in r for r in v["reasons"]), term


def test_a_false_verdict_always_carries_a_reason(monkeypatch):
    """guard-2223: a gate consumed by a decision must say WHY, not just no."""
    for kwargs in ({"complete": False}, {"read_via": "none"},
                   {"degraded": True}, {"dropped": 1}):
        v = ws.reading_is_valid(_gate_report(**kwargs))
        assert v["valid"] is False
        assert v["reasons"], kwargs


def test_measurement_gate_is_stricter_than_the_watchdog_blind_predicate():
    """PINS A DELIBERATE DIVERGENCE (guard-2485/guard-1506).

    agent-watchdog's `blind` asks "can this probe bound the fleet enough to
    ALERT?" and omits read_via/degraded_read. This gate asks "may this count be
    COMPARED TO A BASELINE?" and requires an authoritative read. A local-mirror
    read that is otherwise clean is NOT blind to the watchdog but IS invalid
    here. If a later change fuses the two, this test fails -- which is the
    point: fusing them would add a read_via requirement to live alerting.
    """
    report = _gate_report(read_via="local-mirror")
    report["enumeration_lost_everything"] = False
    report["all_carriers_unreadable"] = False

    # the watchdog's predicate, transcribed from agent-watchdog.py
    enum = report["enumeration"]
    watchdog_blind = (
        not enum.get("complete", False)
        or report.get("enumeration_lost_everything")
        or (report.get("rows_dropped") or 0) > 0
        or report.get("all_carriers_unreadable")
    )
    assert watchdog_blind is False, "watchdog would NOT call this blind"
    assert ws.reading_is_valid(report)["valid"] is False, \
        "the measurement gate MUST reject a non-authoritative read"


def test_reading_is_valid_accepts_a_real_scan_report_shape():
    """Shape-contract test against scan()'s own output, not a hand fixture --
    so a future rename of a gate term inside scan() fails HERE rather than
    silently making every measurement invalid (probe-with-canonical-code-path).
    """
    import inspect
    rows, meta = _enum([])
    # scan() needs real paths, so assert the CONTRACT rather than calling it:
    # every term this gate reads must be a key scan() actually emits.
    src = inspect.getsource(ws.scan)
    for term in ws._GATE_TOPLEVEL:
        assert '"%s"' % term in src, "scan() no longer emits top-level %r" % term
    for term in ws._GATE_NESTED:
        assert term in str(meta), "enumerate_carriers meta lacks %r" % term


# ═══ idle worker: a fresh carrier that is ticking but not working () ═══
#
# 2026-09-25: a Body idled ~24 h with no claim while its heartbeat stayed FRESH,
# because interruptible-sleep.sh ticks the carrier every minute. classify_body
# cleared it on freshness, as designed, so nothing alerted. The carrier now carries
# `role` and `last_progress_at` (heartbeat-tick.sh publishes them from the stamp
# body_progress.py writes; tests/test_body_progress.py pins that half), and a
# fresh, ACTIVE, CLAIMLESS WORKER whose progress is older than the threshold is
# `idle_no_progress`.
#
# Every negative below changes ONE term of that conjunction and holds the rest at
# the 2026-09-25 shape, beside the positive control, so the term that clears is the
# term under test (guard-4166: a negative without its positive control passes on a
# dead detector).
#
# MUTATION PROOF (guard-4166), measured 2026-10-29 with mutation-partition-proof.sh, the
# unmutated files green first and every target restored byte-identical. 18 mutants, 18 killed:
# idle branch returns alive | live-claim, role, state, unknown-progress terms each dropped (5) |
# threshold made inclusive | idle judged on stale carriers | claims-trust gate dropped | sid-only
# join | wildcard claim dropped | wildcard outranks the exact pair | coverage counts every role |
# pair parser skips pending | pair union passes an unknown provenance | pair union keeps the
# best provenance | idle verdict left out of ALERTING_VERDICTS | no idle sentence in the probe |
# probe alerts every tick. Attribution was measured for the term mutants: each reddens exactly
# its own rows of test_each_term_of_the_idle_conjunction_clears_on_its_own (1, 4, 6, 1 and 1 rows
# for claim, role, state, unknown-progress and threshold).
#
# FOLLOW-UP, same day (`role_unknown`): a scan of the live fleet read progress_known 0 /
# progress_unknown 0 beside 4 fresh, active, claimless carriers from writers that predate `role`,
# because the count was gated on a stated worker. 6 more mutants, 6 killed, 6 cases proven, 0
# unproven, the target byte-identical after: increment removed | counted for every role (this
# replaces the earlier 'coverage counts every role' mutant, whose gate moved into the counting
# block) | claim-holders counted | parked counted | stale carriers counted | worker count dropped.
# Attribution measured with --junit-xml: increment removed -> the population test and the
# old-writer test; every-role and worker-count-dropped -> those two plus the unjudged-count test
# and the 2026-09-25 test (4 red each); claim-holders, parked and stale carriers -> the
# population test alone (1 red each).

_IDLE_NOW = dt.datetime(2026, 9, 26, 9, 0)
_IDLE_SHAPE = dict(role="worker", progress_age_minutes=24 * 60.0)


def _idle(carrier_age=1.0, claim=False, state="active", **over):
    """classify_body on the 2026-09-25 shape, with `over` replacing one term."""
    return ws.classify_body(carrier_age, claim, 60.0, state, **{**_IDLE_SHAPE, **over})


def test_a_fresh_active_claimless_worker_with_a_day_of_no_progress_is_idle():
    """THE POSITIVE CONTROL: the 2026-09-25 shape. Every negative below departs from
    this by one term. MUTATION (delete the idle branch): this returns V_ALIVE."""
    assert _idle() == ws.V_IDLE_NO_PROGRESS
    assert ws.is_alerting(ws.V_IDLE_NO_PROGRESS)


@pytest.mark.parametrize("over", [
    dict(claim=True), dict(state="parked"), dict(state="closed-pending-merge"),
    dict(state="merged"), dict(state="closed-stale"), dict(state=""), dict(state=None),
    dict(role="reducer"), dict(role="observer"), dict(role=""), dict(role=None),
    dict(progress_age_minutes=None), dict(progress_age_minutes=119.9),
    dict(progress_age_minutes=120.0), dict(progress_age_minutes=0.0),
], ids=["live-claim", "parked", "closed-pending-merge", "merged", "closed-stale",
        "empty-state", "absent-state", "reducer", "observer", "empty-role", "absent-role",
        "progress-unknown", "inside-threshold", "at-threshold", "just-progressed"])
def test_each_term_of_the_idle_conjunction_clears_on_its_own(over):
    """OUTCOME 3. A live claim is inside a unit (BodyHoldCapProbe owns a LIVE Body that
    holds one goal too long); a parked Body is asleep by design; a closed one finished;
    a non-worker's progress is not judged; and a Body whose progress is unknown, from a
    writer that predates the field, is not condemned on a number it never published.
    MUTATION (remove that term from the classifier): exactly its row(s) flip to idle."""
    assert _idle(**over) == ws.V_ALIVE


def test_the_progress_threshold_is_exclusive_and_configurable():
    assert _idle(progress_age_minutes=120.0) == ws.V_ALIVE
    assert _idle(progress_age_minutes=120.1) == ws.V_IDLE_NO_PROGRESS
    kw = dict(role="worker")
    assert ws.classify_body(1.0, False, 60.0, "active", progress_age_minutes=31.0,
                            progress_stale_minutes=30.0, **kw) == ws.V_IDLE_NO_PROGRESS
    assert ws.classify_body(1.0, False, 60.0, "active", progress_age_minutes=29.0,
                            progress_stale_minutes=30.0, **kw) == ws.V_ALIVE


@pytest.mark.parametrize("claim,state,expected", [
    (True, "active", ws.V_STALLED_WITH_CLAIM),
    (False, "active", ws.V_STALLED_NO_CLOSE),
    (False, "merged", ws.V_STALE_NO_CLAIM),
], ids=["with-claim", "no-close", "finished"])
def test_a_stale_carrier_keeps_its_old_verdict_whatever_its_progress(claim, state, expected):
    """The progress axis applies to a FRESH carrier only; a stale one is judged as before.
    MUTATION (hoist the idle test above the staleness test): the first two rows turn idle."""
    assert _idle(carrier_age=125.0, claim=claim, state=state) == expected


def test_the_progress_threshold_exceeds_the_freshness_window():
    """rb-2777: a threshold at or under the freshness window would condemn a Body before
    freshness has had the time to clear it."""
    assert ws.DEFAULT_PROGRESS_STALE_MINUTES > ws.DEFAULT_STALE_MINUTES


def _idle_row(agent="alpha", sid="0123abcd", *, now=_IDLE_NOW, age=1.0, progress_age=24 * 60.0,
              role="worker", state="active", kind="close", host="cc-09"):
    """A carrier row as the NEW tick writes it. `progress_age=None` leaves the progress
    fields out (an old writer); `role=None` leaves the role out."""
    def stamp(minutes):
        return (now - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    doc = {"sid": sid, "host": host, "body_state": state, "ts": stamp(age)}
    if role is not None:
        doc["role"] = role
    if progress_age is not None:
        doc["last_progress_at"] = stamp(progress_age)
        doc["last_progress_kind"] = kind
    return {"agent": agent, "sid": sid, "read_via": "authoritative", "doc": doc}


def _scan_idle(tmp_path, monkeypatch, rows, claims=None):
    """scan() over `rows`, with the claims leg pinned authoritative so the rows alone
    decide the verdict (a tmp store is not in the object store, so it would otherwise
    read as a mirror and the idle verdict would rightly withhold itself)."""
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum(
        rows, agents=len({r["agent"] for r in rows})))
    _pin_claims(monkeypatch, claims)
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    return ws.scan(tmp_path, store, now=_IDLE_NOW)


def test_scan_reproduces_the_2026_09_25_idle_body(tmp_path, monkeypatch):
    """OUTCOME 2's positive control, end to end: a fresh carrier (1 minute old), an active
    worker, no claim, a day without progress. The incident's shape, which alerted nothing."""
    rep = _scan_idle(tmp_path, monkeypatch, [_idle_row()])
    assert len(rep["alerts"]) == 1, rep["bodies"]
    a = rep["alerts"][0]
    assert a["verdict"] == ws.V_IDLE_NO_PROGRESS
    assert a["held_goal"] is None
    assert (a["carrier_age_minutes"], a["progress_age_minutes"]) == (1.0, 1440.0)
    assert (a["role"], a["body_state"], a["last_progress_kind"]) == ("worker", "active", "close")
    assert (rep["progress_known"], rep["progress_unknown"],
            rep["idle_unjudged_claims_untrusted"]) == (1, 0, 0)
    assert rep["progress_stale_minutes"] == ws.DEFAULT_PROGRESS_STALE_MINUTES
    assert rep["degraded_read"] is False


def test_scan_does_not_alert_a_worker_that_holds_a_live_claim(tmp_path, monkeypatch):
    """OUTCOME 3. Paired: the same Body alerts the moment the claim is gone, so the claim
    is what cleared it. MUTATION (ignore holds_live_claim on the fresh branch): the first
    half alerts."""
    row = _idle_row(sid="c1c1c1c1")
    held = _scan_idle(tmp_path, monkeypatch, [row], claims={"c1c1c1c1": "g-7-7"})
    assert held["alerts"] == []
    assert (held["bodies"][0]["verdict"], held["bodies"][0]["held_goal"]) == (ws.V_ALIVE, "g-7-7")
    free = _scan_idle(tmp_path, monkeypatch, [row])
    assert [a["verdict"] for a in free["alerts"]] == [ws.V_IDLE_NO_PROGRESS]


def test_scan_does_not_alert_a_parked_worker(tmp_path, monkeypatch):
    """OUTCOME 3. A park is asleep by design; the park orbit (and WorkerStallProbe's parked
    verdict past the cap) owns it. Paired with the same Body active."""
    parked = _scan_idle(tmp_path, monkeypatch, [_idle_row(state="parked")])
    assert parked["alerts"] == [] and parked["bodies"][0]["verdict"] == ws.V_ALIVE
    awake = _scan_idle(tmp_path, monkeypatch, [_idle_row(state="active")])
    assert [a["verdict"] for a in awake["alerts"]] == [ws.V_IDLE_NO_PROGRESS]


def test_scan_does_not_alert_a_worker_whose_progress_is_within_the_threshold(tmp_path, monkeypatch):
    """OUTCOME 3. The same Body is alive at 90 minutes without progress and idle at 130."""
    inside = _scan_idle(tmp_path, monkeypatch, [_idle_row(progress_age=90.0)])
    assert inside["alerts"] == [] and inside["bodies"][0]["verdict"] == ws.V_ALIVE
    outside = _scan_idle(tmp_path, monkeypatch, [_idle_row(progress_age=130.0)])
    assert [a["progress_age_minutes"] for a in outside["alerts"]] == [130.0]


@pytest.mark.parametrize("role", ["reducer", "observer", None], ids=["reducer", "observer", "no-role"])
def test_scan_judges_workers_only(tmp_path, monkeypatch, role):
    """The reducer's own idleness is not this probe's to judge, and a carrier with no role
    (an old writer) is not known to be a worker. Paired with the worker."""
    other = _scan_idle(tmp_path, monkeypatch, [_idle_row(role=role)])
    assert other["alerts"] == [], other["bodies"]
    worker = _scan_idle(tmp_path, monkeypatch, [_idle_row(role="worker")])
    assert len(worker["alerts"]) == 1


def test_scan_leaves_a_carrier_without_readable_progress_unjudged_and_counts_it(tmp_path, monkeypatch):
    """Coverage beside the alert count (guard-3489): an absent field and an unparseable one
    both leave the Body unjudged, and both are COUNTED, so a fleet of old writers cannot
    pass for a fleet with nothing wrong."""
    bad = _idle_row(sid="bad0bad0")
    bad["doc"]["last_progress_at"] = "2026-13-45T99:99:99"
    rep = _scan_idle(tmp_path, monkeypatch, [_idle_row(sid="old0old0", progress_age=None), bad])
    assert rep["alerts"] == [], rep["bodies"]
    assert (rep["progress_known"], rep["progress_unknown"]) == (0, 2)
    assert all(b["progress_age_minutes"] is None for b in rep["bodies"])


def test_progress_coverage_counts_only_the_bodies_the_verdict_is_about(tmp_path, monkeypatch):
    """The idle verdict is about FRESH, ACTIVE, CLAIMLESS Bodies. Counting any other Body
    would let an unrelated population move the number that says how much was judged. A
    Body that states no role is counted apart, as `role_unknown`, under the same limits.
    MUTATION (count every body): the totals jump."""
    rows = [
        _idle_row("a1", "11111111", progress_age=30.0),     # about: judged
        _idle_row("a2", "22222222", progress_age=None),     # about: unjudged (no progress)
        _idle_row("a3", "33333333"),                        # holds a claim: not about
        _idle_row("a4", "44444444", state="parked"),        # asleep: not about
        _idle_row("a5", "55555555", age=300.0),             # stale carrier: other verdicts
        _idle_row("a6", "66666666", role="observer"),       # not a worker: not about
        _idle_row("a7", "77777777", role=None, progress_age=None),    # about: no role stated
        _idle_row("a8", "88888888", role=None, progress_age=None),    # no role, holds a claim
        _idle_row("a9", "99999999", role=None, progress_age=None,
                  state="parked"),                          # no role, asleep: not about
        _idle_row("b1", "aaaaaaaa", role=None, progress_age=None,
                  age=300.0),                               # no role, stale: not about
    ]
    rep = _scan_idle(tmp_path, monkeypatch, rows,
                     claims={"33333333": "g-3-3", "88888888": "g-8-8"})
    assert (rep["progress_known"], rep["progress_unknown"], rep["role_unknown"]) == (1, 1, 1)


def test_scan_counts_an_old_writer_carrier_instead_of_leaving_it_invisible(tmp_path, monkeypatch):
    """The live-fleet shape of 2026-10-29: four fresh, active, claimless carriers from
    writers that predate `role` and the progress fields. None can be judged, and the
    coverage read progress_known 0 / progress_unknown 0 beside them: the silent all-clear
    guard-3489 exists to prevent. Paired with the same Body from the new writer, which is
    judged and is NOT counted as role_unknown. MUTATION (gate the count on a stated worker
    again): the first half reads 0."""
    old = [_idle_row("w%d" % i, "%08d" % i, role=None, progress_age=None) for i in range(4)]
    rep = _scan_idle(tmp_path, monkeypatch, old)
    assert rep["alerts"] == [], rep["bodies"]
    assert all(b["verdict"] == ws.V_ALIVE and b["role"] is None for b in rep["bodies"])
    assert (rep["role_unknown"], rep["progress_known"], rep["progress_unknown"]) == (4, 0, 0)
    new = _scan_idle(tmp_path, monkeypatch, [_idle_row(progress_age=30.0)])
    assert (new["role_unknown"], new["progress_known"], new["progress_unknown"]) == (0, 1, 0)


@pytest.mark.parametrize("provenance", ["local-mirror", "none"])
def test_scan_withholds_the_idle_verdict_when_the_claim_map_cannot_be_trusted(
        tmp_path, monkeypatch, provenance):
    """'Holds no claim' is what condemns this Body, and a claim map that is unreadable or
    only a read-through mirror reads a live claim as absent: the opposite of every other
    verdict's join, where a missing claim can only SUPPRESS an alert (guard-980). So the
    verdict is withheld and counted. MUTATION (drop the claims_via gate): the Body alerts."""
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum([_idle_row()]))
    monkeypatch.setattr(ws, "read_claim_pairs_union", lambda *s: ({}, provenance))
    store = tmp_path / "a.jsonl"
    _write_store(store, [])
    rep = ws.scan(tmp_path, store, now=_IDLE_NOW)
    assert rep["alerts"] == [] and rep["bodies"][0]["verdict"] == ws.V_ALIVE
    assert rep["idle_unjudged_claims_untrusted"] == 1
    assert rep["degraded_read"] is True


# --- the claim join ( outcome 1: carriers are keyed (agent, sid), not sid) --------

def _authoritative_reads(monkeypatch):
    """Read tmp queues as the object store would answer. A missing queue stays 'none'."""
    real = ws._read_queue_lines

    def read(p):
        lines, prov = real(p)
        return lines, ("authoritative" if prov == "local-mirror" else prov)

    monkeypatch.setattr(ws, "_read_queue_lines", read)


def _namesakes(tmp_path, monkeypatch, goals):
    """alpha and foxtrot carry carriers with the SAME sid, both idle; `goals` is the world queue."""
    now = _IDLE_NOW
    rows = [_idle_row("alpha", "5a5a5a5a", now=now), _idle_row("foxtrot", "5a5a5a5a", now=now)]
    monkeypatch.setattr(ws, "enumerate_carriers", lambda root: _enum(rows, agents=2))
    _authoritative_reads(monkeypatch)
    world = tmp_path / "world.jsonl"
    _write_store(world, goals)
    for agent in ("alpha", "foxtrot"):
        (tmp_path / agent).mkdir()
        _write_store(tmp_path / agent / "aspirations.jsonl", [])
    rep = ws.scan(tmp_path, world, now=now)
    assert rep["claims_read_via"] == "authoritative", "premise: the claim map is trusted here"
    return {b["agent"]: b for b in rep["bodies"]}, rep


def test_two_bodies_sharing_a_sid_resolve_their_claims_independently(tmp_path, monkeypatch):
    """193 live carrier rows over 192 distinct sids (2026-10-29): the sid-only join answered
    one Body's claim for its namesake, so the namesake was never judged on its own.
    MUTATION (join on sid alone): foxtrot inherits g-1, reads alive, and nothing alerts."""
    by_agent, rep = _namesakes(tmp_path, monkeypatch, [
        {"id": "g-1", "status": "in-progress", "claimed_by": "alpha", "claimed_by_sid": "5a5a5a5a"}])
    assert (by_agent["alpha"]["held_goal"], by_agent["alpha"]["verdict"]) == ("g-1", ws.V_ALIVE)
    assert (by_agent["foxtrot"]["held_goal"], by_agent["foxtrot"]["verdict"]) == (
        None, ws.V_IDLE_NO_PROGRESS)
    assert [a["agent"] for a in rep["alerts"]] == ["foxtrot"]


def test_a_claim_with_no_claimant_still_protects_every_namesake(tmp_path, monkeypatch):
    """The join may only NARROW. A claim record with no `claimed_by` was matched by the sid-only
    join for every agent and still is, so no Body that was protected becomes judgeable.
    MUTATION (drop the wildcard fallback in _claim_for): both namesakes alert."""
    by_agent, rep = _namesakes(tmp_path, monkeypatch, [
        {"id": "g-2", "status": "pending", "claimed_by_sid": "5a5a5a5a"}])
    assert {a: b["held_goal"] for a, b in by_agent.items()} == {"alpha": "g-2", "foxtrot": "g-2"}
    assert rep["alerts"] == []


def test_claim_pair_reader_keeps_each_agents_claim_on_a_shared_sid(tmp_path, monkeypatch):
    _force_local_leg(monkeypatch)
    world = tmp_path / "world.jsonl"
    _write_store(world, [
        {"id": "g-1", "status": "in-progress", "claimed_by": "alpha", "claimed_by_sid": "5a5a5a5a"},
        {"id": "g-2", "status": "in-progress", "claimed_by": "foxtrot", "claimed_by_sid": "5a5a5a5a"},
        {"id": "g-3", "status": "pending", "claimed_by_sid": "0000ffff"},
        {"id": "g-4", "status": "completed", "claimed_by": "alpha", "claimed_by_sid": "dead0000"},
    ])
    pairs, via = ws.read_claim_pairs_union(world)
    assert pairs == {("alpha", "5a5a5a5a"): "g-1", ("foxtrot", "5a5a5a5a"): "g-2",
                     (None, "0000ffff"): "g-3"}, pairs
    assert via == "local-mirror"
    assert ws._claim_for(pairs, "alpha", "5a5a5a5a") == "g-1"
    assert ws._claim_for(pairs, "foxtrot", "5a5a5a5a") == "g-2"
    assert ws._claim_for(pairs, "bravo", "5a5a5a5a") is None, "a third namesake holds nothing"
    assert ws._claim_for(pairs, "bravo", "0000ffff") == "g-3", "no claimant matches any agent"
    assert ws._claim_for(pairs, "alpha", "dead0000") is None, "a terminal goal holds nothing"
    exact_and_wild = {("alpha", "s"): "g-exact", (None, "s"): "g-wild"}
    assert ws._claim_for(exact_and_wild, "alpha", "s") == "g-exact", "the exact pair outranks the wildcard"


def test_claim_pair_reader_reports_the_weakest_provenance(tmp_path, monkeypatch):
    """One readable half must never launder an unreadable one (the sibling union's rule)."""
    _force_local_leg(monkeypatch)
    world = tmp_path / "world.jsonl"
    _write_store(world, [{"id": "g-1", "status": "in-progress", "claimed_by": "a", "claimed_by_sid": "w"}])
    merged, via = ws.read_claim_pairs_union(world, tmp_path / "does-not-exist.jsonl")
    assert merged == {("a", "w"): "g-1"}
    assert via == "none", f"an unread half must degrade the verdict, got {via!r}"
    assert ws.read_claim_pairs_union(world, world)[1] == "local-mirror"
    assert ws.read_claim_pairs_union()[1] == "none", "no stores answered is not a good read"


def test_claim_pair_reader_normalises_an_unrecognised_provenance(monkeypatch):
    """An unknown provenance normalises to 'none' rather than passing through: the caller
    declines on the VALUE, so a raw string would rank weakest and still clear the test."""
    goals = json.dumps({"id": "asp-1", "goals": [
        {"id": "g-1", "status": "pending", "claimed_by": "a", "claimed_by_sid": "w"}]})
    monkeypatch.setattr(ws, "_read_queue_lines", lambda p: ([goals], "some-future-layer"))
    merged, via = ws.read_claim_pairs_union(Path("x.jsonl"))
    assert merged == {("a", "w"): "g-1"}, "claims still merge; only the label is normalised"
    assert via == "none"


def test_claim_parsers_agree_on_which_sids_hold_a_claim():
    """`_claims_from_lines` (sid-keyed: the reaper, the stranded-claim sweep and orphan repair
    read it) and `_claim_pairs_from_lines` (what scan() joins on) must call the same goals live
    claims, or scan() and the reaper disagree about who holds work.
    MUTATION (make the pair parser skip pending goals): the sid sets differ."""
    goals, n = [], 0
    for status in ("pending", "in-progress", "blocked", *sorted(ws.TERMINAL_STATUSES)):
        for claimed_by in ("alpha", "", None):
            for sid in (f"s-{status}", "", None):
                n += 1
                g = {"id": f"g-{n}", "status": status}
                if sid is not None:
                    g["claimed_by_sid"] = sid
                if claimed_by is not None:
                    g["claimed_by"] = claimed_by
                goals.append(g)
    lines = [json.dumps({"id": "asp-1", "goals": goals}), "", "{not json"]
    live = set(ws._claims_from_lines(lines))
    assert live, "premise: some of these goals hold a live claim"
    assert {sid for (_, sid) in ws._claim_pairs_from_lines(lines)} == live


# --- the alert the probe raises ---------------------------------------------------------------

_IDLE_BODY = {"agent": "alpha", "sid": "0123abcd", "host": "cc-09",
              "carrier_age_minutes": 1.0, "progress_age_minutes": 1440.0,
              "last_progress_kind": "close", "role": "worker", "held_goal": None,
              "body_state": "active", "verdict": ws.V_IDLE_NO_PROGRESS,
              "read_via": "authoritative"}


def _probe_sequence(monkeypatch, tmp_path, bodies):
    """A WorkerStallProbe whose successive ticks each see one body (the next in `bodies`)."""
    probe = _probe_with(monkeypatch, tmp_path, bodies[0])
    base = ws.scan()
    ticks = iter({**base, "bodies": [b], "alerts": [b] if ws.is_alerting(b["verdict"]) else []}
                 for b in bodies)
    monkeypatch.setattr(ws, "scan", lambda *a, **k: next(ticks))
    return probe


def test_idle_alert_says_idle_and_names_the_progress_it_lacks(tmp_path, monkeypatch):
    """A FRESH carrier makes 'last ticked N minutes ago' false, and the Body holds no claim by
    definition so 'while holding None' reads as a probe bug. The sentence says what the carrier
    cannot: it ticks, and has made no progress.
    MUTATION (drop the idle branch from the summary chain): the between-units sentence appears."""
    probe = _probe_with(monkeypatch, tmp_path, dict(_IDLE_BODY))
    events = [e for e in probe.check() if e.event == "worker_stall"]
    assert len(events) == 1
    s = events[0].summary
    assert s.startswith("WORKER IDLE (ticking, not working)"), s
    assert "alpha body 0123abcd on cc-09" in s and "no progress for 1440.0m" in s, s
    assert "(last: close)" in s and "carrier is 1.0m old" in s, s
    assert "holding None" not in s and "died between units" not in s and "last ticked" not in s, s
    assert events[0].severity == "critical"


def test_an_idle_episode_alerts_once_and_clears_when_the_body_makes_progress(tmp_path, monkeypatch):
    working = {**_IDLE_BODY, "verdict": ws.V_ALIVE, "held_goal": "g-9-9", "progress_age_minutes": 0.0}
    probe = _probe_sequence(monkeypatch, tmp_path, [_IDLE_BODY, _IDLE_BODY, working])
    first = [e.event for e in probe.check()]
    again = [e.event for e in probe.check()]
    cleared = [e for e in probe.check() if e.event != "worker_stall_probe_blind_cleared"]
    assert first == ["worker_stall"]
    assert again == [], "a persistent idle Body logs once per episode, not once per tick"
    assert [e.event for e in cleared] == ["worker_stall_cleared"]
    assert "alpha body 0123abcd -> alive" in cleared[0].summary


_ALERT_SENTENCE = {
    ws.V_STALLED_WITH_CLAIM: "while holding g-1",
    ws.V_STALLED_NO_CLOSE: "died between units",
    ws.V_STALLED_PARKED: "parked past the",
    ws.V_IDLE_NO_PROGRESS: "WORKER IDLE",
}


def test_every_alerting_verdict_has_its_own_alert_sentence(tmp_path, monkeypatch):
    """guard-4180: a verdict wired into ALERTING_VERDICTS with no sentence of its own would
    render another verdict's text. The key-set equality is the tripwire: a fifth alerting
    verdict fails here until it is given a sentence and a row in the table above."""
    assert set(_ALERT_SENTENCE) == set(ws.ALERTING_VERDICTS), (
        "ALERTING_VERDICTS changed: give the new verdict its own summary sentence in "
        "WorkerStallProbe.check() and a row in _ALERT_SENTENCE")
    for verdict, needle in _ALERT_SENTENCE.items():
        body = {**_IDLE_BODY, "verdict": verdict,
                "held_goal": "g-1" if verdict == ws.V_STALLED_WITH_CLAIM else None,
                "body_state": "parked" if verdict == ws.V_STALLED_PARKED else "active"}
        events = [e for e in _probe_with(monkeypatch, tmp_path, body).check()
                  if e.event == "worker_stall"]
        assert len(events) == 1, verdict
        s = events[0].summary
        assert needle in s, (verdict, s)
        others = [n for v, n in _ALERT_SENTENCE.items() if v != verdict]
        assert not any(o in s for o in others), f"{verdict} rendered another verdict's sentence: {s}"
