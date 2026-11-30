#!/usr/bin/env python3
"""test_abandoned_claim.py — pins the abandoned-claim predicate ().

The four checks below are the goal's own verification criteria, in order. Two of
them are guarding against a WRONG DETECTOR rather than a missing one, which is
the point: this lane's failure mode is a false positive that releases a live
partner's claim, so `test_live_body_row_is_not_abandoned` and
`test_young_claim_is_reported_but_not_releasable` matter more than the happy path.
"""

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _abandoned_claim import (  # noqa: E402
    find_abandoned,
    find_dead_holders,
    held_goal_ids,
)

NOW = datetime(2026, 9, 4, 23, 0, 0)


def _goal(gid, *, status="in-progress", claimed_by="alpha", age_minutes=600):
    claimed_at = (NOW - timedelta(minutes=age_minutes)).isoformat(timespec="seconds")
    return {
        "id": gid,
        "title": f"title for {gid}",
        "status": status,
        "claimed_by": claimed_by,
        "claimed_at": claimed_at,
        "aspiration_id": "asp-369",
    }


def _team_state(**agents):
    return {"agent_status": agents}


# ---- check 1: abandoned claim is reported, with the population ----------------

def test_abandoned_claim_is_reported_with_population():
    # `g-1` is PENDING + claimed + past threshold + accounted for by no
    # in-flight row — an abandoned claim, and the shape the fleet actually
    # produces (aspirations-claim.sh leaves status at pending). This fixture
    # asserted it was NOT reported until 2026-09-12, which pinned the blind
    # predicate as correct behaviour: measured that day, `in-progress` was zero
    # across all 3058 live records, so the lane scanned an empty set on every
    # run of its life. See SCANNED_STATUSES in _abandoned_claim.py.
    report = find_abandoned(
        [
            _goal("g-369-08"),
            _goal("g-1", status="pending"),
            _goal("g-blocked", status="blocked"),
            {"id": "g-2"},
        ],
        _team_state(alpha={"in_flight": None, "in_flight_bodies": {}}),
        NOW,
    )
    assert report["abandoned_count"] == 2
    assert [r["goal_id"] for r in report["abandoned"]] == ["g-369-08", "g-1"]
    assert all(r["releasable"] is True for r in report["abandoned"])
    # The population must travel with the count — a bare "1" cannot be told
    # apart from a scan that read almost nothing (guard-3830).
    assert report["scanned_goals"] == 4
    assert report["claimed_open"] == 2


# ---- check 1b: a BLOCKED claim is never reported (the widening's safe edge) ----

def test_blocked_claim_is_excluded():
    """The load-bearing half of the 2026-09-12 widening (guard-2499).

    Widening to "any non-terminal" was measured before shipping and is
    DANGEROUS: all four blocked+claimed rows live that day were held by ALIVE
    partners (foxtrot x3, bravo — every agent's last_active inside six minutes)
    and all four cleared the 180m threshold, so the naive predicate reported
    them RELEASABLE. A blocked goal's claim is the holder's deliberate state
    while its blocker is worked; no Body is executing it, so no in-flight row
    exists, and that is normal rather than abandonment.
    """
    report = find_abandoned(
        [_goal("g-blocked", status="blocked", age_minutes=9999)],
        _team_state(alpha={"in_flight": None, "in_flight_bodies": {}}),
        NOW,
    )
    assert report["abandoned_count"] == 0
    assert report["releasable_count"] == 0
    # Scanned but deliberately not counted — the exclusion is in the predicate,
    # not in an empty input (guard-1715: an all-clear over an empty population
    # is indistinguishable from one that examined everything).
    assert report["scanned_goals"] == 1
    assert report["claimed_open"] == 0


# ---- check 2: a live body row means NOT abandoned -----------------------------

def test_live_body_row_is_not_abandoned():
    """The in_flight_bodies half. Reading only `in_flight` opens the detector
    completely (g-306-276) — a worker Body is invisible in `in_flight`."""
    report = find_abandoned(
        [_goal("g-369-08")],
        _team_state(
            alpha={
                "in_flight": None,  # reducer row empty — the trap
                "in_flight_bodies": {"sid-abc123": {"goal_id": "g-369-08"}},
            }
        ),
        NOW,
    )
    assert report["abandoned_count"] == 0, (
        "a goal held by a live WORKER Body was reported abandoned — the detector "
        "is reading only the reducer-owned in_flight shape"
    )
    assert report["in_flight_rows"] == 1


def test_legacy_in_flight_shape_also_counts_as_held():
    report = find_abandoned(
        [_goal("g-326-85")],
        _team_state(foxtrot={"in_flight": {"goal_id": "g-326-85"}}),
        NOW,
    )
    assert report["abandoned_count"] == 0


def test_held_goal_ids_names_the_holder():
    held = held_goal_ids(
        _team_state(
            alpha={"in_flight_bodies": {"sid-deadbeef00": {"goal_id": "g-1"}}},
            zeta={"in_flight": {"goal_id": "g-2"}},
        )
    )
    assert "alpha:body:sid-dead" in held["g-1"]
    assert held["g-2"] == ["zeta:in_flight"]


# ---- check 3: young claim reported but NOT released ---------------------------

def test_young_claim_is_reported_but_not_releasable():
    """The claim-write -> first-row-write race. A Body that has claimed but not
    yet written its in_flight row holds a REAL claim; reaping it is the failure
    this threshold exists to prevent."""
    report = find_abandoned(
        [_goal("g-fresh", age_minutes=5)],
        _team_state(alpha={"in_flight_bodies": {}}),
        NOW,
        threshold_minutes=180,
    )
    assert report["abandoned_count"] == 1, "a young claim must still be REPORTED"
    assert report["releasable_count"] == 0, "a young claim must NOT be releasable"
    assert "younger than threshold" in report["abandoned"][0]["hold_reasons"][0]


def test_unparseable_claimed_at_blocks_release():
    goal = _goal("g-bad")
    goal["claimed_at"] = "not-a-timestamp"
    goal.pop("started", None)
    report = find_abandoned([goal], _team_state(alpha={}), NOW)
    assert report["abandoned_count"] == 1
    assert report["releasable_count"] == 0


def test_non_authoritative_read_releases_nothing():
    """guard-980: the local tree is a read-through cache. A mirror read showing
    zero in-flight rows makes every claim look abandoned, so an unauthoritative
    read must report and release NOTHING."""
    report = find_abandoned(
        [_goal("g-369-08")],
        _team_state(alpha={}),
        NOW,
        authoritative=False,
    )
    assert report["abandoned_count"] == 1
    assert report["releasable_count"] == 0
    assert any("NOT authoritative" in r for r in report["abandoned"][0]["hold_reasons"])


