"""abandoned-claim-check --apply: the lane releases what it marks RELEASABLE, from
any agent's loop (claim take-back change 2, 2026-11-17).

Two kinds of row release. (i) An abandoned claim that meets the five keep-safe
conditions. (ii) A dead holder: its own in_flight_bodies row still names the goal,
and its own body-heartbeat carrier is stale in the store of record past the row
reaper's bound. A (ii) release also removes that row, or the goal stays hidden from
every partner. Each release re-reads the goal first and goes ahead only while the
claim is the one the scan saw (compare-and-set). Only a release that found the claim
posts the announcement, and only for a world goal.

Every behaviour below has its opposite beside it, so a rule that always fires, or
never does, goes red. Rationale: core/config/rationale/claim-hold-evidence.md.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from test_abandoned_claim import (  # noqa: E402  (the harness is shared)
    NOW, SID, _DEAD, _ApplyRt, _cli_dead_holder_goal, _held_goal, _raising, _reader,
    _row_ts, _run_cli, _team_state, cli,
)
from _abandoned_claim import find_abandoned, find_dead_holders  # noqa: E402

NOTHING = ("[abandoned-claim] --apply: nothing met all five keep-safe conditions, "
           "and no dead holder met the release rule")
NONE_DONE = {"released": 0, "skipped": 0, "lost": 0, "failed": 0}
DEAD_GID, ABANDONED_GID = "g-115-817", "g-369-08"
KINDS = ["abandoned", "dead-holder"]


def _make(kind, verdict="stale", *, age=223.0, via="authoritative", writer=None,
          authoritative=True, reader=None):
    """One claim of `kind` scanned the way the CLI scans it: (goal, report).

    abandoned: no in-flight row names the claim. dead-holder: the holder's own
    in_flight_bodies row names it. The carrier answers `verdict` unless a
    `reader` is given."""
    if kind == "dead-holder":
        goal, ts = _held_goal(DEAD_GID, age_minutes=600), _row_ts(DEAD_GID)
    else:
        goal, ts = _held_goal(ABANDONED_GID, age_minutes=600), _team_state(alpha={})
    if reader is None:
        evidence = {"carrier_age_minutes": age, "carrier_host": "box-1", "read_via": via}
        if writer:
            evidence["carrier_sid"] = writer
        reader = _reader(verdict, **evidence)
    report = find_abandoned([goal], ts, NOW, authoritative=authoritative,
                            carrier_reader=reader)
    report.update(find_dead_holders([goal], ts, NOW, carrier_reader=reader,
                                    authoritative=authoritative))
    return goal, report


def _shard(row_goal=DEAD_GID, prov="authoritative"):
    """read_shard stand-in: the holder's shard as the clear's re-read sees it."""
    calls = []

    def read(agent):
        calls.append(agent)
        bodies = {} if row_goal is None else {SID: {"goal_id": row_goal}}
        return {"in_flight_bodies": bodies}, prov

    read.calls = calls
    return read


def _apply(report, rt, read_shard=None, *, caller="bravo", caller_sid="b0b0b0-caller"):
    said = []
    out = cli.apply_releases(report, rt=rt, read_shard=read_shard or _shard(),
                             caller=caller, caller_sid=caller_sid, say=said.append)
    return out, said


# ---- (ii) a dead holder: released, and its row removed ---------------------------

def test_a_dead_holder_whose_row_names_the_goal_is_released_and_its_row_cleared():
    goal, report = _make("dead-holder")
    # The control: the first class cannot see this claim, because the row accounts for it.
    assert (report["abandoned_count"], report["dead_holder_releasable"]) == (0, 1)
    rt, shard = _ApplyRt([goal]), _shard()
    out, said = _apply(report, rt, shard)

    assert out == {**NONE_DONE, "released": 1}
    # Re-read, release, clear the row, announce: in that order and nothing else.
    assert [c["path"] for c in rt.calls] == [
        "/v1/aspirations/query", "/v1/aspirations/release",
        "/v1/team-state/clear-body-row", "/v1/board/post"]
    release = rt.paths("/v1/aspirations/release")[0]["query"]
    assert (release["id"], release["source"], release["reason_kind"], release["sid"]) == (
        DEAD_GID, "world", "progress", "b0b0b0-caller")
    assert "dead holder" in release["reason"] and "223m stale (>= 180m)" in release["reason"]
    assert rt.paths("/v1/team-state/clear-body-row")[0]["query"] == {"agent": "alpha", "sid": SID}
    assert shard.calls == ["alpha"]
    assert "claimed_by" not in rt.goals[DEAD_GID] and rt.goals[DEAD_GID]["status"] == "pending"
    assert any(s.startswith(f"[abandoned-claim] released {DEAD_GID}") and "guard-3604" in s
               for s in said)


@pytest.mark.parametrize("kind", KINDS)
def test_a_live_carrier_keeps_the_claim_and_a_stale_one_does_not(kind):
    for verdict, released in (("fresh-correct", 0), ("stale", 1)):
        goal, report = _make(kind, verdict)
        rt = _ApplyRt([goal])
        out, said = _apply(report, rt)
        assert out["released"] == released, verdict
        assert len(rt.paths("/v1/aspirations/release")) == released, verdict
        assert len(rt.paths("/v1/board/post")) == released, verdict
        if not released:
            assert rt.calls == [] and said == [NOTHING]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("verdict,via,reader", [
    ("stale", "authoritative", None),               # the positive control
    ("stale", "fallback-local", None),              # guard-980: the mirror lags
    ("stale", "systemexit", None),
    ("unreadable", "authoritative", None),
    ("a-verdict-nobody-defined", "authoritative", None),
    (None, None, _raising(RuntimeError("store down"))),
], ids=["store-of-record", "mirror", "systemexit", "unreadable", "unknown", "raises"])
def test_a_mirror_read_or_an_unreadable_carrier_releases_nothing(kind, verdict, via, reader):
    goal, report = _make(kind, verdict, via=via, reader=reader)
    rt = _ApplyRt([goal])
    out, said = _apply(report, rt)
    if verdict == "stale" and via == "authoritative":
        assert out["released"] == 1
        return
    assert out == NONE_DONE and rt.calls == [] and said == [NOTHING]


@pytest.mark.parametrize("kind", KINDS)
def test_a_team_state_read_that_was_not_authoritative_releases_nothing(kind):
    for authoritative, released in ((False, 0), (True, 1)):
        goal, report = _make(kind, authoritative=authoritative)
        rt = _ApplyRt([goal])
        assert _apply(report, rt)[0]["released"] == released, authoritative


def test_a_reducer_row_naming_the_goal_releases_nothing():
    """A reducer claim carries no Body carrier: it would read `absent` and look dead."""
    goal = _held_goal(DEAD_GID, age_minutes=600)
    reducer = _team_state(alpha={"in_flight": {"goal_id": DEAD_GID},
                                 "in_flight_bodies": {SID: {"goal_id": DEAD_GID}}})
    reader = _reader(*_DEAD[:1], **_DEAD[1])
    report = find_abandoned([goal], reducer, NOW, carrier_reader=reader)
    report.update(find_dead_holders([goal], reducer, NOW, carrier_reader=reader,
                                    authoritative=True))
    rt = _ApplyRt([goal])
    assert _apply(report, rt)[0] == NONE_DONE and rt.calls == []
    # The control: the same claim without the reducer row is released.
    goal, report = _make("dead-holder")
    assert _apply(report, _ApplyRt([goal]))[0]["released"] == 1


# ---- the dead-holder release rule ------------------------------------------------

@pytest.mark.parametrize("verdict,age,via,writer,authoritative,why", [
    ("stale", 223.0, "authoritative", None, True, None),
    ("stale", 180.0, "authoritative", None, True, None),  # the bound itself releases
    ("stale", 179.9, "authoritative", None, True, "under the 180m row-reap bound"),
    ("stale", None, "authoritative", None, True, "of unknown age"),
    ("stale", 223.0, "authoritative", "0ther-si", True, "not the holder (guard-358)"),
    ("stale", 223.0, None, None, True, "not the store of record"),
    ("stale", 223.0, "authoritative", None, False, "team-state read was NOT authoritative"),
    ("absent", None, None, None, True, "carrier 'absent' is report-only"),
    ("closed", 5.0, "authoritative", None, True, "carrier 'closed' is report-only"),
    ("fresh-wrong", 5.0, "authoritative", "0ther-si", True, "carrier 'fresh-wrong' is report-only"),
], ids=["stale-223", "stale-at-bound", "stale-under-bound", "stale-no-age", "foreign-writer",
        "no-read-via", "mirror-team-state", "absent", "closed", "fresh-wrong"])
def test_only_the_holders_own_stale_carrier_past_the_reap_bound_licenses_the_release(
        verdict, age, via, writer, authoritative, why):
    goal, report = _make("dead-holder", verdict, age=age, via=via, writer=writer,
                         authoritative=authoritative)
    # Every case is still REPORTED: the rule narrows the release, never the report.
    assert report["dead_holder_count"] == 1
    (row,) = report["dead_holders"]
    assert row["releasable"] is (why is None), row["hold_reasons"]
    assert report["dead_holder_releasable"] == (1 if why is None else 0)
    if why is not None:
        assert why in "; ".join(row["hold_reasons"])
    rt = _ApplyRt([goal])
    assert _apply(report, rt)[0]["released"] == (1 if why is None else 0)


def test_the_reap_bound_is_the_row_reapers_own_constant():
    from body_row_reaper import DEFAULT_REAP_STALE_MINUTES
    from _abandoned_claim import DEFAULT_REAP_MINUTES
    assert DEFAULT_REAP_MINUTES == DEFAULT_REAP_STALE_MINUTES
    assert _make("dead-holder")[1]["reap_minutes"] == float(DEFAULT_REAP_STALE_MINUTES)


# ---- compare-and-set: the claim must still be the one the scan saw ----------------

@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("change", [
    {},                                              # the positive control: unchanged
    {"claimed_by": "zeta"},
    {"claimed_by_sid": "9999-another-session"},
    {"claimed_at": "2026-09-04T22:59:00"},           # released and re-claimed since
    {"status": "completed"},
    {"status": "blocked"},
    "gone",                                          # the re-read finds no record
    "twice",                                         # ...or two
    "reread-fails",
], ids=["unchanged", "holder", "sid", "claimed-at", "completed", "blocked", "gone",
        "twice", "reread-fails"])
def test_a_claim_that_moved_after_the_scan_is_not_released(kind, change):
    goal, report = _make(kind)
    rt = _ApplyRt([goal])
    if change == "gone":
        rt.goals.clear()
    elif change == "twice":
        real = rt.rt_call
        rt.rt_call = lambda m, p, query=None, body=None, headers=None: (
            "[%s,%s]" % ((real(m, p, query, body),) * 2)
            if p == "/v1/aspirations/query" else real(m, p, query, body))
        rt.rt_call("GET", "/v1/aspirations/query", {"goal_field_value": goal["id"]})
        rt.calls.clear()
    elif change == "reread-fails":
        rt.fail["/v1/aspirations/query"] = RuntimeError("daemon not reachable")
    else:
        rt.goals[goal["id"]].update(change)
    out, said = _apply(report, rt)
    if change == {}:
        assert out["released"] == 1
        return
    assert out == {**NONE_DONE, "skipped": 1}
    assert [c["path"] for c in rt.calls] == ["/v1/aspirations/query"]
    assert any(s.startswith(f"[abandoned-claim] NOT released {goal['id']}")
               and s.endswith("(compare-and-set)") for s in said), said


# ---- only the release that lands announces ----------------------------------------

@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("response,lost", [
    (None, 0),                                                   # the control: it lands
    ({"ok": True, "goal": "x", "had_claim": False, "warnings": []}, 1),
    ({"ok": True, "goal": "x", "had_claim": True, "released": False}, 1),  # worker skip
], ids=["lands", "no-claim-left", "release-refused"])
def test_the_cas_loser_neither_posts_nor_clears_the_row(kind, response, lost):
    goal, report = _make(kind)
    rt = _ApplyRt([goal])
    rt.release_response = response
    out, said = _apply(report, rt)
    assert (out["lost"], out["released"]) == (lost, 1 - lost)
    assert len(rt.paths("/v1/board/post")) == 1 - lost
    assert len(rt.paths("/v1/team-state/clear-body-row")) == (
        1 - lost if kind == "dead-holder" else 0)
    assert any("another release landed first" in s for s in said) is bool(lost)


def test_a_release_that_errors_leaves_the_claim_and_announces_nothing():
    goal, report = _make("dead-holder")
    rt = _ApplyRt([goal])
    rt.fail["/v1/aspirations/release"] = RuntimeError("HTTP 500 write_failed")
    out, said = _apply(report, rt)
    assert out == {**NONE_DONE, "failed": 1}
    assert rt.paths("/v1/board/post") == [] and rt.paths("/v1/team-state/clear-body-row") == []
    assert rt.goals[DEAD_GID]["claimed_by"] == "alpha"
    assert any(f"release FAILED for {DEAD_GID}" in s and "HTTP 500" in s for s in said)


def test_an_announcement_that_fails_is_said_and_the_release_stands():
    goal, report = _make("abandoned")
    rt = _ApplyRt([goal])
    rt.fail["/v1/board/post"] = RuntimeError("board down")
    out, said = _apply(report, rt)
    assert out["released"] == 1 and "claimed_by" not in rt.goals[ABANDONED_GID]
    assert any(s.startswith(f"[abandoned-claim] ANNOUNCE-FAILED {ABANDONED_GID}") for s in said)


@pytest.mark.parametrize("kind", KINDS)
def test_a_private_goal_is_released_into_its_own_queue_without_an_announcement(kind):
    for source, posts in (("alpha", 0), ("world", 1)):
        goal, report = _make(kind)
        rt = _ApplyRt([goal], source=source)
        assert _apply(report, rt)[0]["released"] == 1
        assert rt.paths("/v1/aspirations/release")[0]["query"]["source"] == source
        assert len(rt.paths("/v1/board/post")) == posts, source


@pytest.mark.parametrize("kind,gid,row_line", [
    ("dead-holder", DEAD_GID, "Its in_flight_bodies row still named the goal."),
    ("abandoned", ABANDONED_GID, "No in-flight row of either shape named the goal."),
])
def test_the_announcement_names_the_holder_its_session_the_carrier_age_and_reclaim(
        kind, gid, row_line):
    goal, report = _make(kind)
    rt = _ApplyRt([goal])
    _apply(report, rt, caller="bravo")
    (post,) = rt.paths("/v1/board/post")
    assert post["query"] == {"channel": "coordination", "type": "release",
                             "author": "bravo", "tags": f"{gid},alpha"}
    body = post["body"]
    assert body.startswith(f"RELEASING {gid} -- returned to the world queue as pending "
                           "by the abandoned-claim lane (precheck 0.5b.23) running as bravo.")
    assert "Holder: alpha session 2866bd, claim 600m old;" in body
    assert "its body-heartbeat carrier read stale, 223m old, from the store of record." in body
    assert row_line in body
    assert body.endswith("re-claim before resuming.")


# ---- the row clear: only on an authoritative re-read that still names the goal -----

@pytest.mark.parametrize("shard,removed,fail,cleared,note", [
    (_shard(), True, None, 1, "This lane removed it"),
    (_shard(prov="local-mirror"), True, None, 0, "came from local-mirror"),
    (_shard(prov="none"), True, None, 0, "came from none"),
    (_shard(row_goal="g-other"), True, None, 0, "already gone or moved"),
    (_shard(row_goal=None), True, None, 0, "already gone or moved"),
    (_shard(), False, None, 1, "found nothing to remove"),
    (_shard(), True, RuntimeError("HTTP 500"), 1, "Removing the row FAILED"),
], ids=["authoritative", "mirror", "none", "moved", "gone", "nothing-removed", "clear-fails"])
def test_the_dead_row_is_cleared_only_on_an_authoritative_reread_that_still_names_it(
        shard, removed, fail, cleared, note):
    goal, report = _make("dead-holder")
    rt = _ApplyRt([goal])
    rt.row_removed = removed
    if fail is not None:
        rt.fail["/v1/team-state/clear-body-row"] = fail
    out, said = _apply(report, rt, shard)
    assert out["released"] == 1  # the release stands either way
    assert len(rt.paths("/v1/team-state/clear-body-row")) == cleared
    assert note in rt.paths("/v1/board/post")[0]["body"]
    assert any(note in s for s in said)


# ---- one list, one action: both kinds in one run -----------------------------------

def test_both_kinds_release_in_one_run_and_the_marker_names_exactly_that_set(capsys):
    abandoned = _held_goal(ABANDONED_GID, sid="1111-other-session", age_minutes=600)
    dead = _held_goal(DEAD_GID, age_minutes=600)
    young = _held_goal("g-young", sid="3333-young-session", age_minutes=10)
    goals, ts = [abandoned, dead, young], _row_ts(DEAD_GID)
    reader = _reader(*_DEAD[:1], **_DEAD[1])
    report = find_abandoned(goals, ts, NOW, carrier_reader=reader)
    report.update(find_dead_holders(goals, ts, NOW, carrier_reader=reader, authoritative=True))
    cli._emit_releasable(report)
    marker = capsys.readouterr().out.split()
    rt = _ApplyRt(goals)
    out, _said = _apply(report, rt)
    released = [c["query"]["id"] for c in rt.paths("/v1/aspirations/release")]
    assert marker[0] == "RELEASABLE_IDS" and sorted(marker[1:]) == sorted(released)
    assert sorted(released) == sorted([ABANDONED_GID, DEAD_GID]) and out["released"] == 2


def test_with_nothing_releasable_apply_says_so_and_calls_nothing():
    rt = _ApplyRt([])
    assert _apply({"abandoned": [], "dead_holders": []}, rt) == (NONE_DONE, [NOTHING])
    assert rt.calls == []


def test_the_callers_session_rides_the_release_only_when_it_has_one():
    for caller_sid, has_sid in ((None, False), ("b0b0b0-caller", True)):
        goal, report = _make("abandoned")
        rt = _ApplyRt([goal])
        _apply(report, rt, caller_sid=caller_sid)
        assert ("sid" in rt.paths("/v1/aspirations/release")[0]["query"]) is has_sid


# ---- the CLI acts only under --apply, in either output mode ------------------------

@pytest.mark.parametrize("extra,called,stream", [
    ((), False, None),
    (("--apply",), True, "out"),
    (("--json",), False, None),
    (("--json", "--apply"), True, "err"),   # stdout stays the JSON
], ids=["text", "text-apply", "json", "json-apply"])
def test_the_cli_releases_only_under_apply_and_keeps_json_stdout_clean(
        tmp_path, monkeypatch, capsys, extra, called, stream):
    seen = []
    monkeypatch.setattr(cli, "_apply", lambda report, say: seen.append((report, say)))
    _run_cli(tmp_path, monkeypatch, capsys, [_cli_dead_holder_goal()], lambda a, s: _DEAD,
             *extra, team_state=_row_ts(DEAD_GID))
    assert len(seen) == int(called)
    if not called:
        return
    report, say = seen[0]
    assert [r["goal_id"] for _kind, r in cli._releasable_rows(report)] == [DEAD_GID]
    say("probe-line")
    cap = capsys.readouterr()
    assert ("probe-line" in cap.out, "probe-line" in cap.err) == (stream == "out", stream == "err")
