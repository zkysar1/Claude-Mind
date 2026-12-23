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

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_net_backoff.py
"""

from __future__ import annotations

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