def test_unclaimed_and_terminal_goals_are_ignored():
    report = find_abandoned(
        [
            _goal("g-unclaimed", claimed_by=None),
            _goal("g-done", status="completed"),
        ],
        _team_state(alpha={}),
        NOW,
    )
    assert report["abandoned_count"] == 0
    assert report["claimed_open"] == 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(__import__("pytest").main([__file__, "-q"]))


# ---- check 5: the WRAPPER's production arg shape -----------------------------
# The four tests above pin the pure predicate, and every one of them passed
# while the lane's remediation half was dead on arrival: `--apply` called
# `aspirations-release.sh --reason-kind progress` with no `--reason`, which that
# script REFUSES (exit 1, "the token types the reason; it does not replace it"),
# and `>/dev/null 2>&1` swallowed the message. Detection worked from day one;
# nothing ever released. That is guard-920 exactly — a regression test must
# replicate the LITERAL production arg shape, not the contract-ideal one — so
# these two tests read the wrapper and the CLI as they will actually be invoked.

import json  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
WRAPPER = SCRIPTS / "abandoned-claim-check.sh"
CLI = SCRIPTS / "abandoned-claim-check.py"


def test_release_invocation_passes_reason_alongside_reason_kind():
    """`--reason-kind` TYPES a reason, it does not replace one.

    CHANGED 2026-11-17 (claim take-back change 2): the release moved from a wrapper
    loop over aspirations-release.sh into the CLI, which re-reads the claim first and
    reads had_claim from the response. So this reads the CLI's release call as it is
    made, and pins that the wrapper no longer releases on its own."""
    code = "\n".join(ln for ln in WRAPPER.read_text(encoding="utf-8").splitlines()
                     if not ln.lstrip().startswith("#"))
    assert "aspirations-release.sh" not in code, (
        "the wrapper releases by itself again: that path skips the re-read")
    goal = _goal("g-369-08")
    fake = _ApplyRt([goal])
    report = find_abandoned([goal], _team_state(alpha={}), NOW)
    cli.apply_releases(report, rt=fake, caller="bravo", caller_sid=None, say=lambda *a: None)
    (call,) = fake.paths("/v1/aspirations/release")
    assert call["query"]["reason_kind"] == "progress" and call["query"]["reason"].strip()


def test_apply_is_not_gated_on_text_output_mode():
    """`--apply --json` must not be a silent no-op."""
    # Comment lines are stripped first: the wrapper QUOTES the old gate in the
    # comment explaining why it was removed, and a whole-file substring check
    # would fail on the explanation rather than on the code (this test did
    # exactly that on its first run).
    code = "\n".join(
        ln for ln in WRAPPER.read_text(encoding="utf-8").splitlines()
        if not ln.lstrip().startswith("#")
    )
    assert "APPLY -eq 1 && $JSON -eq 0" not in code, (
        "the apply path is gated off in --json mode; the machine-readable form "
        "would produce output byte-identical to a dry run while releasing nothing"
    )


def test_releasable_ids_emitted_in_both_output_modes(tmp_path):
    """The wrapper's --apply loop reads this marker; text-only emission made the
    report (`releasable_count: 1`) and the action ("nothing met all four
    keep-safe conditions") disagree with nothing saying so."""
    goals = tmp_path / "goals.json"
    ts = tmp_path / "ts.json"
    goals.write_text(json.dumps([_goal("g-369-08")]), encoding="utf-8")
    ts.write_text(json.dumps(_team_state(alpha={})), encoding="utf-8")
    base = [sys.executable, str(CLI), "--goals", str(goals),
            "--team-state", str(ts), "--authoritative"]

    text = subprocess.run(base, capture_output=True, text=True, check=True).stdout
    js = subprocess.run(base + ["--json"], capture_output=True, text=True,
                        check=True).stdout

    assert "RELEASABLE_IDS g-369-08" in text
    assert "RELEASABLE_IDS g-369-08" in js, (
        "the marker is missing in --json mode, so the wrapper's --apply loop "
        "finds no ids and releases nothing"
    )
    # ...and stripping the marker (what the wrapper does) must leave valid JSON.
    stripped = "\n".join(
        ln for ln in js.splitlines() if not ln.startswith("RELEASABLE_IDS ")
    )
    assert json.loads(stripped)["releasable_count"] == 1


# ---- : keep-safe condition 5, the holder's body-heartbeat carrier -----
#
# THE DEFECT. Conditions 1-4 all read the in-flight rows, and a long worker run
# whose `in_flight_bodies` row is missing or reaped meets every one: 
# was released at 08:54 on 2026-10-20 and the SAME sid completed it at 09:05. The
# fix reads the holder's carrier. Each "keeps"/"releases" case below has its
# opposite beside it, so a condition that always fires, or never does, goes red.

import importlib.util  # noqa: E402
import types  # noqa: E402

import pytest  # noqa: E402

import _paths  # noqa: E402
from _abandoned_claim import CARRIER_NOT_LIVE  # noqa: E402

SID = "2866bd0c-70a0-4c88-8400-3ce8a4c8fe23"
_SPEC = importlib.util.spec_from_file_location("abandoned_claim_check_ut", CLI)
cli = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cli)


class _ApplyRt:
    """The daemon client as apply_releases uses it (claim take-back change 2): it
    answers the one-goal re-read from `goals`, answers a release the way the route
    does (had_claim says whether there was a claim to pop, and the pop happens),
    and records every call in order. `fail` maps a path to the exception it raises;
    `release_response` replaces the release answer (a lost race)."""

    def __init__(self, goals, *, source="world"):
        self.goals = {g["id"]: {**g, "source": g.get("source", source)} for g in goals}
        self.calls = []
        self.fail = {}
        self.release_response = None
        self.row_removed = True

    def paths(self, path):
        return [c for c in self.calls if c["path"] == path]

    def rt_call(self, method, path, query=None, body=None, headers=None):
        query = dict(query or {})
        self.calls.append({"method": method, "path": path, "query": query, "body": body})
        if path in self.fail:
            raise self.fail[path]
        if path == "/v1/aspirations/query":
            rec = self.goals.get(query["goal_field_value"])
            return json.dumps([] if rec is None else [dict(rec)])
        if path == "/v1/aspirations/release":
            if self.release_response is not None:
                return json.dumps(self.release_response)
            rec = self.goals.get(query["id"], {})
            had = bool(rec.get("claimed_by"))
            for key in ("claimed_by", "claimed_by_sid", "claimed_at"):
                rec.pop(key, None)
            if rec.get("status") == "in-progress":
                rec["status"] = "pending"
            return json.dumps({"ok": True, "goal": query["id"], "had_claim": had,
                               "warnings": []})
        if path == "/v1/team-state/clear-body-row":
            return json.dumps({"ok": True, "agent": query["agent"], "sid": query["sid"],
                               "removed": self.row_removed})
        if path == "/v1/board/post":
            return json.dumps({"ok": True, "id": "msg-test-0001"})
        raise AssertionError(f"unexpected daemon call {method} {path}")


