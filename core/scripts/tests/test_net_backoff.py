"""test_net_backoff.py -- a time safety net may not re-offer a goal inside its backoff ().

The defect. A stored wait that opens on a TIME (a `--safety-after` inside a command_succeeds
probe, or an after_time that is nothing but a clock) re-offers its goal the moment the clock
passes, whether or not the real gate opened, and the selector's 12 h not-due hold does not
bound it: wait_anchors reads after_time.anchor and `--after`, NOT `--safety-after`, so any
wait anchored at or after the release LIFTS the hold. 109 goals were handed back not-due 3+
times; 42 held a `--safety-after` net; the median gap between hand-backs was 14.9 h.

gates/net_backoff.py is the pure lever: the ladder (24/48/96 h by not-due hand-back count
since the last progress entry), the net-time reader (safety-after flags + after_time
available_at), and evaluate_net_backoff's refusal decision. goal-precondition-set.py and the
daemon's whole-verification write wire the same module (pinned in test_goal_precondition_set.py
and the daemon tests); this file pins the module itself.

The other half (g-353-13847): a wait that names no end gets one from the same ladder (time_limit,
limit_new_waits), and a hold written in words alone ends on it (words_wait_ends_at). Who reads
those ends is pinned in test_wait_time_limit.py.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_net_backoff.py
"""

from __future__ import annotations

