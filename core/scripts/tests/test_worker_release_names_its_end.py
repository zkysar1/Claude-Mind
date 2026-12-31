"""worker-release: a not-due hand-back says what ends its wait ().

On 26 December 2026 eighteen important goals stood still behind waits in words. The tool asked what a goal
waits for, never who or what ends the wait, and nothing re-reads words. Pinned here:
  1. words alone are refused before any write, and the message names the ways out in the order to try them;
     words beside an end that the goal already carries stand, and a record nobody could read refuses nothing;
  2. --waits-on stores the wait on the open goal that does the step, and refuses one that would never open it;
  3. a moment in the words is stored with its time, a time alone is today's, and one inside the goal's net
     backoff is moved to where the writer takes it, with a word to the agent;
  4. a wait for a person is human_blocked: with the question, written before the release;
  5. a review wait counts from the moment the review was asked for, not from a renewed claim.
The walk that offers such a goal again is in test_worker_release_wake.py. No daemon, no store.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import predicate  # noqa: E402

_spec = importlib.util.spec_from_file_location("wrel_end", SCRIPTS / "worker-release.py")
wrel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wrel)

NOW = "2026-12-28T12:00:00"
WORDS = "the coordinator's word on the old rows"


@pytest.fixture(autouse=True)
def record(monkeypatch):
    """The goal's stored record as the tool reads it. A test adds what it needs."""
    rec = {"id": "g-1-01"}
    monkeypatch.setattr(wrel, "_record", lambda *_a: rec)
    monkeypatch.setattr(wrel, "_hold_expiry", lambda *_a: None)
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda *_a, **_k: False)
    monkeypatch.setattr(wrel, "_now", lambda: NOW)
    return rec


@pytest.fixture
def writes(monkeypatch):
    """Every call the tool makes, in order; the writer's dry run says that the wait holds."""
    calls = []

    def run(script, args, stdin=None):
        calls.append((script, list(args), stdin))
        return SimpleNamespace(returncode=0, stdout='{"holds_now": true}', stderr="")
    monkeypatch.setattr(wrel, "_run", run)
    return calls


def ns(**kw):
    return SimpleNamespace(**{**dict(goal="g-1-01", source="world", reason="gate shut", kind="not-due", gate=None,
                                     window=None, predicate_file=None, capability=None, intended_agent=None), **kw})


def plan(gate, now=NOW):
    return wrel.plan(ns(gate=gate), now=now)


def labels(steps):
    return [s[0] for s in steps]


def main(capsys, *extra, kind="not-due"):
    rc = wrel.main(["--goal", "g-1-01", "--source", "world", "--reason", "gate shut", "--kind", kind, *extra])
    return rc, json.loads(capsys.readouterr().out)


# ---- 1. words alone ------------------------------------------------------------------------

def test_words_alone_are_refused_before_any_write_and_the_message_names_the_ways_out(writes, capsys):
    rc, out = main(capsys, "--gate", WORDS)
    assert rc == 2 and writes == []
    ways = ["do that step now", "--waits-on", "file one", "'net <", "--predicate-file", "human_blocked:"]
    at = [out["error"].index(w) for w in ways]
    assert at == sorted(at), dict(zip(ways, at))
    assert 'origin_signal "unblock:g-1-01"' in out["error"], "a goal filed for it must not be parked"


EVENT = {"id": "pc-x", "type": "command_succeeds", "command": "true", "stored_at": "2026-12-28T11:00:00"}


def clock(anchor):
    return {"id": "pc-c", "type": "after_time", "anchor": anchor, "delay_seconds": 0}


@pytest.mark.parametrize("carried", [
    {"blocked_by": ["g-1-02"]},
    {"fire_when": "the run has ended"},
    {"deferred_until": "2026-12-28T12:01:00"},
    {"verification": {"preconditions": [EVENT]}},
    {"verification": {"preconditions": [clock("2026-12-29")]}},
])
def test_words_beside_an_end_the_goal_carries_stand(record, carried):
    record.update(carried)
    steps = plan(WORDS)
    assert labels(steps) == ["release", "defer_reason"]
    assert steps[1][2][-1] == f"precondition_unmet: {WORDS} (not machine-checkable)"


