"""test_wait_time_limit.py -- a wait no longer hides its goal for good ().

THE DEFECT. A goal that waits for somebody else is put away with a wait: a check stored in
verification.preconditions, or a sentence in defer_reason. Neither asked who had to act or when to look
again. A stored check that failed hid its goal with no end, a sentence was read by nobody and hid it for
the flat 120 h, and a moment the sentence named itself was ignored. On 2026-12-26 open goals held 75
stored waits with no end, and the daily list of stuck goals had named the same goals for days.

THE FIX. A wait on an event has an end, unless a guard says in words why it has none. gates/net_backoff.py
says when (pinned in test_net_backoff.py) and goal-precondition-set.py stamps it
(test_goal_precondition_set.py). This file pins everybody who reads or passes on such an end:
  1. predicate.evaluate opens a stored wait at its `net_at`, and says that the event was NOT seen;
  2. the selector offers the goal again, and its two lists agree about it;
  3. a later moment the words name also ends the 12 h not-due hold;
  4. the claim looks once more, and tells the claimer when nobody has seen the event;
  5. the daemon gives a filed or rewritten wait its limit, and a hand-back reports an event that came,
     never a limit that passed.
What a not-due hand-back does with a passed limit is pinned in test_stored_waits.py, and that the hourly
sweep clears nothing on one in test_precondition_defer_recheck_uncovered_gate.py.

HOW THESE RUN: 1 to 3 on literal records, 4 on the claim's helper and through the real claim, 5 against an
in-process daemon over a tmp world.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_wait_time_limit.py
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (CORE_SCRIPTS, SCRIPT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import predicate  # noqa: E402
import reducer_selection_policy as R  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
# The harnesses of the surfaces under test, imported so a second copy cannot drift.
import test_add_aspiration_embedded_goal_stamps as BULK  # noqa: E402
import test_forge_curriculum_precondition_gate as FILE  # noqa: E402
import test_release_stored_wait_warning as REL  # noqa: E402
import test_stored_waits as SWT  # noqa: E402
from test_claim_release_history_banner import CLAIM_SH, claim  # noqa: E402
from test_goal_selector_past_deferred_until import _asp, _blocked_ids, _candidate_ids, _future, _goal, _past  # noqa: E402

#: A wait that never comes true and reads nothing outside itself.
SHUT = {"type": "after_time", "id": "pc-event", "anchor": "2999-01-01T00:00:00", "delay_seconds": 0}
OPEN = dict(SHUT, anchor="2026-01-01T00:00:00")
PR = {"type": "pr_merged", "id": "pc-pr", "repo": "example-owner/example-repo", "pr": 7}
GOAL = {"type": "goal_completed_after", "id": "pc-goal", "goal_id": "g-1-1", "after_ref": "iso:2026-12-20T00:00:00"}


# --- 1. the evaluator -------------------------------------------------------------------

@pytest.mark.parametrize("limit", [{}, {"net_at": "2999-01-01T00:00:00"}, {"net_at": "soon"}, {"net_at": None}],
                         ids=["none", "ahead", "unreadable", "null"])
def test_a_wait_whose_event_has_not_come_stays_shut_before_its_limit(limit):
    result, plain = predicate.evaluate(dict(SHUT, **limit)), predicate.evaluate(SHUT)
    assert result.passed is False and plain.passed is False
    assert result.reason == plain.reason and result.observed_value == plain.observed_value


def test_a_wait_opens_at_its_limit_and_says_the_event_was_not_seen():
    result = predicate.evaluate(dict(SHUT, net_at=_past(1)))
    assert result.passed is True and result.predicate_id == "pc-event"
    assert result.observed_value["event_seen"] is False
    assert "TIME LIMIT" in result.reason and "NOT seen" in result.reason
    assert predicate.evaluate(SHUT).reason in result.reason, "what the check itself found is still told"


@pytest.mark.parametrize("broken", [
    {"type": "a type nobody knows", "id": "w"}, {"type": "after_time", "id": "w"},
    {"type": "command_succeeds", "id": "w", "command": "not-an-allowed-program --now"}],
    ids=["unknown-type", "missing-field", "refused-command"])
def test_a_check_nothing_can_evaluate_opens_at_its_limit_too(broken):
    assert predicate.evaluate(broken).evaluable is False, "control: this check can never pass"
    assert predicate.evaluate(dict(broken, net_at=_future(1))).passed is False
    assert predicate.evaluate(dict(broken, net_at=_past(1))).passed is True


def test_an_event_that_did_come_is_reported_as_before():
    result, plain = predicate.evaluate(dict(OPEN, net_at=_past(1))), predicate.evaluate(OPEN)
    assert result.passed is True and result.reason == plain.reason
    assert result.observed_value == plain.observed_value


# --- 2. the selector: offered again, and never in both lists or in neither -----------------

def _offered(goal) -> bool:
    """Is the goal a candidate? Asserts on the way that the blocked list says the opposite."""
    asps = _asp([goal])
    offered = goal["id"] in _candidate_ids(asps)
    assert offered is not (goal["id"] in _blocked_ids(asps)), "the two lists must be complements"
    return offered


def _waiting(goal, wait):
    return dict(goal, verification={"outcomes": ["o"], "checks": [], "preconditions": [wait]})


def _handed_back(*hours_ago) -> dict:
    return {"release_negatives": [{"kind": "not-due", "at": _past(h)} for h in hours_ago]}


@pytest.mark.parametrize("limit, offered", [(None, False), (2, False), (-2, True)], ids=["none", "ahead", "passed"])
def test_a_stored_wait_hides_its_goal_until_its_limit(limit, offered):
    wait = dict(SHUT, **({} if limit is None else {"net_at": _future(limit)}))
    assert _offered(_waiting(_goal("g-w"), wait)) is offered


WORDS = "precondition_unmet: the reply is in"


@pytest.mark.parametrize("handed_back, set_hours_ago, offered", [
    ((), 23, False), ((), 25, True),
    ((30,), 30, True), ((1, 26, 51), 26, False), ((47, 72, 97), 47, False), ((49, 74, 99), 49, True),
    ((95, 120, 145, 170, 195), 95, False), ((97, 122, 147, 172, 197), 97, True),
], ids=["day-1", "after-a-day", "one-hand-back", "a-newer-hand-back", "three-hand-backs", "three-and-2-days",
        "five-hand-backs", "five-and-4-days"])
def test_a_hold_in_words_ends_on_the_ladder_and_not_after_five_days(handed_back, set_hours_ago, offered):
    goal = dict(_goal("g-w", WORDS, set_hours_ago), **_handed_back(*handed_back))
    assert _offered(goal) is offered


@pytest.mark.parametrize("moment, set_hours_ago, offered", [(-1, 3, True), (1, 3, False), (10, 30, False)],
                         ids=["same-day-and-past", "still-ahead", "ahead-though-the-ladder-is-over"])
def test_a_moment_the_words_name_is_when_the_goal_comes_back(moment, set_hours_ago, offered):
    words = "precondition_unmet: net " + _future(moment) + " the reply is in"
    assert _offered(_goal("g-w", words, set_hours_ago)) is offered


def test_the_flat_timeout_still_caps_a_moment_far_ahead():
    assert _offered(_goal("g-w", "precondition_unmet: net 2999-01-01 the reply is in", 121)) is True


@pytest.mark.parametrize("set_hours_ago, offered", [(23, False), (25, True)], ids=["day-1", "after-a-day"])
def test_a_recurring_goals_hold_in_words_ends_the_same_way(set_hours_ago, offered):
    """Its interval says when it is due, not when a sentence stops hiding it."""
    due = {"recurring": True, "interval_hours": 24, "lastAchievedAt": _past(72)}
    assert _offered(dict(_goal("g-w", WORDS, set_hours_ago), **due)) is offered


@pytest.mark.parametrize("goal", [
    _goal("g-w", "human_blocked: a signature", 200),
    dict(_goal("g-w", WORDS, 200), handoff_to="another-agent"),
    _waiting(_goal("g-w", WORDS, 200), SHUT),
    _goal("g-w", WORDS, 200, deferred_until="2999-01-01T00:00:00"),
], ids=["waits-for-a-person", "routed-to-somebody-else", "a-stored-check-still-holds", "deferred-until"])
def test_what_other_gates_hold_stays_held(goal):
    assert _offered(goal) is False


# --- 3. the 12 h not-due hold ---------------------------------------------------------------

NOW = datetime(2026, 11, 24, 12, 0, 0)


def _at(hours_ago) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _held(words=None, **extra) -> dict:
    record = {"release_negatives": [{"kind": "not-due", "at": _at(3)}], **extra}
    return dict(record, defer_reason=words) if words else record


@pytest.mark.parametrize("words", ["net " + _at(1), "the reply is in, by " + _at(-5)], ids=["passed", "ahead"])
def test_a_moment_named_after_the_release_ends_the_hold_like_deferred_until(words):
    assert R.goal_not_due_release_at(_held("precondition_unmet: " + words), NOW) is None
    assert R.goal_not_due_release_at(_held("precondition_unmet: " + words, deferred_until=_at(30)), NOW) is None


@pytest.mark.parametrize("words", [None, "precondition_unmet: net " + _at(4) + " the reply is in",
                                   "precondition_unmet: the reply is in", "human_blocked: a signature, by " + _at(-5)],
                         ids=["no-hold", "named-before-the-release", "names-none", "waits-for-a-person"])
def test_without_such_a_moment_the_hold_stands(words):
    """The first case is what a clear leaves behind: the words are gone, so the hold is found and stamped."""
    assert R.goal_not_due_release_at(_held(words), NOW) == _at(3)
    assert R.goal_not_due_release_at(_held(words, deferred_until=_at(30)), NOW) == _at(3)


# --- 4. what the claimer is told --------------------------------------------------------------

SAID = "NO RECORD THAT THIS HAS HAPPENED"


def _told(capsys, **fields) -> str:
    """What the helper that aspirations-claim.sh pipes its response into says about a goal with these fields."""
    response = json.dumps({"ok": True, "goal": dict({"id": "g-test-1"}, **fields)})
    assert predicate._cli_unseen_events(response + "\n") == 0
    return capsys.readouterr().out


def test_the_claimer_of_a_wait_that_only_ran_out_is_told_to_find_who_must_act(capsys, tmp_path):
    verdict = tmp_path / "verdict"
    ran_out = {"type": "file_check", "id": "pc-file", "path": str(verdict), "condition": "exists",
               "net_at": _past(1), "description": "the  reader's\nverdict"}
    waits = {"preconditions": [ran_out, dict(PR), dict(PR, id="pc-ahead", net_at=_future(1))]}
    said = _told(capsys, verification=waits, defer_reason=WORDS)
    assert SAID in said and "g-test-1 waited for pc-file: the reader's verdict." in said
    assert "find who must act" in said and "goal_completed_after or blocked_by" in said
    assert ("A new wait on an event takes the place of the stored ones named here; store one of them again to "
            "keep it.") in said
    assert "pc-pr" not in said and "pc-ahead" not in said, "a wait whose limit has not passed says nothing"
    assert WORDS not in said, "a goal with a stored wait on an event is judged by that wait"
    verdict.write_text("approved", encoding="utf-8")
    assert _told(capsys, verification=waits, defer_reason=WORDS) == "", "it looked again: the event has happened"


@pytest.mark.parametrize("waits", [None, [], "text", ["read the runbook first"],
                                   [{"type": "host_is", "id": "pc-host", "host": "box-a"}, OPEN]],
                         ids=["none", "empty", "text", "a-note", "a-pin-and-a-clock"])
def test_the_claimer_of_a_goal_held_by_words_alone_is_told_too(capsys, waits):
    said = _told(capsys, defer_reason=WORDS, verification={"preconditions": waits})
    assert SAID in said and WORDS in said


@pytest.mark.parametrize("wait, told", [
    (dict(PR, stored_at=_past(30)), True), (dict(PR), True), (dict(PR, stored_at=_past(28)), False),
    (dict(PR, stored_at=_past(1)), False), (dict(OPEN, stored_at=_past(1)), True),
    (dict(PR, stored_at=_past(1), box_local=True), True)],
    ids=["stored-long-before", "filed-with-the-goal", "with-the-words", "after-them", "a-clock", "a-pin"])
def test_only_a_wait_on_an_event_stored_with_the_words_speaks_for_them(capsys, wait, told):
    """An older wait passed long ago, or the goal would not have been claimed before the words were written."""
    said = _told(capsys, defer_reason=WORDS, defer_reason_set_at=_past(5), verification={"preconditions": [wait]})
    assert (WORDS in said) is told


def test_a_look_that_takes_too_long_names_the_rest_unasked(monkeypatch):
    """The claim waits for this look, and one stored command may run for two minutes."""
    monkeypatch.setattr(predicate, "evaluate", lambda *_a, **_k: pytest.fail("asked after the time was used up"))
    waits = [dict(PR, net_at=_past(1)), dict(PR, id="pc-ahead", net_at=_future(1))]
    assert predicate.unseen_events({"verification": {"preconditions": waits}}, budget_seconds=-1) == [
        "(not looked at again) pc-pr: pr_merged"]


@pytest.mark.parametrize("fields", [
    {}, {"defer_reason": "human_blocked: a signature"}, {"defer_reason": "waiting for the reply"},
    {"verification": {"preconditions": [dict(PR, net_at=_future(1)), dict(PR)]}, "defer_reason": WORDS},
    {"verification": {"preconditions": "text"}}, {"verification": "text"}, {"verification": None, "defer_reason": 7},
], ids=["nothing", "a-person", "narrative", "limit-ahead", "waits-as-text", "verification-as-text", "junk"])
def test_every_other_claim_stays_silent(capsys, fields):
    assert _told(capsys, **fields) == ""


@pytest.mark.parametrize("response", ["", "not json", "[]", "7", '{"ok": false}', '{"goal": null}', '{"goal": "g-1"}'])
def test_a_response_without_a_goal_says_nothing(capsys, response):
    assert predicate._cli_unseen_events(response) == 0 and capsys.readouterr().out == ""


@pytest.mark.parametrize("record, told", [
    ({"defer_reason": WORDS}, WORDS),
    ({"verification": {"preconditions": [dict(SHUT, net_at=_past(1))]}}, "waited for pc-event"),
    ({"verification": {"preconditions": [dict(OPEN, net_at=_past(1))]}}, None),
    ({"description": "nothing waits here"}, None),
], ids=["words", "a-limit-that-passed", "it-did-happen", "no-wait"])
def test_the_notice_reaches_the_claimer_through_the_real_claim(tmp_path, record, told):
    text, there = CLAIM_SH.read_text(encoding="utf-8"), '"$CORE_ROOT/scripts/predicate.py"'
    assert text.count(there) == 1, "the stub tree has no predicate.py, so the call is pointed at the real one"
    proc, _logs = claim(tmp_path, record, text=text.replace(there, '"' + str(CORE_SCRIPTS / "predicate.py") + '"'))
    assert proc.returncode == 0, proc.stderr
    assert (SAID in proc.stderr) is (told is not None) and (told or "") in proc.stderr
    assert "Traceback" not in proc.stderr and SAID not in proc.stdout
    assert json.loads(proc.stdout)["claimed_by"] == "alpha"


def test_a_notice_that_cannot_run_costs_no_claim(tmp_path):
    proc, _logs = claim(tmp_path, {"defer_reason": WORDS})
    assert "predicate.py" in proc.stderr and SAID not in proc.stderr, "control: the helper is missing here"
    assert "board-triage.sh" in proc.stderr, "the step after the notice still ran (its script is missing here too)"
    assert proc.returncode == 0 and json.loads(proc.stdout)["claimed_by"] == "alpha"


# --- 5. the daemon ------------------------------------------------------------------------------

def _hours_ahead(wait) -> float:
    return (datetime.fromisoformat(wait["net_at"]) - datetime.now()).total_seconds() / 3600


def test_a_goal_filed_with_a_wait_gets_the_limit_and_the_filer_is_told():
    body = BULK._goal("A goal filed with a wait on an event", description="Pins the limit of a filed wait")
    body["verification"].update(checks=[dict(PR, id="ck", net_at=_past(1))],
                                preconditions=[dict(PR), dict(SHUT), dict(GOAL)])
    with tempfile.TemporaryDirectory() as tmpd:
        world = FILE._make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            status, out = FILE._add_goal(df.port, body)
            assert status == 200, out
            again = dict(body, title="A recurring goal filed with the same wait", recurring=True, interval_hours=24)
            assert FILE._add_goal(df.port, again)[0] == 200
        stored = FILE._find_goal_by_title(world, body["title"])["verification"]
        cadence = FILE._find_goal_by_title(world, again["title"])["verification"]
    assert cadence["preconditions"][0] == PR, "the interval of a recurring goal is its gate"
    assert 24.9 < _hours_ahead(stored["preconditions"][0]) <= 25
    assert stored["preconditions"][1] == SHUT, "a clock has its own end"
    assert 24.9 < _hours_ahead(stored["preconditions"][2]) <= 25 and "pc-goal at " not in out
    assert stored["checks"] == [dict(PR, id="ck")], "a completion check never passes by waiting"
    assert "time limit set on pc-pr at " + stored["preconditions"][0]["net_at"] in out


def test_the_goals_of_a_new_aspiration_get_it_too():
    goal = BULK._goal("Embedded goal with a wait on an event")
    goal["verification"]["preconditions"] = [dict(PR)]
    again = dict(copy.deepcopy(goal), title="Embedded recurring goal, same wait", recurring=True, interval_hours=24)
    with tempfile.TemporaryDirectory() as tmpd:
        world = BULK._make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            status, out = BULK._add_aspiration(df.port, BULK._payload([goal, again]))
            assert status == 200, out
        [stored, cadence] = [g["verification"]["preconditions"][0] for g in BULK._goals_on_disk(world)]
    assert 24.9 < _hours_ahead(stored) <= 25 and cadence == PR
    assert "time limit set on pc-pr at " + stored["net_at"] in str(out)


def test_a_rewritten_block_gives_only_its_new_waits_a_limit():
    old = dict(PR, id="pc-old", pr=6)
    negatives = [{"kind": "not-due", "at": SWT.ago(h)} for h in (60, 36, 12)]
    code, resp, stored = SWT.write_verification(SWT.ver(old), SWT.ver(old, dict(PR), outcomes=["o1", "o2"]),
                                                release_negatives=negatives)
    assert code == 200, resp
    kept, new = stored["verification"]["preconditions"]
    assert kept == old and stored["verification"]["outcomes"] == ["o1", "o2"]
    assert 48.9 < _hours_ahead(new) <= 49, "three hand-backs, and this one would be the fourth"
    assert SWT.warned(resp, "time limit set on pc-pr") and not SWT.warned(resp, "pc-old")
    code, resp, stored = SWT.write_verification(SWT.ver(old), SWT.ver(old, dict(PR)), recurring=True)
    assert code == 200 and stored["verification"]["preconditions"] == [old, PR], resp


def test_a_hand_back_reports_an_event_that_came_and_never_a_limit_that_passed():
    past = REL._iso(timedelta(hours=-1))
    ran_out, came = dict(REL.FAILING_WAIT, net_at=past), dict(REL.PASSING_WAIT, net_at=past)
    assert predicate.evaluate(ran_out).passed is True, "control: the wait is open"
    assert REL._wait_warning(REL._released([copy.deepcopy(ran_out)], "not-due")) is None
    assert SWT.aw._passing_stored_waits_note("g-1-1", [ran_out]) is None, "nor where no renewal moved the limit first"
    warning = REL._wait_warning(REL._released([ran_out, came], "not-due"))
    assert "pc-wait-passed" in warning and "pc-wait-held" not in warning
