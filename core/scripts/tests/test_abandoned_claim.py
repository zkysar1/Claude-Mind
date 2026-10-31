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
    """`--reason-kind` TYPES a reason, it does not replace one."""
    src = WRAPPER.read_text(encoding="utf-8")
    calls = [
        m for m in re.finditer(r"aspirations-release\.sh.*?(?=\n\s*(?:then|2>&1|\)))",
                               src, re.S)
    ]
    assert calls, "no aspirations-release.sh invocation found in the wrapper"
    for m in calls:
        call = m.group(0)
        if "--reason-kind" in call:
            assert re.search(r"--reason\s+[\"']", call), (
                "the wrapper passes --reason-kind with no --reason; "
                "aspirations-release.sh refuses that shape and every release fails"
            )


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


def _run_cli(tmp_path, monkeypatch, capsys, goals, reader, *extra):
    goals_file, ts_file = tmp_path / "goals.json", tmp_path / "ts.json"
    goals_file.write_text(json.dumps(goals), encoding="utf-8")
    ts_file.write_text(json.dumps(_team_state(alpha={})), encoding="utf-8")
    monkeypatch.setattr(cli, "_carrier_reader", lambda: reader)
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
    """The wrapper is the lane's only releaser; what it prints and what it writes
    into the released goal's notes is what a reader finds afterwards."""
    src = WRAPPER.read_text(encoding="utf-8")
    assert "nothing met all five keep-safe conditions" in src
    assert "nothing met all four" not in src
    assert "body-heartbeat carrier does not read live" in src