def _held_goal(gid, *, sid=SID, age_minutes=252, **kw):
    goal = _goal(gid, age_minutes=age_minutes, **kw)
    if sid is not None:
        goal["claimed_by_sid"] = sid
    return goal


def _reader(verdict, **evidence):
    """A carrier_reader that answers `verdict` and records every (agent, sid) asked."""
    calls = []

    def read(agent, sid):
        calls.append((agent, sid))
        return verdict, dict(evidence)

    read.calls = calls
    return read


def _raising(exc):
    def read(agent, sid):
        raise exc

    return read


def test_a_fresh_carrier_keeps_a_claim_the_first_four_conditions_would_release():
    goals, ts = [_held_goal("g-115-5399")], _team_state(alpha={})
    # The control: with no reader this is the  shape and it IS releasable.
    assert find_abandoned(goals, ts, NOW)["releasable_count"] == 1

    reader = _reader("fresh-correct", carrier_age_minutes=5.0, carrier_host="box-1",
                     read_via="authoritative")
    report = find_abandoned(goals, ts, NOW, carrier_reader=reader)
    row = report["abandoned"][0]

    assert report["abandoned_count"] == 1, "detection must be unchanged: the row is still reported"
    assert (row["releasable"], report["releasable_count"], report["carrier_held"]) == (False, 0, 1)
    assert row["hold_reasons"] == [
        "holder session 2866bd0c is live: its body-heartbeat carrier is 5m old on box-1"]
    assert row["carrier"]["verdict"] == "fresh-correct"
    assert reader.calls == [("alpha", SID)]
    assert report["carrier_checked"] is True


def test_a_carrier_kept_live_by_a_recorded_provider_block_says_so():
    """: 180 minutes old is live only because the Body recorded when its provider
    will answer. The reason names that, or a reader sees a stale carrier kept for no reason."""
    reader = _reader("fresh-correct", carrier_age_minutes=180.0, carrier_host="box-1",
                     read_via="authoritative", carrier_blocked_until="2026-11-03T05:00:00",
                     held_by_block=True)
    row = find_abandoned([_held_goal("g-115-12841")], _team_state(alpha={}), NOW,
                         carrier_reader=reader)["abandoned"][0]
    assert row["releasable"] is False
    assert row["hold_reasons"] == [
        "holder session 2866bd0c is live: its body-heartbeat carrier is 180m old on box-1, "
        "and it records a provider usage-limit block until 2026-11-03T05:00:00"]
    assert row["carrier"]["blocked_until"] == "2026-11-03T05:00:00"


def test_a_recorded_block_that_did_not_hold_the_carrier_is_not_named_as_the_reason():
    """The stamp is on the carrier but the carrier was fresh without it, so it explains nothing."""
    reader = _reader("fresh-correct", carrier_age_minutes=5.0, carrier_host="box-1",
                     read_via="authoritative", carrier_blocked_until="2026-11-03T05:00:00")
    row = find_abandoned([_held_goal("g-115-12841")], _team_state(alpha={}), NOW,
                         carrier_reader=reader)["abandoned"][0]
    assert row["hold_reasons"] == [
        "holder session 2866bd0c is live: its body-heartbeat carrier is 5m old on box-1"]
    assert row["carrier"]["blocked_until"] is None


@pytest.mark.parametrize("verdict,evidence", [
    ("stale", {"carrier_age_minutes": 131.0, "carrier_host": "box-1", "read_via": "authoritative"}),
    ("closed", {"carrier_age_minutes": 5.0, "carrier_body_state": "closed-graceful",
                "read_via": "authoritative"}),
    ("fresh-wrong", {"carrier_age_minutes": 5.0, "carrier_sid": "0ther-si", "read_via": "authoritative"}),
    ("absent", {}),  # the sweep's reader sets no read_via on a missing object
])
def test_a_carrier_that_says_the_holder_is_gone_still_releases(verdict, evidence):
    assert verdict in CARRIER_NOT_LIVE
    report = find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW,
                            carrier_reader=_reader(verdict, **evidence))
    row = report["abandoned"][0]
    assert (row["releasable"], row["hold_reasons"], report["carrier_held"]) == (True, [], 0)
    assert row["carrier"]["verdict"] == verdict
    assert row["carrier"]["age_minutes"] == evidence.get("carrier_age_minutes")


@pytest.mark.parametrize("reader", [
    _reader("unreadable"),
    _reader("a-verdict-nobody-defined"),
    _raising(RuntimeError("store down")),
    _raising(SystemExit(1)),
    (lambda agent, sid: None),
], ids=["unreadable", "unknown-verdict", "raises", "system-exit", "not-a-pair"])
def test_an_unreadable_carrier_reports_the_row_without_releasing_it(reader):
    report = find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW,
                            carrier_reader=reader)
    row = report["abandoned"][0]
    assert report["abandoned_count"] == 1
    assert (row["releasable"], report["releasable_count"], report["carrier_held"]) == (False, 0, 1)
    assert "UNREADABLE" in row["hold_reasons"][0] and "not releasing" in row["hold_reasons"][0]


@pytest.mark.parametrize("via", ["fallback-local", "systemexit"])
def test_a_not_live_verdict_read_from_the_mirror_is_not_proof_but_a_live_one_is(via):
    ts = _team_state(alpha={})
    stale = find_abandoned([_held_goal("g-1")], ts, NOW, carrier_reader=_reader(
        "stale", carrier_age_minutes=300.0, read_via=via))["abandoned"][0]
    assert stale["releasable"] is False and "local mirror" in stale["hold_reasons"][0]
    # Fresh evidence is evidence of life wherever it was read.
    fresh = find_abandoned([_held_goal("g-1")], ts, NOW, carrier_reader=_reader(
        "fresh-correct", carrier_age_minutes=2.0, read_via=via))["abandoned"][0]
    assert fresh["releasable"] is False and "is live" in fresh["hold_reasons"][0]


