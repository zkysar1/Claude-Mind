"""test_stranded_claim_sweep_repeat_release.py -- leg 1 of .

A goal the sweep releases a SECOND time inside 24 h gets exactly ONE coordination
finding: it names every release time and any goal id the goal's latest progress_note
names as a wait that blocked_by does not record, and carries requires_action_by plus an
action_type so the insight-trigger sweep files it. A single release gets none, and a
third release does not get a second finding ("not one per release", the goal's words).

The rig (_FakeRt, _import_and_patch_rt, tmp_agent, _run_main, _board_posts) and the
live-holder fixtures are shared with test_stranded_claim_sweep.py and
test_stranded_claim_sweep_goal_evidence.py, not re-implemented.

The board in these tests ECHOES what the sweep posts back at the next read, as the
daemon does, and a prior release is the post the production _announce_release writes,
never a hand-typed lookalike: a count that matched a text nobody posts would pass
every test here and find nothing live.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from test_stranded_claim_sweep import (  # noqa: E402,F401  (the harness is shared)
    tmp_agent, _import_and_patch_rt, _patch_agent_dir, _patch_no_bg, _run_main,
    _board_posts,
)
from test_stranded_claim_sweep_goal_evidence import (  # noqa: E402
    APPLY as EVIDENCE_APPLY, GOAL as EVIDENCE_GOAL, _board_reads, _no_row, _noise,
    _setup as _evidence_setup,
)

GOAL = "g-rr-twice"
ARGS = ["--apply", "--stale-minutes", "5"]
# The shape of the hand-off sentence the  note used, domain words dropped.
INCIDENT_NOTE = ("hand-off: the last read waits on the first leg (g-391-06) "
                 "or the second leg (g-391-07)")
TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")


def _stamp(hours_ago):
    return (dt.datetime.now() - dt.timedelta(hours=hours_ago)).replace(
        microsecond=0).isoformat()


def _board_record(call, *, hours_ago, pid):
    """What the board serves back for a post: the recorded POST /v1/board/post, as
    GET /v1/board/read returns it (tags as a list, a timestamp, the text)."""
    q = call["query"]
    return {"id": pid, "author": q["author"], "session_id": "s-test",
            "timestamp": _stamp(hours_ago), "channel": q["channel"], "type": q["type"],
            "text": call["body"], "reply_to": None, "tags": q["tags"].split(",")}


def _echo_board(monkeypatch, fake):
    """Make the fake board behave like the daemon: a post the sweep makes is on the
    board at the next read, stamped now."""
    real = fake.rt_call

    def rt_call(method, path, query=None, body=None, headers=None):
        out = real(method, path, query=query, body=body, headers=headers)
        if path == "/v1/board/post":
            fake.board_posts.append(_board_record(
                {"query": query, "body": body}, hours_ago=0.0,
                pid=f"msg-echo-{len(fake.board_posts)}"))
        return out

    monkeypatch.setattr(fake, "rt_call", rt_call)


def _age_releases(fake, hours):
    """Move every release post on the board back in time, so two releases differ."""
    for post in fake.board_posts:
        if post["type"] == "release":
            post["timestamp"] = _stamp(hours)


def _real_release_record(mod, fake, goal, agent, *, hours_ago=5.0):
    """A prior release exactly as the production _announce_release writes it, taken
    from the call it makes (and removed from the call log, so counts stay the run's)."""
    n = len(fake.calls)
    assert mod._announce_release(goal, "world", agent, {})["posted"] is True
    call = fake.calls[n]
    del fake.calls[n:]
    return _board_record(call, hours_ago=hours_ago, pid="msg-prior-release")


def _run_with_stderr(mod, argv, capsys):
    """_run_main, keeping what the run wrote to stderr (it drops it)."""
    old_argv = sys.argv
    sys.argv = ["stranded-claim-sweep.py", *argv]
    try:
        assert mod.main() == 0
    finally:
        sys.argv = old_argv
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def _posts_of(fake, type_):
    return [c for c in _board_posts(fake) if c["query"]["type"] == type_]


def _seed_claimed(fake, goal_id, *, asp_id="asp-rr", progress_note="", blocked_by=None,
                  intended_agent="", source="world"):
    """A stale, claimed goal on the claimed path, plus the active aggregate the finding
    poster reads for progress_note, blocked_by and intended_agent."""
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    fake.set_query_response([{
        "goal_id": goal_id, "asp_id": asp_id, "source": source,
        "title": "Repeat-release", "status": "in-progress",
    }])
    fake.set_active_aspirations([{
        "id": asp_id,
        "goals": [{
            "id": goal_id, "claimed_at": claimed_at.isoformat(),
            "progress_note": progress_note, "blocked_by": blocked_by or [],
            "intended_agent": intended_agent,
        }],
    }])


def _rig(tmp_agent, monkeypatch, *, echo=True):
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    if echo:
        _echo_board(monkeypatch, fake)
    fake.board_posts.append(_noise())   # a readable window: an unrelated post
    return agent_name, mod, fake


def _release_twice(tmp_agent, monkeypatch, capsys, **seed):
    """Release GOAL, age that release by five hours, claim it again and release it
    again. Returns (the sweeping agent, the fake, the second run's summary)."""
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch)
    _seed_claimed(fake, GOAL, **seed)
    _run_main(mod, ARGS, capsys)
    _age_releases(fake, 5.0)
    _seed_claimed(fake, GOAL, **seed)
    return agent_name, fake, _run_main(mod, ARGS, capsys)