@pytest.mark.parametrize("carried", [
    {"blocked_by": []},
    {"recurring": True, "interval_hours": 3},  # its interval offers it again; the words hold it back all the same
    {"deferred_until": "2026-12-28T11:59:00"},
    {"verification": {"preconditions": [clock("2026-12-28T11:00:00")]}},
    {"verification": {"preconditions": [{"id": "pc-h", "type": "host_is", "host": "h"}]}},
    # the claim crossed this one, so the release retires it (gates/stored_waits.py)
    {"claimed_at": "2026-12-28T11:30:00", "verification": {"preconditions": [EVENT]}},
], ids=["nothing", "a-recurring-goal", "a-clock-that-passed", "a-stored-clock-that-passed", "a-pin-says-where", "a-crossed-wait"])
def test_what_does_not_end_the_wait_does_not_count(record, carried):
    record.update(carried)
    with pytest.raises(ValueError, match="not what ends the wait"):
        plan(WORDS)


def test_a_record_that_could_not_be_read_refuses_nothing(monkeypatch):
    monkeypatch.setattr(wrel, "_record", lambda *_a: None)
    assert labels(plan(WORDS)) == ["release", "defer_reason"]


# ---- 2. --waits-on -------------------------------------------------------------------------

@pytest.fixture
def other(monkeypatch):
    """The goal g-2-02 as the selector's lookup finds it; any other id is unknown."""
    rec = {"id": "g-2-02", "status": "pending", "created_at": "2026-12-20T08:00:00.123456"}
    monkeypatch.setattr(predicate, "_resolve_goal_referent", lambda gid: (
        (rec, "live", rec["status"]) if gid == "g-2-02" else (None, "unknown", None)))
    return rec


@pytest.mark.parametrize("status", ["pending", "in-progress", "blocked"])
def test_a_wait_on_an_open_goal_is_stored_before_the_release(other, writes, capsys, status):
    other["status"] = status
    rc, out = main(capsys, "--gate", "the rows are archived", "--waits-on", "g-2-02")
    assert rc == 0 and [s["step"] for s in out["steps"]] == ["predicate", "release", "deferred_until"]
    script, args, stdin = writes[1]  # writes[0] is the writer's dry run
    entry = json.loads(stdin)
    assert script == "goal-precondition-set.sh" and "--dry-run" not in args
    assert (entry["type"], entry["goal_id"]) == ("goal_completed_after", "g-2-02")
    assert "the rows are archived" in entry["description"]


def opens(entry):
    result = predicate.evaluate(entry)
    assert result.evaluable, result.reason
    return result.passed


def test_the_wait_opens_when_that_goal_completes_also_when_it_did_a_moment_ago(other):
    entry = json.loads(wrel._waits_on_entry(ns(gate=WORDS, waits_on="g-2-02"), NOW))
    assert not opens(entry)
    other.update(status="completed", completed_at="2026-12-28T15:00:00")
    assert opens(entry)
    other["completed_at"] = "2026-12-28T11:58:00"  # done on another machine before the hand-back, heard of after it
    assert opens(entry), "a wait that misses this completion would never open"


def test_a_recurring_goal_has_to_complete_once_more(other):
    other.update(recurring=True, lastAchievedAt="2026-12-28T06:00:00")
    entry = json.loads(wrel._waits_on_entry(ns(gate=WORDS, waits_on="g-2-02"), NOW))
    assert not opens(entry), "its last round is not the one waited for"
    other["lastAchievedAt"] = "2026-12-28T18:00:00"
    assert opens(entry)


@pytest.mark.parametrize("status, needle", [
    ("completed", "Go on with this goal"),
    ("candidate", "say in --gate when to look again"),
    ("skipped", "ended as skipped"),
    ("superseded", "ended as superseded"),
])
def test_a_goal_that_would_never_end_the_wait_is_refused(other, writes, capsys, status, needle):
    other["status"] = status
    rc, out = main(capsys, "--gate", WORDS, "--waits-on", "g-2-02")
    assert rc == 2 and writes == [] and needle in out["error"]


def test_the_way_back_of_a_parked_goal_is_the_one_the_promoting_tool_takes(other, capsys):
    """groom-verdict.sh takes a blocker only when the waiting goal's own blocked_by names it, so the promote
    command alone was refused. intake_route.way_back says both steps, and its test holds them to that tool."""
    from gates.intake_route import way_back
    other["status"] = "candidate"
    assert way_back("g-2-02") in main(capsys, "--gate", WORDS, "--waits-on", "g-2-02")[1]["error"]