def test_the_carrier_is_read_once_per_holder_and_only_for_rows_that_would_release():
    reader = _reader("stale", carrier_age_minutes=200.0, read_via="authoritative")
    goals = [
        _held_goal("g-1"), _held_goal("g-2"),        # one holder, two claims: ONE read
        _held_goal("g-3", age_minutes=10),           # younger than the threshold: no read
        _held_goal("g-4", sid="other-sid-0000"),     # a second holder: its own read
    ]
    report = find_abandoned(goals, _team_state(alpha={}), NOW, carrier_reader=reader)
    assert sorted(reader.calls) == [("alpha", SID), ("alpha", "other-sid-0000")]
    assert report["carrier_reads"] == 2
    # Two rows share one read but not one dict: a caller editing a row must not edit its sibling.
    rows = {r["goal_id"]: r for r in report["abandoned"]}
    assert rows["g-1"]["carrier"] == rows["g-2"]["carrier"]
    assert rows["g-1"]["carrier"] is not rows["g-2"]["carrier"]
    assert rows["g-3"]["carrier"] is None, "a row younger than the threshold is never consulted"

    # A row an in-flight row accounts for, and a run that was not authoritative,
    # release nothing whatever the carrier says - so neither may cost a read.
    idle = _reader("stale")
    held_ts = _team_state(alpha={"in_flight_bodies": {SID: {"goal_id": "g-1"}}})
    find_abandoned([_held_goal("g-1")], held_ts, NOW, carrier_reader=idle)
    find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW, authoritative=False,
                   carrier_reader=idle)
    assert idle.calls == []


def test_without_a_reader_condition_5_is_not_evaluated_and_the_report_says_so():
    report = find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW)
    assert report["carrier_checked"] is False and report["carrier_reads"] == 0
    assert report["abandoned"][0]["carrier"] is None and report["abandoned"][0]["releasable"]


def test_a_claim_that_records_no_sid_is_decided_by_the_first_four_conditions():
    reader = _reader("fresh-correct")
    row = find_abandoned([_held_goal("g-1", sid=None)], _team_state(alpha={}), NOW,
                         carrier_reader=reader)["abandoned"][0]
    assert row["releasable"] is True and reader.calls == []
    assert row["carrier"]["verdict"] == "no-sid"


def test_the_production_reader_speaks_the_predicates_vocabulary(tmp_path, monkeypatch):
    """The wiring, end to end through real carrier files: the reader the CLI builds
    (stranded-claim-sweep's `_body_carrier_verdict`) must answer in words the
    predicate acts on. A reader that said `fresh_correct` would read as UNREADABLE
    and hold every row; one that said `live` would release every live holder."""
    agent_dir = tmp_path / "agents" / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    monkeypatch.setattr(_paths, "agent_dir", lambda name: agent_dir)
    reader = cli._carrier_reader()  # re-executes the sweep, which binds the patched agent_dir

    def beat(minutes_ago, *, sid=SID, state="active"):
        ts = (datetime.now() - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")
        return json.dumps({"sid": sid, "agent": "alpha", "host": "box-1", "ts": ts,
                           "body_state": state})

    cases = [  # (carrier file body or None, expected verdict, releasable)
        (beat(5), "fresh-correct", False),
        (beat(130), "stale", True),
        (beat(5, state="closed-graceful"), "closed", True),
        (beat(5, sid="0ther-sid"), "fresh-wrong", True),
        (None, "absent", True),
        ("{ not json", "unreadable", False),
    ]
    now = datetime.now()
    for body, verdict, releasable in cases:
        path = agent_dir / "session" / f"body-heartbeat-{SID}.json"
        path.unlink(missing_ok=True)
        if body is not None:
            path.write_text(body, encoding="utf-8")
        goal = _held_goal("g-1")
        goal["claimed_at"] = (now - timedelta(minutes=600)).isoformat(timespec="seconds")
        report = find_abandoned([goal], _team_state(alpha={}), now, carrier_reader=reader)
        row = report["abandoned"][0]
        assert (row["carrier"]["verdict"], row["releasable"]) == (verdict, releasable), body


def _no_diary(agent, sid, goal_id, since_iso):
    """The diary reader the CLI tests run with unless they pass one: it finds nothing,
    so the carrier decides, and no test reads the live world's diary carriers."""
    return {"hit": False, "row_ts": None, "provenance": "absent"}


def _run_cli(tmp_path, monkeypatch, capsys, goals, reader, *extra, team_state=None,
             diary=None):
    goals_file, ts_file = tmp_path / "goals.json", tmp_path / "ts.json"
    goals_file.write_text(json.dumps(goals), encoding="utf-8")
    ts_file.write_text(json.dumps(team_state or _team_state(alpha={})), encoding="utf-8")
    monkeypatch.setattr(cli, "_carrier_reader", lambda: reader)
    monkeypatch.setattr(cli, "_diary_reader", lambda: diary or _no_diary)
    monkeypatch.setattr(sys, "argv", ["abandoned-claim-check.py", "--goals", str(goals_file),
                                      "--team-state", str(ts_file), "--authoritative", *extra])
    assert cli.main() == 0
    return capsys.readouterr().out


def _split_reader(agent, sid):
    """SID's holder is alive; every other holder's carrier is long stale."""
    if sid == SID:
        return "fresh-correct", {"carrier_age_minutes": 3.0, "carrier_host": "box-1",
                                 "read_via": "authoritative"}
    return "stale", {"carrier_age_minutes": 200.0, "carrier_host": "box-2",
                     "read_via": "authoritative"}


def test_the_cli_prints_the_carrier_beside_a_releasable_row_and_acts_on_the_same_set(
        tmp_path, monkeypatch, capsys):
    goals = [_held_goal("g-live"), _held_goal("g-dead", sid="dead-sid-0000")]
    text = _run_cli(tmp_path, monkeypatch, capsys, goals, _split_reader)
    lines = text.splitlines()

    assert "releasable=1 carrier_held=1" in lines[0]
    dead = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith("RELEASABLE g-dead"))
    assert lines[dead + 1].strip() == "holder carrier: stale, 200m old, on box-2"
    live = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith("hold") and "g-live" in ln)
    assert "holder session 2866bd0c is live" in lines[live + 1]
    # The report and the action name ONE set (guard-6040): the marker the --apply loop
    # reads must list the releasable row and not the one the carrier holds back.
    assert [ln for ln in lines if ln.startswith("RELEASABLE_IDS")] == ["RELEASABLE_IDS g-dead"]