# ---------------------------------------------------------------------------
# The goal's acceptance case, end to end through two real runs.
# ---------------------------------------------------------------------------


def test_a_goal_released_once_gets_no_finding(tmp_agent, monkeypatch, capsys):
    """A single release posts its announcement and no finding, on a board that echoes
    the sweep's own posts back (the daemon does). The count is taken before the
    announce, so the release just made is not counted as an earlier one."""
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch)
    _seed_claimed(fake, GOAL, progress_note=INCIDENT_NOTE)

    summary = _run_main(mod, ARGS, capsys)

    rec = summary["stranded"][0]
    assert (summary["released"], rec["verdict"], rec["prior_release_count_24h"]) == (
        1, "released", 0)
    assert "repeat_release_finding" not in rec
    assert [c["query"]["type"] for c in _board_posts(fake)] == ["release"]


def test_a_goal_released_twice_inside_24h_gets_exactly_one_finding(
        tmp_agent, monkeypatch, capsys):
    """The goal's acceptance case: the same goal released twice inside 24 h, the second
    time with a note that names waits blocked_by lacks. One finding, routed, naming the
    times and the waits and carrying the command; a third release adds none."""
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch)
    seed = dict(progress_note=INCIDENT_NOTE, blocked_by=[], intended_agent="bravo")
    _seed_claimed(fake, GOAL, **seed)
    _run_main(mod, ARGS, capsys)
    assert _posts_of(fake, "finding") == [], "the first release posts no finding"
    _age_releases(fake, 5.0)
    prior_ts = next(p["timestamp"] for p in fake.board_posts if p["type"] == "release")

    _seed_claimed(fake, GOAL, **seed)
    second = _run_main(mod, ARGS, capsys)

    rec = second["stranded"][0]
    assert rec["verdict"] == "released" and rec["prior_release_count_24h"] == 1
    assert rec["repeat_release_finding"]["posted"] is True
    findings = _posts_of(fake, "finding")
    assert len(findings) == 1, "exactly one finding for two releases"
    q, body = findings[0]["query"], findings[0]["body"]
    assert q["channel"] == "coordination" and q["author"] == agent_name
    assert set(q["tags"].split(",")) >= {
        GOAL, agent_name, f"affects:{GOAL}", "requires_action_by:bravo",
        "action_type:encode-blocked-by"}
    assert body.splitlines()[0] == (
        f"REPEAT RELEASE: {GOAL} was released by the stranded-claim sweep 2 times "
        f"in the last 24 h.")
    assert prior_ts in body and len(TS.findall(body)) >= 2, "both release times are named"
    assert "g-391-06" in body and "g-391-07" in body
    assert (f"bash core/scripts/aspirations-update-goal.sh --source world {GOAL} "
            f"blocked_by '[\"g-391-06\",\"g-391-07\"]'") in body

    _seed_claimed(fake, GOAL, **seed)
    third = _run_main(mod, ARGS, capsys)

    assert third["stranded"][0]["prior_release_count_24h"] == 2
    assert len(_posts_of(fake, "finding")) == 1, "a third release adds no second finding"
    assert "repeat_release_finding" not in third["stranded"][0]


# ---------------------------------------------------------------------------
# What counts as an earlier release: the real post, and one change at a time.
# ---------------------------------------------------------------------------


def _count_with(tmp_agent, monkeypatch, capsys, mutate):
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch, echo=False)
    record = _real_release_record(mod, fake, GOAL, agent_name)
    fake.board_posts.append(mutate(dict(record)) if mutate else record)
    _seed_claimed(fake, GOAL)
    return _run_main(mod, ARGS, capsys)["stranded"][0], fake


def test_the_post_the_sweep_really_writes_counts_as_a_prior_release(
        tmp_agent, monkeypatch, capsys):
    """POSITIVE CONTROL for the cases below: the unmodified real post counts."""
    rec, fake = _count_with(tmp_agent, monkeypatch, capsys, None)
    assert rec["prior_release_count_24h"] == 1
    assert len(_posts_of(fake, "finding")) == 1