@pytest.mark.parametrize("extra, needle", [
    (("--waits-on", "g-9-99"), "no goal with that id"),
    (("--waits-on", "the archive goal"), "is not a goal id"),
    (("--waits-on", "g-1-01"), "a different goal"),
    (("--waits-on", "g-2-02", "--predicate-file", "p.json"), "not both"),
])
def test_an_unusable_waits_on_is_refused(other, writes, capsys, extra, needle):
    rc, out = main(capsys, "--gate", WORDS, *extra)
    assert rc == 2 and writes == [] and needle in out["error"]


def test_waits_on_is_for_a_not_due_hand_back(other, writes, capsys):
    rc, out = main(capsys, "--waits-on", "g-2-02", kind="progress")
    assert rc == 2 and writes == [] and "--waits-on are for --kind not-due" in out["error"]


# ---- 3. a moment in the words --------------------------------------------------------------

@pytest.mark.parametrize("gate, moment", [
    ("the nightly run ends, net 19:30Z", "2026-12-28T19:30:00"),          # a time later the same day
    ("net 2026-12-28T19:30Z", "2026-12-28T19:30:00"),
    ("net 2026-12-28 19:30", "2026-12-28T19:30:00"),
    ("net 2026-12-30T21:00, then re-check", "2026-12-30T21:00:00"),       # a time on a later day
    ("until 18:05", "2026-12-28T18:05:00"),
    ("not before 2026-12-29T06:15Z", "2026-12-29T06:15:00"),
    ("by 2026-12-29", "2026-12-29T00:00:00"),
    ("net 2026-12-30T21:00, by 2026-12-29T08:00", "2026-12-29T08:00:00"),  # two: the earlier one
])
def test_a_moment_in_the_words_is_stored_with_its_time(gate, moment):
    steps = plan(gate)
    assert labels(steps) == ["predicate", "release"]
    entry = json.loads(steps[0][3])
    assert (entry["type"], entry["anchor"], entry["delay_seconds"]) == ("after_time", moment, 0)


@pytest.mark.parametrize("gate", ["net 28 December 19:30Z", "net 19:30Z tomorrow", "since 2020-01-01, net 13:00",
                                  "net 11:30Z", "by 2026-12-27"])
def test_a_time_beside_a_day_is_not_guessed_and_a_passed_moment_ends_nothing(gate):
    with pytest.raises(ValueError, match="not what ends the wait"):
        plan(gate)


def test_a_time_alone_late_in_the_evening_means_the_night_that_follows():
    entry = json.loads(plan("net 01:30Z", now="2026-12-28T23:10:00")[0][3])
    assert entry["anchor"] == "2026-12-29T01:30:00"


def test_the_agent_is_told_when_the_goal_comes_back(writes, capsys):
    rc, out = main(capsys, "--gate", "net 19:30Z")
    assert rc == 0 and out["comes_back_at"] == "2026-12-28T19:30:00" and "note" not in out


HANDED_BACK = [{"kind": "not-due", "at": "2026-12-28T10:00:00"}]  # one hand-back: 24 h (gates/net_backoff.py)


def test_a_moment_inside_the_net_backoff_is_moved_to_where_the_writer_takes_it(record, writes, capsys, monkeypatch):
    record["release_negatives"] = HANDED_BACK
    rc, out = main(capsys, "--gate", "net 19:30Z")
    assert rc == 0 and out["comes_back_at"] == "2026-12-29T10:00:00"
    assert "moved from 2026-12-28T19:30:00" in out["note"] and "--override-net-backoff" in out["note"]
    entry = json.loads(writes[0][2])
    import test_goal_precondition_set as writer
    for anchor, want in ((entry["anchor"], 0), ("2026-12-28T19:30:00", 10)):
        store = writer._Store()
        store.goal["release_negatives"] = HANDED_BACK
        assert writer._main(monkeypatch, capsys, store, {**entry, "anchor": anchor}, "--dry-run")[0] == want


def test_a_recurring_goal_has_no_net_backoff(record, writes, capsys):
    record.update(recurring=True, release_negatives=HANDED_BACK)
    assert main(capsys, "--gate", "net 19:30Z")[1]["comes_back_at"] == "2026-12-28T19:30:00"


@pytest.fixture
def refuses(monkeypatch):
    """The writer says no to every entry, with a reason too long for the 300 characters that a step once kept."""
    said = "This check cannot start here: no such file. " + "The ways out stand below. " * 40 + "Then store it again."
    calls = []

    def run(script, args, stdin=None):
        calls.append((script, list(args)))
        no = script == "goal-precondition-set.sh" and "--force-defer" not in args
        return SimpleNamespace(returncode=2 if no else 0, stdout='{"holds_now": true}', stderr=said if no else "")
    monkeypatch.setattr(wrel, "_run", run)
    return SimpleNamespace(calls=calls, said=said)