def test_the_cli_json_and_its_marker_agree_when_a_carrier_holds_a_row_back(
        tmp_path, monkeypatch, capsys):
    goals = [_held_goal("g-live"), _held_goal("g-dead", sid="dead-sid-0000")]
    out = _run_cli(tmp_path, monkeypatch, capsys, goals, _split_reader, "--json")
    marker = [ln for ln in out.splitlines() if ln.startswith("RELEASABLE_IDS ")]
    report = json.loads("\n".join(ln for ln in out.splitlines()
                                  if not ln.startswith("RELEASABLE_IDS ")))
    from_rows = sorted(r["goal_id"] for r in report["abandoned"] if r["releasable"])
    assert marker == ["RELEASABLE_IDS g-dead"] and from_rows == ["g-dead"]
    assert (report["releasable_count"], report["carrier_held"], report["abandoned_count"]) == (1, 1, 2)


def test_a_carrier_reader_that_cannot_be_built_holds_every_row_instead_of_releasing(monkeypatch):
    """The CLI loads the sweep by path. If that fails, the answer is "cannot tell",
    never "nobody is alive": a missing sibling module must not turn the lane into a
    releaser that reads no carrier at all."""
    def boom(*_args, **_kwargs):
        raise ImportError("sweep module missing")

    # Patch the CLI module's own name, not the real importlib: pytest's assertion
    # rewriter calls importlib.util.spec_from_file_location on every test import.
    monkeypatch.setattr(cli, "importlib", types.SimpleNamespace(
        util=types.SimpleNamespace(spec_from_file_location=boom)))
    reader = cli._carrier_reader()
    verdict, evidence = reader("alpha", SID)
    assert verdict == "unreadable" and "sweep module missing" in evidence["error"]

    report = find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW, carrier_reader=reader)
    assert (report["abandoned_count"], report["releasable_count"], report["carrier_held"]) == (1, 0, 1)


def test_the_wrapper_counts_five_conditions_and_the_release_reason_names_the_fifth():
    """The CLI is the lane's only releaser; what it prints and what it writes
    into the released goal's notes is what a reader finds afterwards.

    CHANGED 2026-11-17 (claim take-back change 2): these strings moved with the
    release from the wrapper into the CLI, so they are read from what the CLI says
    (its source still QUOTES the old "four" message in a comment about the fix)."""
    said = []
    cli.apply_releases({"abandoned": [], "dead_holders": []}, rt=_ApplyRt([]),
                       caller="bravo", caller_sid=None, say=said.append)
    assert len(said) == 1 and "nothing met all five keep-safe conditions" in said[0]
    assert "nothing met all four" not in said[0]
    reason = cli._release_reason("abandoned", {}, 180, 180)
    assert "body-heartbeat carrier does not read live" in reason
    # : the released goal's note also says the diary carrier was read.
    assert "no row for this goal in the last 180m was read from its diary carrier" in reason


# ---- : the second class - the in-flight row OUTLIVES its holder ---------
#
# THE DEFECT. find_abandoned skips any goal an in-flight row names, and a dead Body's
# `in_flight_bodies` row persists until someone reaps it (the reaper is owning-agent-only;
# the owner's sweep keeps a claim with any diary row after it). So a claim whose Body died
# with its row in place was invisible:  (a 1.19 h recurring inbox sweep) sat
# claimed 14.7 h on 2026-09-25 while this lane read abandoned=0.
# find_dead_holders reads the holder's carrier for exactly those claims, and REPORTS them.
# Every "reports" case below has its opposite beside it, so a predicate that always fires,
# or never does, goes red. The fixture is the goal's own check: a foreign in-progress
# claim, a stale carrier, a persistent row; and the same claim with a live holder.

_DEAD = ("stale", {"carrier_age_minutes": 223.0, "carrier_host": "box-1", "read_via": "authoritative"})


def _row_ts(gid="g-1", *, sid=SID, agent="alpha"):
    """Team-state whose `agent` shard holds an in_flight_bodies row for `sid` naming `gid`."""
    return _team_state(**{agent: {"in_flight_bodies": {sid: {"goal_id": gid}}}})


def test_a_row_that_outlives_its_dead_holder_is_reported_where_the_first_class_is_blind():
    goals, ts = [_held_goal("g-115-817", age_minutes=600)], _row_ts("g-115-817")
    # The control: the first class cannot see it, because a row accounts for the claim.
    assert find_abandoned(goals, ts, NOW)["abandoned_count"] == 0

    reader = _reader(_DEAD[0], **_DEAD[1])
    report = find_dead_holders(goals, ts, NOW, carrier_reader=reader)
    assert (report["dead_holder_count"], report["dead_holder_examined"],
            report["dead_holder_unread"]) == (1, 1, 0)
    row = report["dead_holders"][0]
    assert (row["goal_id"], row["claimed_by"], row["claimed_by_sid"]) == ("g-115-817", "alpha", SID)
    assert row["age_minutes"] == 600.0 and row["carrier"]["verdict"] == "stale"
    # CHANGED 2026-11-17 (claim take-back change 2): the row was report-only and
    # carried no `releasable`. It now does, and a caller that does not vouch for
    # its team-state read (authoritative defaults False) still releases nothing.
    assert row["releasable"] is False
    assert row["hold_reasons"] == ["team-state read was NOT authoritative"]
    assert reader.calls == [("alpha", SID)]


def test_a_live_holder_is_examined_and_never_reported():
    goals, ts = [_held_goal("g-1", age_minutes=600)], _row_ts()
    reader = _reader("fresh-correct", carrier_age_minutes=5.0, carrier_host="box-1",
                     read_via="authoritative")
    report = find_dead_holders(goals, ts, NOW, carrier_reader=reader)
    # examined=1 is the positive control: the predicate LOOKED, and the answer was "alive".
    assert (report["dead_holder_count"], report["dead_holder_examined"],
            report["dead_holder_unread"]) == (0, 1, 0)
    assert reader.calls == [("alpha", SID)]