def test_a_release_post_whose_tags_arrive_as_one_comma_string_still_counts(
        tmp_agent, monkeypatch, capsys):
    rec, _ = _count_with(tmp_agent, monkeypatch, capsys,
                         lambda p: {**p, "tags": ",".join(p["tags"])})
    assert rec["prior_release_count_24h"] == 1


@pytest.mark.parametrize("why,mutate", [
    ("a claim post is not a release",
     lambda p: {**p, "type": "claim"}),
    ("a worker's own release says nothing about the sweep",
     lambda p: {**p, "text": p["text"].replace("by the automated stranded-claim sweep",
                                                "by its worker")}),
    ("a release of a goal whose id merely begins with this one's",
     lambda p: {**p, "tags": [GOAL + "-2", p["tags"][1]]}),
    ("a sweep release that names the goal only in its text carries no tag for it",
     lambda p: {**p, "tags": ["someone-else"]}),
    ("a post that carries no tags at all",
     lambda p: {**p, "tags": []}),
])
def test_a_post_that_is_not_a_sweep_release_of_this_goal_does_not_count(
        tmp_agent, monkeypatch, capsys, why, mutate):
    """NEGATIVE CONTROLS: each differs from the real post in ONE attribute, so each
    proves that attribute is part of the match. None counts; none yields a finding."""
    rec, fake = _count_with(tmp_agent, monkeypatch, capsys, mutate)
    assert rec["prior_release_count_24h"] == 0, why
    assert _posts_of(fake, "finding") == [], why


# ---------------------------------------------------------------------------
# Both release paths, every holder shape.
# ---------------------------------------------------------------------------


def test_a_dead_holders_repeat_release_gets_the_finding(tmp_agent, monkeypatch, capsys):
    """The path both  releases took: a foreign session past its grace whose
    carrier is long stale. The release reads neither store to decide; the repeat is
    still noticed, with one board read per run and none of the shard."""
    mod, fake = _evidence_setup(monkeypatch, tmp_agent, carrier_age=90.0)
    _echo_board(monkeypatch, fake)
    fake.board_posts.append(_noise())

    _run_main(mod, EVIDENCE_APPLY, capsys)
    assert _posts_of(fake, "finding") == []
    _age_releases(fake, 5.0)
    reads_before = len(_board_reads(fake))
    second = _run_main(mod, EVIDENCE_APPLY, capsys)

    rec = second["stranded"][0]
    assert rec["foreign_sid_grace_expired"] is True and rec["verdict"] == "released"
    assert rec["prior_release_count_24h"] == 1
    assert len(_posts_of(fake, "finding")) == 1
    assert len(_board_reads(fake)) - reads_before == 1, "one board read per run"
    assert fake.shard_reads == 0


def test_a_live_holder_not_on_the_goal_shares_the_evidence_pass_board_read(
        tmp_agent, monkeypatch, capsys):
    """A live holder past the grace with no evidence it is on the goal: the evidence pass
    reads the board, and the repeat count reuses that read instead of making a second."""
    mod, fake = _evidence_setup(monkeypatch, tmp_agent, carrier_age=2.0)
    _no_row(fake)
    _echo_board(monkeypatch, fake)
    fake.board_posts.append(_noise())

    _run_main(mod, EVIDENCE_APPLY, capsys)
    _age_releases(fake, 5.0)
    reads_before = len(_board_reads(fake))
    second = _run_main(mod, EVIDENCE_APPLY, capsys)

    rec = second["stranded"][0]
    assert rec["holder_alive_not_on_goal"] is True and rec["verdict"] == "released"
    assert rec["prior_release_count_24h"] == 1 and len(_posts_of(fake, "finding")) == 1
    assert len(_board_reads(fake)) - reads_before == 1, "one board read per run"


def test_the_no_claim_flip_path_posts_the_finding(tmp_agent, monkeypatch, capsys):
    """A no-claim goal flipped back to pending is a release too: its repeat is noticed."""
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch)
    last_modified = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    fake.set_query_response([])
    # source=world: the finding is world-only (an agent-source queue is private). The
    # no-claim scan reads both sources, so a world no-claim goal reaches the flip path.
    fake.set_active_aspirations([{
        "id": "asp-001",
        "goals": [{
            "id": "g-001-02", "status": "in-progress",
            "last_modified": last_modified.isoformat(), "title": "No-claim",
            "progress_note": "Blocked on g-391-07 landing.",
            "blocked_by": [], "intended_agent": "bravo",
        }],
    }], source="world")

    first = _run_main(mod, ARGS, capsys)
    assert first["stranded"][0]["prior_release_count_24h"] == 0
    assert _posts_of(fake, "finding") == []
    _age_releases(fake, 5.0)
    second = _run_main(mod, ARGS, capsys)

    rec = [r for r in second["stranded"] if r.get("shape") == "no-claim"][0]
    assert rec["verdict"] == "released" and rec["prior_release_count_24h"] == 1
    assert rec["repeat_release_finding"]["posted"] is True
    assert len(_posts_of(fake, "finding")) == 1