@pytest.mark.parametrize("extra, kind, asked", [
    (("--gate", WORDS, "--predicate-file"), "not-due", "--dry-run"),
    (("--gate", WORDS, "--window", "long", "--predicate-file"), "not-due", "--entry-stdin"),
    (("--predicate-file",), "other", "--dry-run"),
])
def test_a_wait_that_the_writer_refuses_ends_the_hand_back_before_any_write(refuses, tmp_path, capsys, extra, kind, asked):
    """A check that cannot start here, say. The goal stays with its holder, and no command is left that would hand
    it back without its wait: the list of what is not done used to hold the release and the words."""
    (tmp_path / "p.json").write_text('{"id": "pc-x", "type": "command_succeeds", "command": "bash no-such.sh"}')
    rc, out = main(capsys, *extra, str(tmp_path / "p.json"), kind=kind)
    assert rc == 2 and list(out) == ["error"] and refuses.said in out["error"] and "nothing was written" in out["error"]
    assert [c[0] for c in refuses.calls] == ["goal-precondition-set.sh"] and refuses.calls[0][1][-1] == asked


def test_a_moment_that_the_writer_refuses_is_no_half_done_hand_back_either(refuses, capsys):
    rc, out = main(capsys, "--gate", "net 2026-12-29T09:00")
    assert rc == 2 and list(out) == ["error"] and refuses.said in out["error"] and len(refuses.calls) == 1


def test_the_dry_run_knows_who_lands_the_pull_request(refuses, tmp_path, capsys):
    """--force-defer lifts the writer's refusal of a wait on the goal's own pull request, so a dry run without it
    would now refuse what the write takes."""
    (tmp_path / "p.json").write_text('{"id": "pc-x", "type": "command_succeeds", "command": "true"}')
    rc, out = main(capsys, "--gate", WORDS, "--predicate-file", str(tmp_path / "p.json"),
                   "--force-defer", "the merge seat lands it")
    assert rc == 0 and out["holds_now"] is True
    assert all("--force-defer" in args for script, args in refuses.calls if script == "goal-precondition-set.sh")


def test_the_answers_that_mean_no_are_the_writers_own():
    import test_goal_precondition_set as writer
    w = writer.PCS
    assert wrel.RC_REFUSED == (w.RC_USAGE, w.RC_FIELD_SHAPE, w.RC_CAP, w.RC_NET_BACKOFF)


# ---- 4. a wait for a person ----------------------------------------------------------------

def test_a_wait_for_a_person_is_written_as_it_is_before_the_release():
    gate = "human_blocked: may the old rows go? Asked on the decisions board, 28 December"
    steps = plan(gate)
    assert labels(steps) == ["defer_reason", "release"] and steps[0][2][-2:] == ["defer_reason", gate]
    from test_worker_release import _daemon_no_hold_kind
    assert _daemon_no_hold_kind()("not-due", {"id": "g-1-01", "defer_reason": gate}) == ("not-due", None)


@pytest.mark.parametrize("said", ["", "<the question, and where it was put to them>"])
def test_a_wait_for_a_person_says_the_question(said):
    with pytest.raises(ValueError, match="must say the question"):
        plan("human_blocked: " + said)


# ---- 5. a review wait ----------------------------------------------------------------------

@pytest.mark.parametrize("fields, waits_on, since", [
    ({"review_requested": "2026-12-28T10:00:00"}, None, "2026-12-28T10:00:00"),
    ({}, None, "2026-12-28T11:30:00"),
    ({"review_requested": "2026-12-28T10:00:00"}, "g-2-02", "2026-12-28T11:30:00"),  # another goal's review
])
def test_a_review_wait_counts_from_the_request_and_both_tools_agree(record, fields, waits_on, since):
    """A verdict given at 11:00 answered the request of 10:00; the claim renewed at 11:30 would not count it."""
    record.update(claimed_at="2026-12-28T11:30:00", **fields)
    entry = {"id": "pc-r", "type": "review_verdict", **({"goal_id": waits_on} if waits_on else {})}
    assert json.loads(wrel._with_claim_since(ns(), json.dumps(entry)))["since"] == since
    from test_goal_precondition_set import PCS
    assert PCS.review_wait_defaults(entry, "g-1-01", record, NOW)["since"] == since