@pytest.mark.parametrize("verdict,evidence", [
    ("stale", {"carrier_age_minutes": 131.0, "carrier_host": "box-1", "read_via": "authoritative"}),
    ("closed", {"carrier_age_minutes": 5.0, "carrier_body_state": "closed-graceful",
                "read_via": "authoritative"}),
    ("fresh-wrong", {"carrier_age_minutes": 5.0, "carrier_sid": "0ther-si", "read_via": "authoritative"}),
    ("absent", {}),  # the sweep's reader sets no read_via on a missing object
])
def test_every_positive_not_live_verdict_reports_the_claim(verdict, evidence):
    assert verdict in CARRIER_NOT_LIVE
    report = find_dead_holders([_held_goal("g-1")], _row_ts(), NOW,
                               carrier_reader=_reader(verdict, **evidence))
    assert report["dead_holder_count"] == 1 and report["dead_holders"][0]["carrier"]["verdict"] == verdict


@pytest.mark.parametrize("reader", [
    _reader("unreadable"),
    _reader("a-verdict-nobody-defined"),
    _raising(RuntimeError("store down")),
    _raising(SystemExit(1)),
    (lambda agent, sid: None),
], ids=["unreadable", "unknown-verdict", "raises", "system-exit", "not-a-pair"])
def test_an_unjudgeable_carrier_reports_nothing_and_is_counted(reader):
    report = find_dead_holders([_held_goal("g-1")], _row_ts(), NOW, carrier_reader=reader)
    assert (report["dead_holder_count"], report["dead_holder_examined"],
            report["dead_holder_unread"]) == (0, 1, 1)


@pytest.mark.parametrize("via", ["fallback-local", "systemexit"])
def test_a_not_live_verdict_read_from_the_mirror_reports_nothing_and_is_counted(via):
    # guard-980: a lagging mirror shows an old carrier for a Body that is beating now.
    report = find_dead_holders([_held_goal("g-1")], _row_ts(), NOW, carrier_reader=_reader(
        "stale", carrier_age_minutes=300.0, read_via=via))
    assert (report["dead_holder_count"], report["dead_holder_unread"]) == (0, 1)


def test_only_a_row_of_the_holders_own_sid_accounts_for_the_claim():
    goal = [_held_goal("g-1")]
    idle = _reader(*_DEAD[:1], **_DEAD[1])
    wrong_sid = _row_ts(sid="a-different-sid")                    # a phantom row, not this holder's
    wrong_goal = _row_ts("g-other")                               # this holder's row names another goal
    wrong_agent = _row_ts(agent="zeta")                           # the row sits on another agent's shard
    no_row = _team_state(alpha={})                                # find_abandoned's class
    reducer = _team_state(alpha={"in_flight": {"goal_id": "g-1"},
                                 "in_flight_bodies": {SID: {"goal_id": "g-1"}}})
    for ts in (wrong_sid, wrong_goal, wrong_agent, no_row, reducer):
        report = find_dead_holders(goal, ts, NOW, carrier_reader=idle)
        assert (report["dead_holder_count"], report["dead_holder_examined"]) == (0, 0), ts
    # A reducer's claim carries no Body carrier, so reading one would call every live
    # reducer dead: the reducer row excludes the claim before any read is made.
    assert idle.calls == []
    # ...and the no-row case is still the first class's, releasable as before.
    assert find_abandoned(goal, no_row, NOW)["releasable_count"] == 1


@pytest.mark.parametrize("goal", [
    _held_goal("g-1", age_minutes=10),                 # younger than the 180 m floor
    _held_goal("g-1", status="blocked"),               # a deliberate hold, never scanned
    _held_goal("g-1", status="completed"),
    _held_goal("g-1", claimed_by=None),
    _held_goal("g-1", sid=None),                       # no sid, so no carrier to read
    {**_held_goal("g-1"), "claimed_at": "not-a-timestamp"},
], ids=["young", "blocked", "terminal", "unclaimed", "no-sid", "unparseable-age"])
def test_the_age_status_and_sid_conditions_gate_the_read(goal):
    reader = _reader(*_DEAD[:1], **_DEAD[1])
    report = find_dead_holders([goal], _row_ts(), NOW, carrier_reader=reader)
    assert (report["dead_holder_count"], report["dead_holder_examined"]) == (0, 0)
    assert reader.calls == []


def test_without_a_reader_no_dead_holder_is_evaluated_and_the_report_says_so():
    report = find_dead_holders([_held_goal("g-1")], _row_ts(), NOW)
    assert (report["dead_holder_count"], report["dead_holder_examined"]) == (0, 0)