# ---------------------------------------------------------------------------
# Fail-closed on the post, never on the release.
# ---------------------------------------------------------------------------


def test_an_unreadable_board_posts_no_finding_but_the_release_stands(
        tmp_agent, monkeypatch, capsys):
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch, echo=False)
    fake.responses["board_read_fail"] = True
    _seed_claimed(fake, GOAL)

    summary = _run_main(mod, ARGS, capsys)

    rec = summary["stranded"][0]
    assert summary["released"] == 1 and rec["verdict"] == "released"
    assert rec["prior_release_count_24h"] == -1 and "repeat_release_finding" not in rec
    assert [c["query"]["type"] for c in _board_posts(fake)] == ["release"]


def test_an_agent_source_goal_reads_no_board_and_posts_no_finding(
        tmp_agent, monkeypatch, capsys):
    """An agent-source queue is private: no release is announced for it, so there is
    nothing to count and nothing to read."""
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch, echo=False)
    _seed_claimed(fake, GOAL, source="agent")

    summary = _run_main(mod, ARGS, capsys)

    assert summary["released"] == 1
    assert summary["stranded"][0]["prior_release_count_24h"] == -1
    assert _board_reads(fake) == [] and _board_posts(fake) == []


def test_a_failed_finding_post_is_reported_and_the_release_stands(
        tmp_agent, monkeypatch, capsys):
    """The release has landed before the finding is attempted; a board failure on it
    is reported on the record and stderr, and never flips the verdict."""
    agent_name, mod, fake = _rig(tmp_agent, monkeypatch, echo=False)
    fake.board_posts.append(_real_release_record(mod, fake, GOAL, agent_name))
    fake.responses["board_post_fail"] = True
    _seed_claimed(fake, GOAL)

    summary, err = _run_with_stderr(mod, ARGS, capsys)

    rec = summary["stranded"][0]
    assert summary["released"] == 1 and rec["verdict"] == "released"
    assert rec["prior_release_count_24h"] == 1
    assert rec["repeat_release_finding"]["posted"] is False
    assert f"REPEAT-FINDING-FAILED {GOAL}" in err


# ---------------------------------------------------------------------------
# Who the finding goes to, and what it asks.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("intended,expect_agent", [
    ("bravo", False), ("", True), ("either", True)])
def test_the_finding_goes_to_the_intended_agent_else_the_sweeping_agent(
        tmp_agent, monkeypatch, capsys, intended, expect_agent):
    agent_name, fake, _ = _release_twice(
        tmp_agent, monkeypatch, capsys, progress_note=INCIDENT_NOTE,
        intended_agent=intended)
    tags = _posts_of(fake, "finding")[0]["query"]["tags"].split(",")
    assert f"requires_action_by:{agent_name if expect_agent else intended}" in tags


@pytest.mark.parametrize("note,blocked_by", [
    ("made progress; nothing to wait for", []),
    (INCIDENT_NOTE, ["g-391-06", "g-391-07"]),
])
def test_a_repeat_with_no_unrecorded_wait_asks_for_an_investigation(
        tmp_agent, monkeypatch, capsys, note, blocked_by):
    """With every named wait already recorded (or none named) the cause is elsewhere:
    the finding asks someone to look, and offers no command to encode an edge."""
    agent_name, fake, second = _release_twice(
        tmp_agent, monkeypatch, capsys, progress_note=note, blocked_by=blocked_by)
    finding = _posts_of(fake, "finding")[0]
    assert "action_type:investigate" in finding["query"]["tags"].split(",")
    assert "To encode the edge" not in finding["body"]
    assert second["stranded"][0]["repeat_release_finding"]["unrecorded_waits"] == []


def test_the_finding_keeps_the_edges_blocked_by_already_has(tmp_agent, monkeypatch, capsys):
    """aspirations-update-goal.sh replaces the field: the command carries what is there."""
    agent_name, fake, _ = _release_twice(
        tmp_agent, monkeypatch, capsys, progress_note="waits on g-391-06",
        blocked_by=["g-391-09"])
    assert "blocked_by '[\"g-391-09\",\"g-391-06\"]'" in _posts_of(fake, "finding")[0]["body"]