import copy
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (CORE_SCRIPTS, SCRIPT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from gates import net_backoff as NB  # noqa: E402

D = datetime  # shorthand


def _rel(*pairs) -> list:
    """release_negatives rows from (kind, iso-at) pairs, in order."""
    return [{"kind": k, "at": at} for k, at in pairs]


def _cmd(safety: str) -> dict:
    return {"type": "command_succeeds", "id": "pc-net", "command": "bash probe.sh --safety-after " + safety}


# --- the ladder ------------------------------------------------------------------------

def test_zero_handbacks_earns_the_floor():
    assert NB.required_net_hours([]) == 24.0
    assert NB.required_net_hours(None) == 24.0  # a malformed history reads as the floor, never an error


def test_one_and_two_handbacks_are_the_floor():
    assert NB.required_net_hours(_rel(("not-due", "2026-12-10T00:00:00"))) == 24.0
    assert NB.required_net_hours(_rel(("not-due", "2026-12-10T00:00:00"),
                                      ("not-due", "2026-12-11T00:00:00"))) == 24.0


def test_three_and_four_handbacks_double_the_net():
    three = [("not-due", "2026-12-1%dT00:00:00" % d) for d in (0, 1, 2)]
    assert NB.required_net_hours(_rel(*three)) == 48.0
    assert NB.required_net_hours(_rel(*(three + [("not-due", "2026-12-13T00:00:00")]))) == 48.0


def test_five_or_more_handbacks_quadruple_the_net():
    five = [("not-due", "2026-12-1%dT00:00:00" % d) for d in range(5)]
    assert NB.required_net_hours(_rel(*five)) == 96.0
    assert NB.required_net_hours(_rel(*(five + [("not-due", "2026-12-15T00:00:00"),
                                                ("not-due", "2026-12-16T00:00:00")]))) == 96.0


def test_a_progress_handback_resets_the_count():
    five = [("not-due", "2026-12-1%dT00:00:00" % d) for d in range(5)]
    assert NB.required_net_hours(_rel(*five, ("progress", "2026-12-15T12:00:00"),
                                      ("not-due", "2026-12-16T00:00:00"))) == 24.0
    # not-due rows BEFORE the progress entry never count, however many
    assert NB.required_net_hours(_rel(*five, ("progress", "2026-12-15T12:00:00"))) == 24.0


def test_undated_not_due_rows_are_skipped_never_counted():
    rows = _rel(("not-due", "2026-12-10T00:00:00"), ("not-due", "not-a-time"),
                ("not-due", None), ("not-due", "2026-12-12T00:00:00"))
    assert NB.required_net_hours(rows) == 24.0  # 2 dated rows, not 4


def test_only_kind_not_due_counts():
    rows = _rel(("role", "2026-12-10T00:00:00"), ("locus", "2026-12-11T00:00:00"),
                ("other", "2026-12-12T00:00:00"), ("not-due", "2026-12-13T00:00:00"))
    assert NB.required_net_hours(rows) == 24.0


# --- last_not_due_release_at ----------------------------------------------------------

def test_the_newest_dated_not_due_release_is_the_floor():
    rows = _rel(("not-due", "2026-12-10T00:00:00"), ("not-due", "2026-12-13T05:00:00"),
                ("not-due", "2026-12-11T00:00:00"))
    assert NB.last_not_due_release_at(rows) == D(2026, 12, 13, 5, 0, 0)


def test_a_release_before_the_progress_reset_is_not_the_floor():
    rows = _rel(("not-due", "2026-12-10T00:00:00"), ("progress", "2026-12-15T12:00:00"))
    assert NB.last_not_due_release_at(rows) is None


def test_no_not_due_rows_means_no_floor():
    assert NB.last_not_due_release_at(_rel(("progress", "2026-12-15T12:00:00"))) is None
    assert NB.last_not_due_release_at([]) is None


# --- net_times: what counts as a clock ------------------------------------------------

def test_safety_after_space_and_equals_forms():
    entry = {"type": "command_succeeds", "id": "w", "command": "probe.sh --safety-after 2026-12-14T08:00:00"}
    assert NB.net_times(entry) == [("safety_after", D(2026, 12, 14, 8, 0, 0))]
    entry2 = {"type": "command_succeeds", "id": "w", "command": "probe.sh --safety-after=2026-12-14T08:00:00"}
    assert NB.net_times(entry2) == [("safety_after", D(2026, 12, 14, 8, 0, 0))]


def test_every_safety_after_in_one_command_is_a_net():
    entry = {"type": "command_succeeds", "id": "w",
             "command": "probe.sh --after 2026-12-10T00:00:00 --safety-after 2026-12-14T08:00:00 "
                        "--safety-after 2026-12-15T09:00:00"}
    nets = NB.net_times(entry)
    assert [t for _, t in nets] == [D(2026, 12, 14, 8, 0, 0), D(2026, 12, 15, 9, 0, 0)]


def test_after_flag_alone_is_not_a_net():
    # --after is the event's own time ( reads it to LIFT the hold on purpose),
    # not the Body-chosen net; a command that carries only --after has nothing to bound.
    entry = {"type": "command_succeeds", "id": "w", "command": "check.sh --goal g-1 --after 2026-12-14T08:00:00"}
    assert NB.net_times(entry) == []


def test_after_time_available_at_is_the_net():
    entry = {"type": "after_time", "id": "w", "anchor": "2026-12-14T08:00:00", "delay_seconds": 3600}
    assert NB.net_times(entry) == [("available_at", D(2026, 12, 14, 9, 0, 0))]


def test_after_time_zero_delay_is_its_anchor():
    entry = {"type": "after_time", "id": "w", "anchor": "2026-12-14T08:00:00", "delay_seconds": 0}
    assert NB.net_times(entry) == [("available_at", D(2026, 12, 14, 8, 0, 0))]


def test_an_unevaluable_after_time_has_no_net():
    # anchor or delay missing/invalid: the writer's evaluation refuses the entry anyway;
    # the backoff gate invents nothing.
    assert NB.net_times({"type": "after_time", "id": "w", "delay_seconds": 60}) == []
    assert NB.net_times({"type": "after_time", "id": "w", "anchor": "2026-12-14T08:00:00"}) == []
    assert NB.net_times({"type": "after_time", "id": "w", "anchor": "2026-12-14T08:00:00",
                         "delay_seconds": -1}) == []


@pytest.mark.parametrize("delay", [float("inf"), float("nan"), 1e300, True, "3600", None])
def test_a_delay_that_is_no_length_of_time_is_no_clock(delay):
    assert NB.net_times({"type": "after_time", "id": "w", "anchor": "2026-12-14T08:00:00",
                         "delay_seconds": delay}) == []


@pytest.mark.parametrize("value, read", [
    ("2026-12-30T12:00", D(2026, 12, 30, 12)), (" 2026-12-30T12:00:00.5 ", D(2026, 12, 30, 12)),
    ("2026-12-30T12:00:00Z", D(2026, 12, 30, 12)), ("2026-12-30T12:00Z", D(2026, 12, 30, 12)),
    ("2026-12-30", D(2026, 12, 30)), ("0001-01-01T00:00:00", None), ("9999-12-31T23:59:59", None),
    ("2026-13-30", None), ("soon", None), ("", None), (1798632000, None), (None, None)])
def test_a_time_is_read_as_naive_utc_and_a_placeholder_as_none(value, read):
    """A year like 0001 or 9999 stands for "none" or "never": no sum may leave the calendar on it."""
    assert NB.parse_ts(value) == read


def test_a_non_dict_and_a_timeless_entry_have_no_nets():
    assert NB.net_times("not a dict") == []
    assert NB.net_times(None) == []
    assert NB.net_times({"type": "command_succeeds", "id": "w", "command": "bash probe.sh"}) == []
    assert NB.net_times({"type": "pr_merged", "id": "w"}) == []


# --- net_after_release: the net a wait stored with this release may carry () --

NOW = D(2026, 12, 20, 12, 0, 0)


def _handed_back(n: int) -> list:
    """n earlier not-due hand-backs, a day apart, the newest the day before NOW."""
    return _rel(*[("not-due", (NOW - timedelta(days=n - i)).isoformat()) for i in range(n)])


@pytest.mark.parametrize("earlier, hours", [(0, 25), (1, 25), (2, 49), (3, 49), (4, 97), (8, 97)])
def test_the_net_counts_this_release_and_leaves_an_hour(earlier, hours):
    assert NB.net_after_release(_handed_back(earlier), NOW) == NOW + timedelta(hours=hours)


@pytest.mark.parametrize("minutes", [0, 1, 59])
@pytest.mark.parametrize("earlier", range(9))
def test_the_writer_takes_that_net_once_the_release_has_landed(earlier, minutes):
    landed = _handed_back(earlier) + _rel(("not-due", (NOW + timedelta(minutes=minutes)).isoformat()))
    for net in (NB.net_after_release(_handed_back(earlier), NOW), NB.net_after_release(None, NOW)):
        verdict = NB.evaluate_net_backoff(_cmd(net.isoformat()), landed, goal_id="g-1")
        assert verdict["decision_path"] == "within-backoff" and verdict["refuse"] is False


def test_a_history_nobody_could_read_takes_the_longest_net():
    assert NB.net_after_release(None, NOW) == NOW + timedelta(hours=97)


def test_a_progress_entry_shortens_the_net_again():
    rows = _handed_back(6) + _rel(("progress", (NOW - timedelta(hours=1)).isoformat()))
    assert NB.net_after_release(rows, NOW) == NOW + timedelta(hours=25)


# --- evaluate_net_backoff -------------------------------------------------------------

RELEASED = "2026-12-10T12:00:00"
REL = _rel(("not-due", RELEASED))


def test_a_recurring_goal_is_exempt():
    verdict = NB.evaluate_net_backoff(_cmd("2026-12-10T13:00:00"), REL, recurring=True, goal_id="g-1")
    assert verdict["decision_path"] == "recurring-exempt"
    assert verdict["refuse"] is False


def test_a_wait_with_no_net_is_never_refused():
    verdict = NB.evaluate_net_backoff({"type": "pr_merged", "id": "w"}, REL, goal_id="g-1")
    assert verdict["decision_path"] == "no-net"
    assert verdict["refuse"] is False


def test_no_not_due_history_means_no_bound():
    verdict = NB.evaluate_net_backoff(_cmd("2026-12-10T13:00:00"), [], goal_id="g-1")
    assert verdict["decision_path"] == "no-history"
    assert verdict["refuse"] is False


def test_a_net_after_the_newest_release_plus_the_ladder_is_allowed():
    # 1 hand-back -> 24 h; released 12-10T12:00, net at 12-11T12:00 = exactly the minimum.
    verdict = NB.evaluate_net_backoff(_cmd("2026-12-11T12:00:00"), REL, goal_id="g-1")
    assert verdict["decision_path"] == "within-backoff"
    assert verdict["refuse"] is False
    assert verdict["minimum_net"] == "2026-12-11T12:00:00"


def test_a_net_inside_the_backoff_is_refused():
    # 1 hand-back -> 24 h minimum; a net 13 h after the release is inside it.
    verdict = NB.evaluate_net_backoff(_cmd("2026-12-11T01:00:00"), REL, goal_id="g-1")
    assert verdict["refuse"] is True
    assert verdict["decision_path"] == "inside-backoff"
    assert verdict["required_hours"] == 24.0
    assert verdict["count"] == 1
    assert verdict["minimum_net"] == "2026-12-11T12:00:00"


def test_the_refusal_names_the_entry_the_minimum_and_the_override():
    verdict = NB.evaluate_net_backoff(_cmd("2026-12-11T01:00:00"), REL, goal_id="g-1")
    msg = verdict["message"]
    assert "net_backoff" in msg
    assert "g-1" in msg
    assert "pc-net" in msg
    assert "2026-12-11T12:00:00" in msg  # the minimum
    assert "--override-net-backoff" in msg
    assert "safety_after" in msg


def test_the_ladder_bites_harder_with_more_handbacks():
    rel = _rel(*[("not-due", "2026-12-1%dT00:00:00" % d) for d in range(5)])
    # 5 hand-backs -> 96 h; newest release 12-14T00:00, minimum 12-18T00:00.
    verdict = NB.evaluate_net_backoff(_cmd("2026-12-15T00:00:00"), rel, goal_id="g-1")
    assert verdict["refuse"] is True
    assert verdict["required_hours"] == 96.0
    assert verdict["minimum_net"] == "2026-12-18T00:00:00"


def test_an_after_time_net_is_refused_like_a_safety_after():
    entry = {"type": "after_time", "id": "pc-clock", "anchor": "2026-12-10T13:00:00", "delay_seconds": 0}
    verdict = NB.evaluate_net_backoff(entry, REL, goal_id="g-1")
    assert verdict["refuse"] is True
    assert verdict["earliest_net_label"] == "available_at"


def test_the_earliest_of_several_nets_decides():
    entry = {"type": "command_succeeds", "id": "w",
             "command": "probe.sh --safety-after 2026-12-15T00:00:00 --safety-after 2026-12-11T01:00:00"}
    verdict = NB.evaluate_net_backoff(entry, REL, goal_id="g-1")
    assert verdict["refuse"] is True
    assert verdict["earliest_net"] == "2026-12-11T01:00:00"


def test_every_branch_sets_a_decision_path():
    # guard-502: no result may come back without telling which branch decided it.
    paths = set()
    for verdict in (
        NB.evaluate_net_backoff(_cmd("2026-12-11T01:00:00"), REL, recurring=True),
        NB.evaluate_net_backoff({"type": "pr_merged", "id": "w"}, REL),
        NB.evaluate_net_backoff(_cmd("2026-12-11T01:00:00"), []),
        NB.evaluate_net_backoff(_cmd("2026-12-11T12:00:00"), REL),
        NB.evaluate_net_backoff(_cmd("2026-12-11T01:00:00"), REL),
    ):
        assert "decision_path" in verdict and verdict["decision_path"]
        paths.add(verdict["decision_path"])
    assert paths == {"recurring-exempt", "no-net", "no-history", "within-backoff", "inside-backoff"}


def test_a_row_with_no_kind_counts_as_nothing():
    rows = [{"at": "2026-12-10T12:00:00"}]  # no kind: not a not-due row
    verdict = NB.evaluate_net_backoff(_cmd("2026-12-11T01:00:00"), rows, goal_id="g-1")
    assert verdict["decision_path"] == "no-history"


def test_kind_matching_is_case_insensitive_like_the_release_readers():
    rows = [{"kind": "NOT-DUE", "at": "2026-12-10T12:00:00"}]
    assert NB.last_not_due_release_at(rows) == D(2026, 12, 10, 12, 0, 0)
    assert NB.required_net_hours(rows) == 24.0

# --- the other half: a wait with no end of its own gets one () ------------------

EVENT = {"type": "pr_merged", "id": "pc-pr", "repo": "example-owner/example-repo", "pr": 7}
PROBE = {"type": "command_succeeds", "id": "pc-probe", "command": "bash core/scripts/probe.sh --pattern DONE"}
GOAL = {"type": "goal_completed_after", "id": "pc-goal", "goal_id": "g-2", "after_ref": "iso:2026-12-20T00:00:00"}


@pytest.mark.parametrize("wait", [EVENT, PROBE, GOAL, {"type": "file_check", "id": "w", "path": "x"},
                                  {"type": "a type nobody knows", "id": "w"}],
                         ids=["pr", "command", "another-goal", "file", "unknown-type"])
@pytest.mark.parametrize("earlier, hours", [(0, 25), (2, 49), (4, 97)])
def test_a_wait_on_an_event_gets_its_limit_from_the_ladder(wait, earlier, hours):
    assert NB.time_limit(wait, _handed_back(earlier), NOW) == (NOW + timedelta(hours=hours)).isoformat()


@pytest.mark.parametrize("wait", [
    _cmd("2026-12-30T00:00:00"),
    {"type": "after_time", "id": "w", "anchor": "2026-12-30T00:00:00", "delay_seconds": 0},
    dict(PROBE, box_local=True),
    {"type": "host_is", "id": "w", "host": "box-a"},
    dict(PROBE, command="bash core/scripts/platform-check.sh linux"),
    dict(PROBE, command="bash core/scripts/curriculum-contract-check.sh --action allow_forge_skill"),
    dict(PROBE, selector_skip=True),
    {"type": "not_machine_checkable", "id": "w"},
    dict(EVENT, no_limit="production is on hold, its owner ends it"),
    {"id": "no-type"}, "read the runbook first", None,
], ids=["safety-after", "after-time", "box-pin", "host-pin", "platform-pin", "agent-pin",
        "selector-skip", "a-note", "a-guard", "no-type", "words", "none"])
def test_a_wait_with_an_end_or_on_no_event_gets_none(wait):
    assert NB.time_limit(wait, _handed_back(2), NOW) is None


#: One step of the ladder after NOW for a goal nobody handed back yet.
LIMIT = (NOW + timedelta(hours=25)).isoformat()


def test_a_limit_is_written_in_whole_seconds():
    assert NB.time_limit(EVENT, [], NOW.replace(microsecond=7)) == LIMIT


@pytest.mark.parametrize("why", ["", "   ", None, True, 1])
def test_a_guard_has_to_say_in_words_why_it_stays_shut(why):
    assert NB.time_limit(dict(EVENT, no_limit=why), [], NOW) == LIMIT


@pytest.mark.parametrize("given, limit", [
    ("2026-12-30T00:00:00", "2026-12-30T00:00:00"), ("2999-01-01", "2999-01-01"),
    (NOW.isoformat(), LIMIT), ("2026-12-01T00:00:00", LIMIT), ("soon", LIMIT), ("9999-12-31T00:00:00", LIMIT)],
    ids=["ahead", "far-ahead", "now", "past", "no-time", "never"])
def test_a_limit_the_wait_names_itself_stands_while_it_is_ahead(given, limit):
    assert NB.time_limit(dict(EVENT, net_at=given), [], NOW) == limit


# Every way the stored commands spelled a moment on 2026-12-26. 1798632000 is 2026-12-30T12:00:00 UTC.
NOON = D(2026, 12, 30, 12)


@pytest.mark.parametrize("command, moment", [
    ("bash core/scripts/probe.sh || test $(date -u +%s) -ge 1798632000", NOON),
    ("bash core/scripts/probe.sh && test $(date -u +%s) -ge 1798632000", NOON),
    ("bash core/scripts/probe.sh || [ \"$(date -u +%Y-%m-%dT%H:%M:%S)\" '>' \"2026-12-30T12:00:00\" ]", NOON),
    ("bash core/scripts/probe.sh || [[ $( date -u +%FT%RZ) > 2026-12-30T12:00Z ]]", NOON),
    ("bash core/scripts/probe.sh || test $(date -u +%s) -ge $(date -u -d '2026-12-30 12:00' +%s)", NOON),
    ("bash core/scripts/probe.sh || test $(date -u +%Y%m%d%H%M) -ge 202612301200", NOON),
    ("bash core/scripts/probe.sh || test $(date -u +%Y%m%d%H%M%S) -ge 20261230120000", NOON),
    ("bash core/scripts/probe.sh || test $(date -u +%Y%m%dT%H%M%S) '>' 20261230T120000", NOON),
    ("bash core/scripts/probe.sh || test $(date -u +%Y%m%d%H) -ge 2026123012", NOON),
    ("bash core/scripts/probe.sh || test $(date -u +%Y%m%d) -ge 20261230", D(2026, 12, 30)),
    ("bash core/scripts/probe.sh --net 2026-12-30T12:00:00", NOON),
    ("bash core/scripts/probe.sh --net=202612301200", NOON),
    ("bash core/scripts/probe.sh --net 2026-12-30", D(2026, 12, 30)),
    ("REPLY_NET=2026-12-30T12:00:00 bash core/scripts/probe.sh", NOON),
], ids=["epoch", "epoch-and", "iso", "iso-minute-z", "date-d", "12-digits", "14-digits", "compact-t", "10-digits",
        "8-digits", "probe-net", "probe-net-digits", "probe-net-day", "net-variable"])
def test_a_moment_in_a_command_is_no_end_so_the_limit_comes_one_step_after_it(command, moment):
    """It may be one of two conditions that both have to hold: `probe && the clock` opens never when the probe
    stays red. So a command that names a moment gets a limit like any other, counted from that moment."""
    assert NB.clock_moments(command) == [moment]
    assert NB.time_limit(dict(PROBE, command=command), [], NOW) == (moment + timedelta(hours=25)).isoformat()


@pytest.mark.parametrize("command, moments", [
    ("bash core/scripts/check.sh --after 2026-12-30T12:00:00 --since 20261230", []),
    ("bash core/scripts/probe.sh --net host --since $(date -d yesterday +%F)", []),
    ("bash core/scripts/probe.sh --net 20261399 --id x20261230 --run 2026-12-30-b", []),
    ("bash core/scripts/probe.sh --net 9999-12-31", []), (None, []), (7, []),
    ("bash core/scripts/probe.sh --net 8999-12-31", [D(8999, 12, 31)]),
    ("test $(date -u +%s) -ge 1700000000", [D(2023, 11, 14, 22, 13, 20)]),
], ids=["reads-no-clock", "names-none", "no-moments", "a-year-that-means-never", "none", "a-number",
        "one-step-short-of-never", "long-past"])
def test_nothing_else_in_a_command_moves_the_limit(command, moments):
    assert NB.clock_moments(command) == moments
    assert NB.time_limit(dict(PROBE, command=command), [], NOW) == LIMIT


def test_the_latest_moment_of_a_command_counts():
    command = "bash core/scripts/probe.sh --net 2026-12-22T00:00:00 || test $(date -u +%s) -ge 1798632000"
    assert NB.time_limit(dict(PROBE, command=command), [], NOW) == (NOON + timedelta(hours=25)).isoformat()


def test_the_event_alone_is_the_wait_without_its_limit():
    wait = dict(PROBE, net_at="2026-12-30T00:00:00", stored_at="2026-12-20T00:00:00")
    assert NB.event_only(wait) == dict(PROBE, stored_at="2026-12-20T00:00:00")
    assert wait["net_at"] == "2026-12-30T00:00:00", "a copy: the record keeps its limit"


@pytest.mark.parametrize("wait, held", [
    (dict(PROBE), True),
    (dict(PROBE, net_at=LIMIT), True),                                  # given back without the limit it has
    (dict(PROBE, net_at="2027-01-01T00:00:00"), True),                  # or an old wait that gets one
    (dict(PROBE, stored_at="2026-12-20T00:00:00", unmet_at_store=True, held_since="2026-12-19T00:00:00",
          confirmed_at="2026-12-20T00:00:00", carried_at="2026-12-20T00:00:00"), True),
    (dict(PROBE, command=PROBE["command"] + " --more"), False),
    (dict(PROBE, id="pc-other"), False),
])
def test_the_marks_of_its_writer_make_no_wait_a_new_one(wait, held):
    assert NB.holds_already([None, "words", dict(PROBE, net_at=LIMIT, stored_at="2026-12-18T00:00:00")], wait) is held
    assert NB.holds_already([dict(PROBE)], wait) is held
    assert NB.holds_already([], wait) is False


def test_a_recurring_goals_wait_gets_no_limit():
    assert NB.time_limit(EVENT, _handed_back(2), NOW, recurring=True) is None


@pytest.mark.parametrize("earlier", range(7))
def test_a_limit_from_the_ladder_is_never_inside_the_backoff(earlier):
    rows = _handed_back(earlier)
    wait = dict(EVENT, net_at=NB.time_limit(EVENT, rows, NOW))
    assert [label for label, _ in NB.net_times(wait)] == ["net_at"]
    assert NB.evaluate_net_backoff(wait, rows, goal_id="g-1")["refuse"] is False


def test_a_limit_somebody_chose_inside_the_backoff_is_refused_like_any_other_clock():
    verdict = NB.evaluate_net_backoff(dict(EVENT, net_at="2026-12-11T01:00:00"), REL, goal_id="g-1")
    assert verdict["refuse"] is True and verdict["earliest_net_label"] == "net_at"


@pytest.mark.parametrize("held, path", [
    ("2026-12-11T01:00:00", "no-net"), ("2026-12-11T02:00:00", "inside-backoff"), (None, "inside-backoff")],
    ids=["the-same", "another", "none"])
def test_a_limit_the_wait_already_carried_is_no_clock_this_write_brings(held, path):
    old = dict(EVENT, **({} if held is None else {"net_at": held}))
    said_better = dict(EVENT, net_at="2026-12-11T01:00:00", description="the reader's verdict")
    assert NB.evaluate_net_backoff(said_better, REL, held=old)["decision_path"] == path
    assert NB.evaluate_net_backoff(said_better, REL, held="junk")["decision_path"] == "inside-backoff"
    clock = _cmd("2026-12-11T01:00:00")
    assert NB.evaluate_net_backoff(clock, REL, held=clock)["refuse"] is True, "only the limit is passed by"


def test_only_the_new_waits_of_a_block_get_a_limit_and_a_completion_check_never_keeps_one():
    old, own = dict(PROBE, id="pc-old"), dict(EVENT, id="pc-own", net_at="2026-12-30T00:00:00")
    block = {"outcomes": ["o"], "checks": [dict(EVENT, id="ck", net_at="2026-01-01T00:00:00"), "a check in words"],
             "preconditions": [dict(old), dict(EVENT), dict(own), dict(GOAL), "read the runbook first"]}
    stamped = NB.limit_new_waits(block, NOW, stored=[old], release_negatives=_handed_back(2))
    limit = (NOW + timedelta(hours=49)).isoformat()
    assert stamped == ["pc-pr at " + limit], "a wait on another goal holds past its limit while that goal is open"
    assert block["preconditions"] == [old, dict(EVENT, net_at=limit), own, dict(GOAL, net_at=limit),
                                      "read the runbook first"]
    assert block["checks"] == [dict(EVENT, id="ck"), "a check in words"]
    assert "pc-pr at " + limit in NB.limit_note(stamped)


HAD = "2026-12-22T00:00:00"


@pytest.mark.parametrize("had, wait, kept", [
    (HAD, EVENT, HAD), (HAD, dict(EVENT, net_at=HAD), HAD), ("2026-12-01T00:00:00", EVENT, "2026-12-01T00:00:00"),
    (HAD, dict(EVENT, net_at="2026-12-23T00:00:00"), "2026-12-23T00:00:00"),
    (HAD, dict(EVENT, net_at="2026-12-01T00:00:00"), LIMIT), (HAD, dict(EVENT, pr=8), LIMIT),
    ("2026-12-01T00:00:00", dict(EVENT, pr=8, net_at="2026-12-01T00:00:00"), LIMIT),
    (HAD, dict(EVENT, pr=8, net_at=HAD), HAD),
], ids=["left-out", "copied", "a-passed-one", "moved-on", "moved-back", "another-event", "another-event-old-limit",
        "another-event-same-limit"])
def test_a_block_written_again_keeps_the_limits_its_waits_had(had, wait, kept):
    """A wait that says the same is the same wait: its limit stays, also when the writer left the key out."""
    block = {"preconditions": [dict(wait)]}
    stored = ["read the runbook first", dict(EVENT, net_at=had, stored_at="2026-12-19T00:00:00", held_since="x")]
    told = NB.limit_new_waits(block, NOW, stored=stored)
    assert block["preconditions"] == [dict(wait, net_at=kept)]
    assert told == (["pc-pr at " + LIMIT] if kept == LIMIT else [])


# --- a not-due hand-back moves a limit that has passed () --------------------------

def test_a_not_due_hand_back_moves_a_passed_limit_one_step_and_nothing_else():
    passed = dict(EVENT, net_at="2026-12-20T09:00:00", stored_at="2026-12-19T00:00:00")
    rest = [dict(PROBE, net_at="2026-12-30T00:00:00"), dict(PROBE, id="pc-none"), dict(PROBE, id="pc-junk", net_at="soon"),
            "read the runbook first", None]
    block = {"checks": [dict(EVENT, net_at="2026-12-20T09:00:00")], "preconditions": [dict(passed), *copy.deepcopy(rest)]}
    landed = _handed_back(2) + _rel(("not-due", NOW.isoformat()))
    limit = (NOW + timedelta(hours=48)).isoformat()  # the third hand-back
    assert NB.renew_passed_limits(block, landed, NOW) == ["pc-pr until " + limit]
    assert block["preconditions"] == [dict(passed, net_at=limit), *rest], "stored_at says since when it waits"
    assert block["checks"] == [dict(EVENT, net_at="2026-12-20T09:00:00")]
    assert NB.evaluate_net_backoff(block["preconditions"][0], landed)["decision_path"] == "within-backoff"
    assert NB.renew_passed_limits(block, landed, NOW) == [], "once"


@pytest.mark.parametrize("block", [None, "text", [], {}, {"preconditions": None}, {"preconditions": "text"}])
def test_a_block_with_no_waits_has_no_limit_to_move(block):
    before = copy.deepcopy(block)
    assert NB.renew_passed_limits(block, None, NOW) == [] and block == before


@pytest.mark.parametrize("block", [None, "text", [], {}, {"preconditions": None, "checks": None},
                                   {"preconditions": "text", "checks": {}}])
def test_a_block_with_no_waits_is_left_as_it_is(block):
    before = copy.deepcopy(block)
    assert NB.limit_new_waits(block, NOW, stored=None, release_negatives=None) == []
    assert block == before


# --- a hold written in words alone () --------------------------------------------

SET = NOW.isoformat()
WORDS = "precondition_unmet: the reply is in"


@pytest.mark.parametrize("handed_back, hours", [(0, 24), (1, 24), (3, 48), (5, 96)])
def test_a_hold_in_words_ends_on_the_ladder(handed_back, hours):
    assert NB.words_wait_ends_at(WORDS, SET, _handed_back(handed_back)) == NOW + timedelta(hours=hours)


@pytest.mark.parametrize("set_at", [SET, None])
def test_a_hold_in_words_starts_at_the_last_hand_back_when_that_is_newer(set_at):
    rows = _rel(("not-due", (NOW + timedelta(hours=6)).isoformat()))
    assert NB.words_wait_ends_at(WORDS, set_at, rows) == NOW + timedelta(hours=30)


@pytest.mark.parametrize("words, end", [
    ("net 2026-12-20T17:15 the reply is in", D(2026, 12, 20, 17, 15)),
    ("the reply is in, by 2026-12-20 17:15:30", D(2026, 12, 20, 17, 15, 30)),
    ("Not before 2026-12-24", D(2026, 12, 24)),
    ("not_before=2026-12-21T09:00 the reply is in", D(2026, 12, 21, 9)),
    ("not-before: 2026-12-21T09:00, the reply is in", D(2026, 12, 21, 9)),
    ("until 2026-12-21T00:00, net 2026-12-22T09:00 at the latest", D(2026, 12, 22, 9)),
    ("net 2026-12-20T09:00 the reply is in", NOW + timedelta(hours=24)),
    ("the run of 2026-12-24T09:00 has been read", NOW + timedelta(hours=24)),
], ids=["same-day", "by", "a-date", "a-field", "a-heading", "the-latest-of-two", "already-past",
        "a-date-that-is-no-moment"])
def test_a_later_moment_the_words_name_replaces_the_ladder(words, end):
    assert NB.words_wait_ends_at("precondition_unmet: " + words, SET, []) == end


def test_a_named_moment_is_held_to_the_hand_backs_before_this_one():
    named = "precondition_unmet: net 2026-12-20T17:15 the reply is in"
    first = _rel(("not-due", SET))
    assert NB.words_wait_ends_at(named, SET, first) == D(2026, 12, 20, 17, 15), "the first hand-back chose its time"
    fourth = _handed_back(3) + first  # three before it: 48 h after the third
    assert NB.words_wait_ends_at(named, SET, fourth) == NOW - timedelta(days=1) + timedelta(hours=48)


@pytest.mark.parametrize("seconds, before", [(30, False), (600, False), (601, True)])
def test_the_hand_back_a_hold_was_written_with_lands_minutes_before_its_stamp(seconds, before):
    released = NOW - timedelta(seconds=seconds)
    ends = NB.words_wait_ends_at("precondition_unmet: net 2026-12-20T17:15 the reply is in", SET,
                                 _rel(("not-due", released.isoformat())))
    assert ends == (released + timedelta(hours=24) if before else D(2026, 12, 20, 17, 15))


@pytest.mark.parametrize("reason, set_at", [
    ("human_blocked: a signature, by 2026-12-21", SET), ("blocked_on_dependency: g-2", SET),
    ("waiting for the reply, net 2026-12-21", SET), ("", SET), (None, SET), (WORDS, None), (WORDS, "soon"),
    (WORDS, "9999-12-31T23:59:59")])
def test_any_other_hold_is_left_to_the_callers_own_timeout(reason, set_at):
    assert NB.words_wait_ends_at(reason, set_at, []) is None


def test_only_a_hold_that_waits_for_a_condition_names_moments():
    assert NB.named_moments("precondition_unmet: net 2026-12-21T09:00 or by 2026-12-22") == [
        D(2026, 12, 21, 9), D(2026, 12, 22)]
    assert NB.named_moments("human_blocked: a signature, by 2026-12-21") == [] == NB.named_moments(None)