def test_the_production_reader_speaks_the_dead_holder_vocabulary(tmp_path, monkeypatch):
    """Real carrier files through the reader the CLI builds: the words it answers in
    must be the words find_dead_holders acts on. A reader that said `dead` would be
    unjudgeable and the lane would report nothing, ever."""
    agent_dir = tmp_path / "agents" / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    monkeypatch.setattr(_paths, "agent_dir", lambda name: agent_dir)
    reader = cli._carrier_reader()
    now = datetime.now()

    def beat(minutes_ago, *, sid=SID, state="active"):
        ts = (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")
        return json.dumps({"sid": sid, "agent": "alpha", "host": "box-1", "ts": ts,
                           "body_state": state})

    cases = [  # (carrier file body or None, reported, unread)
        (beat(5), 0, 0),                                  # alive: silent, though examined
        (beat(130), 1, 0),                                # 's shape: frozen carrier
        (beat(5, state="closed-graceful"), 1, 0),
        (beat(5, sid="0ther-sid"), 1, 0),
        (None, 1, 0),
        ("{ not json", 0, 1),
    ]
    for body, reported, unread in cases:
        path = agent_dir / "session" / f"body-heartbeat-{SID}.json"
        path.unlink(missing_ok=True)
        if body is not None:
            path.write_text(body, encoding="utf-8")
        goal = _held_goal("g-1")
        goal["claimed_at"] = (now - timedelta(minutes=600)).isoformat(timespec="seconds")
        report = find_dead_holders([goal], _row_ts(), now, carrier_reader=reader)
        assert (report["dead_holder_count"], report["dead_holder_unread"],
                report["dead_holder_examined"]) == (reported, unread, 1), body


def _cli_dead_holder_goal():
    """The CLI reads the real clock, not NOW, so this claim is dated against it."""
    goal = _held_goal("g-115-817")
    goal["claimed_at"] = (datetime.now() - timedelta(minutes=600)).isoformat(timespec="seconds")
    return goal


# CHANGED 2026-11-17 (claim take-back change 2), both tests below. They pinned the
# dead-holder row OUT of the release marker ("report-only"). A stale carrier 223m old,
# the holder's own, read from the store of record on an authoritative read, now meets
# the release rule, so the row prints RELEASABLE and the marker names it. The lead
# text survives for the rows that do not meet the rule (the absent-carrier case).


def test_the_cli_prints_a_dead_holder_row_and_marks_it_releasable_under_the_reap_rule(
        tmp_path, monkeypatch, capsys):
    goals, ts = [_cli_dead_holder_goal()], _row_ts("g-115-817")
    out = _run_cli(tmp_path, monkeypatch, capsys, goals, lambda a, s: _DEAD, team_state=ts)
    lines = out.splitlines()

    assert "abandoned=0 releasable=0" in lines[0]
    assert "dead_holder_releasable=1" in lines[0]
    assert lines[0].endswith("dead_holder=1 dead_holder_examined=1 dead_holder_unread=0")
    at = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith("DEAD-HOLDER g-115-817"))
    assert re.fullmatch(r"DEAD-HOLDER g-115-817 claimed_by=alpha age=60[01]m \| title for g-115-817",
                        lines[at].strip())
    assert lines[at + 1].strip() == ("holder carrier: stale, 223m old, on box-1; its in_flight_bodies "
                                     "row 2866bd0c still names the goal")
    assert lines[at + 2].strip().startswith("RELEASABLE: the holder's own carrier, stale")
    assert [ln for ln in lines if ln.startswith("RELEASABLE_IDS")] == ["RELEASABLE_IDS g-115-817"]

    # The negative control: a carrier that never reached the store stays a lead.
    out = _run_cli(tmp_path, monkeypatch, capsys, goals, lambda a, s: ("absent", {}), team_state=ts)
    lines = out.splitlines()
    at = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith("DEAD-HOLDER g-115-817"))
    assert "carrier 'absent' is report-only" in lines[at + 2]
    assert f"--agent alpha --sid {SID} --dry-run" in lines[at + 2]
    assert not [ln for ln in lines if ln.startswith("RELEASABLE_IDS")]


def test_the_cli_json_carries_the_dead_holder_rows_and_the_release_marker(
        tmp_path, monkeypatch, capsys):
    goals, ts = [_cli_dead_holder_goal()], _row_ts("g-115-817")
    out = _run_cli(tmp_path, monkeypatch, capsys, goals, lambda a, s: _DEAD, "--json", team_state=ts)
    assert [ln for ln in out.splitlines() if ln.startswith("RELEASABLE_IDS")] == [
        "RELEASABLE_IDS g-115-817"]
    report = json.loads("\n".join(ln for ln in out.splitlines()
                                  if not ln.startswith("RELEASABLE_IDS ")))
    assert (report["dead_holder_count"], report["abandoned_count"], report["releasable_count"]) == (1, 0, 0)
    assert report["dead_holder_releasable"] == 1 and report["reap_minutes"] == 180.0
    assert report["dead_holders"][0]["goal_id"] == "g-115-817"


# ---- : the diary rung of condition 5 ----------------------------------------
#
# THE DEFECT. A holder that is not a worker Body (the owner seat: an assistant session on a
# box where its agent's loop does not run) writes no body heartbeat, so its carrier reads
# stale however busy it is, and this lane released its claims. Its diary rows now reach
# world/body-diaries/<agent>/<sid>.jsonl, which stranded-claim-sweep already reads, and the
# lane reads the same rows through the sweep's own probe. Each keep has its release beside it.

from _abandoned_claim import _holder_diary  # noqa: E402

_STALE = ("stale", {"carrier_age_minutes": 300.0, "carrier_host": "box-1",
                    "read_via": "authoritative"})


def _diary(hit, row_ts="2026-09-04T22:30:00", provenance="authoritative"):
    """A diary_reader that answers one way and records every (agent, sid, goal, since) asked."""
    calls = []

    def read(agent, sid, goal_id, since_iso):
        calls.append((agent, sid, goal_id, since_iso))
        return {"hit": hit, "row_ts": row_ts if hit else None, "provenance": provenance}

    read.calls = calls
    return read


def _raising_diary(exc):
    def read(agent, sid, goal_id, since_iso):
        raise exc

    return read


def test_a_diary_row_inside_the_window_keeps_a_claim_the_stale_carrier_would_release():
    goals, ts = [_held_goal("g-386-02")], _team_state(alpha={})
    carrier = _reader(*_STALE[:1], **_STALE[1])
    # The control: the stale carrier alone releases it (the 2026-11-29 shape).
    assert find_abandoned(goals, ts, NOW, carrier_reader=carrier)["releasable_count"] == 1

    diary = _diary(True)
    report = find_abandoned(goals, ts, NOW, carrier_reader=carrier, diary_reader=diary)
    row = report["abandoned"][0]
    assert report["abandoned_count"] == 1, "the row is still reported"
    assert (row["releasable"], report["releasable_count"]) == (False, 0)
    assert (report["diary_held"], report["carrier_held"]) == (1, 0)
    assert row["hold_reasons"] == [
        "holder session 2866bd0c is live: its diary carrier holds a row for g-386-02 at "
        "2026-09-04T22:30:00 (authoritative read), inside the 180m window"]
    assert row["holder_diary_carrier"]["hit"] is True
    # The bound: the claim is older than the window, so the read starts at now minus the
    # window and an older row keeps nothing (one row buys one window, never the claim's life).
    assert diary.calls == [("alpha", SID, "g-386-02", "2026-09-04T20:00:00")]


def test_no_diary_row_leaves_the_stale_carrier_verdict_standing():
    diary = _diary(False)
    report = find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW,
                            carrier_reader=_reader(*_STALE[:1], **_STALE[1]),
                            diary_reader=diary)
    row = report["abandoned"][0]
    assert (row["releasable"], row["hold_reasons"], report["diary_held"]) == (True, [], 0)
    assert row["holder_diary_carrier"]["hit"] is False and len(diary.calls) == 1


def test_the_diary_window_starts_at_the_later_of_the_claim_and_now_minus_the_window():
    """A row from before the claim is not evidence about this claim."""
    diary = _diary(False)
    _holder_diary(diary, _held_goal("g-1", age_minutes=30), "alpha", SID, NOW, 180)
    _holder_diary(diary, _held_goal("g-1", age_minutes=600), "alpha", SID, NOW, 180)
    assert [c[3] for c in diary.calls] == ["2026-09-04T22:30:00", "2026-09-04T20:00:00"]


def test_the_diary_is_not_read_when_the_carrier_or_conditions_1_4_decide():
    diary = _diary(True)
    for carrier in (_reader("fresh-correct", carrier_age_minutes=5.0, read_via="authoritative"),
                    _reader("unreadable")):
        find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW,
                       carrier_reader=carrier, diary_reader=diary)
    held_ts = _team_state(alpha={"in_flight_bodies": {SID: {"goal_id": "g-1"}}})
    find_abandoned([_held_goal("g-1")], held_ts, NOW,
                   carrier_reader=_reader(*_STALE[:1], **_STALE[1]), diary_reader=diary)
    find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW, authoritative=False,
                   carrier_reader=_reader(*_STALE[:1], **_STALE[1]), diary_reader=diary)
    find_abandoned([_held_goal("g-1", sid=None)], _team_state(alpha={}), NOW,
                   carrier_reader=_reader(*_STALE[:1], **_STALE[1]), diary_reader=diary)
    assert diary.calls == []


@pytest.mark.parametrize("diary", [
    _raising_diary(RuntimeError("store down")),
    _raising_diary(SystemExit(1)),
    (lambda agent, sid, goal_id, since_iso: None),
    (lambda agent, sid, goal_id, since_iso: {"hit": "yes"}),
], ids=["raises", "system-exit", "not-a-dict", "truthy-not-true"])
def test_a_diary_read_that_fails_finds_nothing_and_the_carrier_decides(diary):
    row = find_abandoned([_held_goal("g-1")], _team_state(alpha={}), NOW,
                         carrier_reader=_reader(*_STALE[:1], **_STALE[1]),
                         diary_reader=diary)["abandoned"][0]
    assert row["releasable"] is True and row["holder_diary_carrier"]["hit"] is False


def test_a_dead_holder_whose_diary_carrier_has_a_row_is_alive_and_not_reported():
    goals, ts = [_held_goal("g-386-06", age_minutes=600)], _row_ts("g-386-06")
    carrier = _reader(*_DEAD[:1], **_DEAD[1])
    # The control: without the rung the stale carrier reports it, releasable on an
    # authoritative read (the seat's , its own row naming the goal, 2026-11-29).
    control = find_dead_holders(goals, ts, NOW, carrier_reader=carrier, authoritative=True)
    assert (control["dead_holder_count"], control["dead_holder_releasable"]) == (1, 1)

    diary = _diary(True)
    report = find_dead_holders(goals, ts, NOW, carrier_reader=carrier, authoritative=True,
                               diary_reader=diary)
    assert (report["dead_holder_count"], report["dead_holder_examined"],
            report["dead_holder_unread"], report["dead_holder_diary_live"]) == (0, 1, 0, 1)
    assert diary.calls == [("alpha", SID, "g-386-06", "2026-09-04T20:00:00")]

    missed = find_dead_holders(goals, ts, NOW, carrier_reader=carrier, authoritative=True,
                               diary_reader=_diary(False))
    assert (missed["dead_holder_count"], missed["dead_holder_releasable"],
            missed["dead_holder_diary_live"]) == (1, 1, 0)
    assert missed["dead_holders"][0]["holder_diary_carrier"]["hit"] is False


def test_the_dead_holder_diary_is_not_read_for_a_live_or_unjudgeable_carrier():
    diary = _diary(True)
    for carrier in (_reader("fresh-correct", carrier_age_minutes=5.0, read_via="authoritative"),
                    _reader("unreadable")):
        find_dead_holders([_held_goal("g-1")], _row_ts(), NOW, carrier_reader=carrier,
                          diary_reader=diary)
    assert diary.calls == []


def test_the_cli_holds_a_row_its_diary_carrier_keeps_and_says_why(tmp_path, monkeypatch, capsys):
    goals = [_held_goal("g-seat"), _held_goal("g-dead", sid="dead-sid-0000")]

    def diary(agent, sid, goal_id, since_iso):
        hit = sid == SID
        return {"hit": hit, "row_ts": "2026-11-29T14:58:06" if hit else None,
                "provenance": "authoritative"}

    lines = _run_cli(tmp_path, monkeypatch, capsys, goals, lambda a, s: _STALE,
                     diary=diary).splitlines()
    assert "releasable=1 carrier_held=0 diary_held=1" in lines[0]
    assert "dead_holder_diary_live=0" in lines[0]
    seat = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith("hold") and "g-seat" in ln)
    assert ("its diary carrier holds a row for g-seat at 2026-11-29T14:58:06 "
            "(authoritative read), inside the 180m window") in lines[seat + 1]
    assert [ln for ln in lines if ln.startswith("RELEASABLE_IDS")] == ["RELEASABLE_IDS g-dead"]


def test_the_production_diary_reader_is_the_sweeps_probe_and_honours_its_bounds(
        tmp_path, monkeypatch):
    """Through a real carrier file: the reader the CLI builds is stranded-claim-sweep's
    `_holder_carrier_diary_probe`, so a row keeps a claim in this lane exactly when it
    keeps it in the sweep. A row from before the window, another goal's row and the
    claim-time breadcrumb keep nothing (rb-9759)."""
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path / "world")
    reader = cli._diary_reader()
    assert reader.__name__ == "_holder_carrier_diary_probe"
    now = datetime.now()
    carrier = tmp_path / "world" / "body-diaries" / "alpha" / f"{SID}.jsonl"
    carrier.parent.mkdir(parents=True)

    def row(minutes_ago, content="seat still on g-1", goal="g-1"):
        ts = (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")
        return json.dumps({"entry_type": "observation", "goal_id": goal, "timestamp": ts,
                           "content": content})

    goal = _held_goal("g-1")
    goal["claimed_at"] = (now - timedelta(minutes=600)).isoformat(timespec="seconds")
    cases = [  # (carrier rows, releasable)
        ([row(30)], False),
        ([row(240)], True),
        ([row(30, content="claim-time liveness breadcrumb for g-1")], True),
        ([row(30, goal="g-other")], True),
        ([], True),
    ]
    for rows, releasable in cases:
        carrier.write_text("".join(r + "\n" for r in rows), encoding="utf-8")
        report = find_abandoned([goal], _team_state(alpha={}), now,
                                carrier_reader=_reader(*_STALE[:1], **_STALE[1]),
                                diary_reader=reader)
        assert report["abandoned"][0]["releasable"] is releasable, rows
