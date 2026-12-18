""": apply_goal_done closes the sweep's Apply goals once their source post is done.

The rules under test (see the module docstring): D (the addressee's reply or HANDLED receipt, from a
session that is not the asker's), T (the affects target is terminal), M (a digest whose carried
triggers are all disposed). Every positive case has a negative control beside it, because a classifier
that closes everything and one that closes nothing both pass a test that only looks one way.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_apply_goal_done.py
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import apply_goal_done as agd  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv)

ROSTER = {"alpha", "bravo", "echo", "foxtrot", "zeta"}
ASKER = "11111111-aaaa-bbbb-cccc-000000000001"   # the session that wrote the source post
OTHER = "22222222-aaaa-bbbb-cccc-000000000002"   # any other session
THIRD = "33333333-aaaa-bbbb-cccc-000000000003"

ANSWER_SAMPLE = ["review-verdict", "code-review", "independent-review", "review", "correction",
                 "re-scope", "acknowledge", "answer-question", "triage-aged-triggers"]
WORK_SAMPLE = ["fix", "turn", "investigate", "disk-hygiene", "land-write", "a-verb-nobody-listed"]


def mid(n, who="bravo", day="20261125", t="100000"):
    return "msg-%s-%s-%s-%d" % (day, t, who, n)


def mk_post(m, *, tags, author="bravo", sid=ASKER, text="please act", ts="2026-11-25T10:00:00",
            typ="request", reply_to=None):
    return {"id": m, "author": author, "session_id": sid, "timestamp": ts, "channel": "coordination",
            "type": typ, "text": text, "reply_to": reply_to, "tags": list(tags)}


def mk_reply(rid, parent, *, author, sid, text="done", tags=(), ts="2026-11-25T11:00:00", typ="status"):
    return mk_post(rid, tags=tags, author=author, sid=sid, text=text, ts=ts, typ=typ, reply_to=parent)


def mk_handled(m, agent, sid, at="2026-11-25T11:30:00"):
    return {"msg_id": m, "reader_agent": agent, "reader_sid": sid, "read_at": at, "kind": "handled"}


def mk_shown(m, agent, sid, at="2026-11-25T11:30:00"):
    return {"msg_id": m, "reader_agent": agent, "reader_sid": sid, "read_at": at}


def mk_goal(gid, m, kind="review-verdict", status="candidate", priority="LOW", **extra):
    g = {"id": gid, "goal_id": gid, "source": "world", "status": status, "priority": priority,
         "title": "Apply: %s — subject (from bravo insight_trigger %s)" % (kind, m),
         "origin_signal": "insight_trigger:%s" % m, "created_at": "2026-11-25T12:00:00"}
    g.update(extra)
    return g


def write_board(tmp_path, posts=(), reads=(), archive=()):
    d = tmp_path / "board"
    d.mkdir(exist_ok=True)
    (d / "coordination-2026-11-25.jsonl").write_text("".join(json.dumps(p) + "\n" for p in posts), encoding="utf-8")
    (d / "coordination-2026-11-25-reads.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reads), encoding="utf-8")
    if archive:
        (d / "findings-archive.jsonl").write_text("".join(json.dumps(p) + "\n" for p in archive), encoding="utf-8")
    return d


def verdict_for(tmp_path, goal, posts, reads=(), status_of=None, extra_goals=(), roster=ROSTER, archive=()):
    d = write_board(tmp_path, posts, reads, archive)
    wanted = {agd.source_msg_id(goal)}
    idx = agd.load_board_index(d, wanted)
    apply_by_mid = {}
    for g in [goal, *extra_goals]:
        apply_by_mid.setdefault(agd.source_msg_id(g), []).append(g)
    return agd.classify(goal, idx, roster, status_of or (lambda _g: None), apply_by_mid)


# --- kinds and scope --------------------------------------------------------------------------

def test_kind_and_source_id_parse():
    m = mid(1)
    g = mk_goal("g-100-01", m, kind="review-verdict")
    assert agd.apply_kind(g["title"]) == "review-verdict"
    assert agd.source_msg_id(g) == m
    assert agd.is_sweep_apply_goal(g)
    # the title head is the first token after "Apply:", whatever follows it
    assert agd.apply_kind("Apply: supply/confirm - x") == "supply/confirm"
    assert agd.apply_kind("Idea: not an apply goal") is None
    # the sweep's titles since 2026-12-11 carry no provenance tail (goal-title standard)
    assert agd.apply_kind("Apply: implement") == "implement"
    assert agd.apply_kind("Apply: review-verdict — Retire the widget cache") == "review-verdict"


def test_goals_that_are_not_the_sweeps_are_out_of_scope():
    m = mid(1)
    assert not agd.is_sweep_apply_goal({"title": "Apply: the old plan", "origin_signal": "decomposition:g-1-1"})
    assert not agd.is_sweep_apply_goal({"title": "Fix a thing", "origin_signal": "insight_trigger:" + m})
    assert not agd.is_sweep_apply_goal({"title": "Apply: x", "origin_signal": "insight_trigger:not-a-msg-id"})


def test_answer_and_work_kinds():
    assert all(agd.kind_class(k) == "answer" for k in ANSWER_SAMPLE)
    assert all(agd.kind_class(k) == "work" for k in WORK_SAMPLE)


# --- rule D -------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ANSWER_SAMPLE + WORK_SAMPLE)
def test_unanswered_post_stays_open_for_every_kind(tmp_path, kind):
    """The negative control of every case below: nothing on the board means nothing closes."""
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:" + kind])
    v = verdict_for(tmp_path, mk_goal("g-100-01", m, kind=kind), [post])
    assert v["closable"] is False and v["held"] == agd.HELD_NO_EVIDENCE and v["closer"] is None


@pytest.mark.parametrize("kind", ANSWER_SAMPLE)
def test_answer_kind_closes_on_the_addressees_receipt_alone(tmp_path, kind):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:" + kind])
    v = verdict_for(tmp_path, mk_goal("g-100-01", m, kind=kind), [post], reads=[mk_handled(m, "echo", OTHER)])
    assert v["closable"] is True and v["basis"] == "disposed" and v["closer"] == "close-moot"
    assert v["evidence"][0].startswith("HANDLED by echo")


@pytest.mark.parametrize("kind", ANSWER_SAMPLE)
def test_answer_kind_closes_on_the_addressees_reply_alone(tmp_path, kind):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:" + kind])
    rep = mk_reply(mid(2, "echo"), m, author="echo", sid=OTHER, text="Moot: handled elsewhere.", tags=["moot"])
    v = verdict_for(tmp_path, mk_goal("g-100-01", m, kind=kind), [post, rep])
    assert v["closable"] is True and v["basis"] == "disposed"
    assert v["evidence"][0].startswith("reply %s by echo" % rep["id"])


@pytest.mark.parametrize("kind", WORK_SAMPLE)
def test_work_kind_needs_both_a_reply_and_a_receipt(tmp_path, kind):
    """An acknowledgment alone does not show a fix, a run or a placement done."""
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:" + kind])
    rep = mk_reply(mid(2, "echo"), m, author="echo", sid=OTHER, text="Done.")
    goal = mk_goal("g-100-01", m, kind=kind)
    only_reply = verdict_for(tmp_path, goal, [post, rep])
    only_receipt = verdict_for(tmp_path, goal, [post], reads=[mk_handled(m, "echo", OTHER)])
    both = verdict_for(tmp_path, goal, [post, rep], reads=[mk_handled(m, "echo", OTHER)])
    assert only_reply["held"] == agd.HELD_NEEDS_BOTH and not only_reply["closable"]
    assert only_receipt["held"] == agd.HELD_NEEDS_BOTH and not only_receipt["closable"]
    assert both["closable"] is True and both["basis"] == "disposed"


def test_a_shown_receipt_is_not_a_handled_receipt(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:review-verdict"])
    v = verdict_for(tmp_path, mk_goal("g-100-01", m), [post], reads=[mk_shown(m, "echo", OTHER)])
    assert v["closable"] is False and v["held"] == agd.HELD_NO_EVIDENCE


def test_the_askers_own_session_never_disposes_of_its_own_post(tmp_path):
    m = mid(1)
    post = mk_post(m, author="bravo", sid=ASKER, tags=["requires_action_by:bravo", "action_type:review-verdict"])
    rep = mk_reply(mid(2, "bravo"), m, author="bravo", sid=ASKER, text="addendum")
    v = verdict_for(tmp_path, mk_goal("g-100-01", m), [post, rep], reads=[mk_handled(m, "bravo", ASKER)])
    assert v["closable"] is False and v["held"] == agd.HELD_NO_EVIDENCE


def test_the_same_agent_from_another_session_does_dispose(tmp_path):
    """A worker Body's post, answered by its agent's other session, is answered."""
    m = mid(1, "alpha")
    post = mk_post(m, author="alpha", sid=ASKER, tags=["requires_action_by:alpha-65bae53a", "action_type:review-verdict"])
    v = verdict_for(tmp_path, mk_goal("g-100-01", m), [post], reads=[mk_handled(m, "alpha", OTHER)])
    assert v["closable"] is True
    # and a session-less receipt falls back to the agent name, so alpha cannot dispose of alpha's post
    no_sid = verdict_for(tmp_path, mk_goal("g-100-01", m), [post], reads=[mk_handled(m, "alpha", "")])
    assert no_sid["closable"] is False


def test_a_concrete_addressee_must_be_the_one_that_disposed(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:review-verdict"])
    v = verdict_for(tmp_path, mk_goal("g-100-01", m), [post], reads=[mk_handled(m, "foxtrot", OTHER)])
    assert v["closable"] is False and v["held"] == agd.HELD_OTHER_AGENT


def test_every_concrete_addressee_must_dispose(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "requires_action_by:zeta", "action_type:review-verdict"])
    goal = mk_goal("g-100-01", m)
    one = verdict_for(tmp_path, goal, [post], reads=[mk_handled(m, "echo", OTHER)])
    both = verdict_for(tmp_path, goal, [post], reads=[mk_handled(m, "echo", OTHER), mk_handled(m, "zeta", THIRD)])
    assert one["held"] == agd.HELD_PARTIAL and not one["closable"]
    assert both["closable"] is True


def test_a_role_addressee_is_satisfied_by_any_non_asker_session(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:review-seat", "requires_action_by:g-100-02-holder",
                            "action_type:review-verdict"])
    goal = mk_goal("g-100-01", m)
    by_other = verdict_for(tmp_path, goal, [post], reads=[mk_handled(m, "foxtrot", OTHER)])
    by_asker = verdict_for(tmp_path, goal, [post], reads=[mk_handled(m, "bravo", ASKER)])
    assert by_other["closable"] is True
    assert by_asker["closable"] is False and by_asker["held"] == agd.HELD_NO_EVIDENCE


@pytest.mark.parametrize("tag,kind,agent", [
    ("alpha", "agent", "alpha"), ("ALPHA@other-deployment", "agent", "alpha"),
    ("alpha-65bae53a", "agent", "alpha"), ("alpha-reducer", "agent", "alpha"), ("alpha-desktop-seat", "agent", "alpha"),
    ("review-seat", "role", None), ("g-100-02-holder", "role", None), ("independent-reviewer", "role", None),
    # not role-shaped, so a NAMED agent whose own disposition is required, on the roster or not
    ("qq-65bae53a", "agent", "qq"), ("outsider", "agent", "outsider"), ("outsider@other-deployment", "agent", "outsider"),
])
def test_addressee_resolution(tag, kind, agent):
    out = agd.addressees_of({"tags": ["requires_action_by:" + tag]}, ROSTER)
    assert out == [{"kind": kind, "agent": agent, "tag": tag}]


def test_an_off_roster_name_must_dispose_for_itself(tmp_path):
    """A peer deployment's agent posts unqualified, so a bare name off this roster is a named agent,
    not a role that any other session can answer for."""
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:outsider", "action_type:review-verdict"])
    goal = mk_goal("g-100-01", m)
    stand_in = mk_reply(mid(2, "foxtrot"), m, author="foxtrot", sid=OTHER, text="I read this; nothing from me.")
    by_other = verdict_for(tmp_path, goal, [post, stand_in], reads=[mk_handled(m, "foxtrot", OTHER)])
    assert by_other["closable"] is False and by_other["held"] == agd.HELD_OTHER_AGENT
    own = mk_reply(mid(3, "outsider"), m, author="outsider", sid=THIRD, text="Answered.")
    assert verdict_for(tmp_path, goal, [post, stand_in, own])["closable"] is True     # control
    assert verdict_for(tmp_path, goal, [post], reads=[mk_handled(m, "outsider", THIRD)])["closable"] is True


def test_a_reply_that_re_asks_the_addressee_is_not_a_disposition(tmp_path):
    """A follow-up ask to the same addressee, and the receipt its author wrote by replying, answer nothing."""
    goal_for = lambda m: mk_goal("g-100-01", m)
    # a named addressee: the other agent's reply asks echo again
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:review-verdict"])
    again = mk_reply(mid(2, "foxtrot"), m, author="foxtrot", sid=OTHER, text="Still waiting on you.",
                     tags=["requires_action_by:echo"])
    v = verdict_for(tmp_path, goal_for(m), [post, again], reads=[mk_handled(m, "foxtrot", OTHER)])
    assert v["closable"] is False
    # a role addressee: any non-asker session would do, but not one that is asking the role again
    m2 = mid(3)
    post2 = mk_post(m2, tags=["requires_action_by:review-seat", "action_type:review-verdict"])
    again2 = mk_reply(mid(4, "foxtrot"), m2, author="foxtrot", sid=OTHER, text="Ping.",
                      tags=["requires_action_by:review-seat"])
    v2 = verdict_for(tmp_path, goal_for(m2), [post2, again2], reads=[mk_handled(m2, "foxtrot", OTHER)])
    assert v2["closable"] is False and v2["held"] == agd.HELD_NO_EVIDENCE
    # controls: the same reply asking someone ELSE is an answer, and so is a separate session's own receipt
    answer = mk_reply(mid(5, "foxtrot"), m2, author="foxtrot", sid=OTHER, text="Verdict: fine.",
                      tags=["requires_action_by:bravo"])
    assert verdict_for(tmp_path, goal_for(m2), [post2, answer], reads=[mk_handled(m2, "foxtrot", OTHER)])["closable"] is True
    assert verdict_for(tmp_path, goal_for(m2), [post2, again2], reads=[mk_handled(m2, "zeta", THIRD)])["closable"] is True


def test_a_reply_that_names_this_goal_is_a_pointer_not_a_disposition(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:review-verdict"])
    goal = mk_goal("g-100-01", m)
    pointer = mk_reply(mid(2, "echo"), m, author="echo", sid=OTHER, text="Tracked as g-100-01.")
    elsewhere = mk_reply(mid(3, "echo"), m, author="echo", sid=OTHER, text="Tracked as g-100-99.")
    assert verdict_for(tmp_path, goal, [post, pointer])["closable"] is False
    assert verdict_for(tmp_path, goal, [post, elsewhere])["closable"] is True


# --- rule T -------------------------------------------------------------------------------------

def test_a_terminal_affects_target_closes_and_a_live_or_unknown_one_does_not(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:correction", "affects:g-200-01"])
    goal = mk_goal("g-100-01", m, kind="correction")
    for terminal in ("completed", "skipped", "expired", "decomposed", "superseded"):
        v = verdict_for(tmp_path, goal, [post], status_of=lambda g, s=terminal: s)
        assert v["closable"] and v["basis"] == "target-terminal", terminal
        assert v["evidence"] == ["affects g-200-01 is %s" % terminal]
    for live in ("pending", "in-progress", "candidate", "blocked", None):
        v = verdict_for(tmp_path, goal, [post], status_of=lambda g, s=live: s)
        assert not v["closable"] and v["held"] == agd.HELD_NO_EVIDENCE, live


# --- rule M -------------------------------------------------------------------------------------

def _digest(tmp_path, carried, *, extra_posts=(), reads=(), extra_goals=(), status_of=None, digest_tags=None):
    d = mid(9, "alpha")
    tags = ["requires_action_by:echo", "action_type:triage-aged-triggers"]
    tags += digest_tags if digest_tags is not None else [agd.OOW_TAG_PREFIX + c for c in carried]
    post = mk_post(d, author="alpha", tags=tags)
    goal = mk_goal("g-100-09", d, kind="triage-aged-triggers")
    return verdict_for(tmp_path, goal, [post, *extra_posts], reads=reads, extra_goals=extra_goals,
                       status_of=status_of) if not extra_posts else _digest_with(tmp_path, goal, post, extra_posts, reads, extra_goals, status_of)


def _digest_with(tmp_path, goal, post, extra_posts, reads, extra_goals, status_of):
    board = write_board(tmp_path, [post, *extra_posts], reads)
    wanted = {agd.source_msg_id(goal)} | set(agd.carried_ids(post))
    idx = agd.load_board_index(board, wanted)
    apply_by_mid = {}
    for g in [goal, *extra_goals]:
        apply_by_mid.setdefault(agd.source_msg_id(g), []).append(g)
    return agd.classify(goal, idx, ROSTER, status_of or (lambda _g: None), apply_by_mid)


def test_a_digest_closes_when_every_carried_trigger_is_disposed(tmp_path):
    c1, c2, c3 = mid(11, "foxtrot"), mid(12, "foxtrot"), mid(13, "foxtrot")
    p2 = mk_post(c2, author="foxtrot", tags=["requires_action_by:echo", "action_type:fix"])
    p3 = mk_post(c3, author="foxtrot", tags=["requires_action_by:echo", "action_type:fix", "affects:g-200-05"])
    work_filed = mk_goal("g-100-11", c1, kind="fix", status="completed")      # c1: its work was filed
    v = _digest(tmp_path, [c1, c2, c3], extra_posts=[p2, p3], reads=[mk_handled(c2, "echo", OTHER)],   # c2: disposed
                extra_goals=[work_filed], status_of=lambda g: "completed" if g == "g-200-05" else None)   # c3: target terminal
    assert v["closable"] is True and v["basis"] == "digest-members", v
    assert "3 of 3 carried triggers disposed" in v["evidence"][0]


def test_a_digest_with_one_undisposed_member_stays_open(tmp_path):
    c1, c2 = mid(11, "foxtrot"), mid(12, "foxtrot")
    p1 = mk_post(c1, author="foxtrot", tags=["requires_action_by:echo", "action_type:fix"])
    p2 = mk_post(c2, author="foxtrot", tags=["requires_action_by:echo", "action_type:fix"])
    v = _digest(tmp_path, [c1, c2], extra_posts=[p1, p2], reads=[mk_handled(c1, "echo", OTHER)])
    assert not v["closable"] and v["held"] == agd.HELD_DIGEST_OPEN


def test_a_digest_whose_carried_post_is_not_on_the_board_stays_open(tmp_path):
    c1 = mid(11, "foxtrot")
    p_other = mk_post(mid(50, "foxtrot"), author="foxtrot", tags=["requires_action_by:echo", "action_type:fix"])
    v = _digest(tmp_path, [c1], extra_posts=[p_other])
    assert not v["closable"] and v["held"] == agd.HELD_DIGEST_OPEN


def test_a_digest_that_carries_nothing_is_never_closed_by_members(tmp_path):
    v = _digest(tmp_path, [], digest_tags=[])
    assert not v["closable"] and v["held"] == agd.HELD_NO_EVIDENCE


def test_a_digest_answered_by_its_addressee_closes_by_rule_d(tmp_path):
    d = mid(9, "alpha")
    post = mk_post(d, author="alpha", tags=["requires_action_by:echo", "action_type:triage-aged-triggers",
                                            agd.OOW_TAG_PREFIX + mid(11, "foxtrot")])
    rep = mk_reply(mid(2, "echo"), d, author="echo", sid=OTHER, text="Moot: processed earlier.", tags=["moot"])
    v = verdict_for(tmp_path, mk_goal("g-100-09", d, kind="triage-aged-triggers"), [post, rep])
    assert v["closable"] and v["basis"] == "disposed"


# --- what is never touched ------------------------------------------------------------------------

def test_held_goals_are_never_closable_even_with_evidence(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:review-verdict"])
    reads = [mk_handled(m, "echo", OTHER)]
    cases = {
        agd.HELD_CLAIMED: mk_goal("g-100-01", m, status="candidate", claimed_by="alpha"),
        "in-progress": mk_goal("g-100-01", m, status="in-progress"),
        agd.HELD_PROTECTED: mk_goal("g-100-01", m, protect_class="prod-health"),
        agd.HELD_HIGH_PENDING: mk_goal("g-100-01", m, status="pending", priority="HIGH"),
    }
    for expect, goal in cases.items():
        v = verdict_for(tmp_path, goal, [post], reads=reads)
        assert v["closable"] is False and v["closer"] is None, expect
        assert v["held"] == (agd.HELD_CLAIMED if expect == "in-progress" else expect)
    # control: the same evidence on a plain candidate closes
    assert verdict_for(tmp_path, mk_goal("g-100-01", m), [post], reads=reads)["closable"] is True


def test_a_goal_whose_source_post_is_not_on_the_board_is_held(tmp_path):
    m = mid(1)
    v = verdict_for(tmp_path, mk_goal("g-100-01", m), [mk_post(mid(7), tags=["requires_action_by:echo"])])
    assert v["held"] == agd.HELD_NO_POST and not v["closable"]


def test_closer_follows_status(tmp_path):
    m = mid(1)
    post = mk_post(m, tags=["requires_action_by:echo", "action_type:review-verdict"])
    reads = [mk_handled(m, "echo", OTHER)]
    assert verdict_for(tmp_path, mk_goal("g-100-01", m, status="candidate"), [post], reads=reads)["closer"] == "close-moot"
    assert verdict_for(tmp_path, mk_goal("g-100-01", m, status="pending"), [post], reads=reads)["closer"] == "demote+close-moot"


# --- the board reader -------------------------------------------------------------------------------

def test_board_scan_survives_garbage_and_a_missing_final_newline(tmp_path):
    m = mid(1)
    d = tmp_path / "board"
    d.mkdir()
    post = json.dumps(mk_post(m, tags=["requires_action_by:echo"]))
    rep = json.dumps(mk_reply(mid(2, "echo"), m, author="echo", sid=OTHER))
    (d / "coordination-2026-11-25.jsonl").write_text(
        "not json at all " + m + "\n[1, 2]\n" + '{"id": "' + m + '", broken\n' + post + "\n" + rep, encoding="utf-8")  # no final \n
    idx = agd.load_board_index(d, {m})
    assert m in idx.posts and mid(2, "echo") in idx.replies[m]


def test_archive_is_read_only_when_a_post_is_missing_live(tmp_path):
    m_live, m_old = mid(1), mid(2)
    live = mk_post(m_live, tags=["requires_action_by:echo"])
    old = mk_post(m_old, tags=["requires_action_by:echo"])
    d = write_board(tmp_path, [live], archive=[old])
    only_live = agd.load_board_index(d, {m_live})
    assert m_live in only_live.posts and only_live.archive_scanned is False
    both = agd.load_board_index(d, {m_live, m_old})
    assert m_old in both.posts and both.archive_scanned is True
    never = agd.load_board_index(d, {m_old}, archive="never")
    assert m_old not in never.posts


# --- the close ----------------------------------------------------------------------------------------

class Runner:
    def __init__(self, rc=0, fail_on=None):
        self.calls, self.rc, self.fail_on = [], rc, fail_on

    def __call__(self, argv):
        self.calls.append(argv)
        script = argv[1].rsplit("/", 1)[-1]
        return (self.fail_on[script] if self.fail_on and script in self.fail_on else self.rc), "out"


def _slate_verdict(closer="close-moot", gid="g-100-01"):
    return {"goal_id": gid, "status": "candidate", "kind": "review-verdict", "msg_id": mid(1), "basis": "disposed",
            "evidence": ["HANDLED by echo at t (session 22222222, not the asker's)"], "channel": "c.jsonl", "closer": closer}


def test_a_candidate_closes_through_groom_close_moot_only():
    r = Runner()
    out = agd.close_goal(_slate_verdict(), r)
    assert out["ok"] and out["stage"] == "close-moot" and len(r.calls) == 1
    argv = r.calls[0]
    assert argv[0] == BASH and argv[1] == "core/scripts/groom-verdict.sh"
    assert argv[argv.index("--verdict") + 1] == "close-moot" and argv[argv.index("--source") + 1] == "world"
    assert argv[argv.index("--goal") + 1] == "g-100-01"
    assert "Apply self-close" in argv[argv.index("--evidence") + 1]
    assert not any("update-goal" in a or "complete-by" in a for a in argv)   # never a status write


def test_a_pending_goal_is_parked_first_then_closed():
    r = Runner()
    out = agd.close_goal(_slate_verdict("demote+close-moot"), r)
    assert out["ok"] and [c[1].rsplit("/", 1)[-1] for c in r.calls] == ["groom-demote.sh", "groom-verdict.sh"]


def test_a_refused_demote_stops_before_the_close():
    r = Runner(fail_on={"groom-demote.sh": 6})
    out = agd.close_goal(_slate_verdict("demote+close-moot"), r)
    assert out["ok"] is False and out["stage"] == "demote" and len(r.calls) == 1


def test_exit_7_is_a_landed_close_with_an_unconfirmed_follow_up():
    out = agd.close_goal(_slate_verdict(), Runner(rc=7))
    assert out["ok"] is True and out["partial"] is True
    assert agd.close_goal(_slate_verdict(), Runner(rc=4))["ok"] is False   # 4 = stale: not a close


def test_the_evidence_note_names_rule_post_and_evidence_and_no_address():
    v = _slate_verdict()
    note = agd.evidence_note(v)
    assert note.startswith("Apply self-close (g-353-13636): disposed.")
    assert mid(1) in note and "HANDLED by echo" in note and "review-verdict" in note
    assert "@" not in note and len(note) <= 900


def test_receipt_holds_the_pre_close_records_and_reads_back(tmp_path):
    goals = {"g-100-01": mk_goal("g-100-01", mid(1)), "g-100-02": mk_goal("g-100-02", mid(2))}
    slate = [_slate_verdict(gid="g-100-01"), _slate_verdict(gid="g-100-02")]
    root = agd.write_receipt(slate, goals, tmp_path / "receipts", now=datetime(2026, 12, 3, 10, 0, 0))
    receipt = json.loads((root / "RECEIPT.json").read_text(encoding="utf-8"))
    body = (root / "goals-before.jsonl").read_bytes()
    assert receipt["count"] == 2 and receipt["bytes"] == len(body)
    assert receipt["sha256"] == hashlib.sha256(body).hexdigest()
    assert [json.loads(line)["id"] for line in body.splitlines()] == ["g-100-01", "g-100-02"]
    assert "restore" in receipt and receipt["goal_ids"] == ["g-100-01", "g-100-02"]


def test_a_receipt_that_does_not_read_back_blocks_the_closes(tmp_path, monkeypatch):
    goals = {"g-100-01": mk_goal("g-100-01", mid(1))}
    monkeypatch.setattr(agd.Path, "read_bytes", lambda self: b"corrupt")
    with pytest.raises(RuntimeError, match="read-back disagrees"):
        agd.write_receipt([_slate_verdict()], goals, tmp_path / "receipts")


# --- the pass -------------------------------------------------------------------------------------------

def _world(tmp_path):
    """Three candidates: two answered by their addressee, one not; plus a finished goal that must be ignored."""
    posts, reads, goals = [], [], []
    for n, answered in ((1, True), (2, True), (3, False)):
        m = mid(n)
        posts.append(mk_post(m, tags=["requires_action_by:echo", "action_type:review-verdict"]))
        goals.append(mk_goal("g-100-0%d" % n, m))
        if answered:
            reads.append(mk_handled(m, "echo", OTHER))
    done = mid(4)
    posts.append(mk_post(done, tags=["requires_action_by:echo", "action_type:review-verdict"]))
    goals.append(mk_goal("g-100-04", done, status="skipped"))
    board = write_board(tmp_path, posts, reads)

    def query(params):
        if "title_contains" in params:
            return goals
        gid = params.get("goal_field_value")
        return [g for g in goals if g["id"] == gid]
    return board, goals, query


def test_a_dry_run_reads_everything_and_writes_nothing(tmp_path):
    board, _goals, query = _world(tmp_path)

    def forbidden(_argv):
        raise AssertionError("a dry run made a close")
    out = agd.self_close_pass(dry_run=True, board_dir=board, receipt_root=tmp_path / "receipts", query=query,
                              runner=forbidden, roster=ROSTER)
    assert out["mode"] == "dry-run" and out["considered"] == 3 and out["closable"] == 2 and out["closed"] == 0
    assert out["held"] == {agd.HELD_NO_EVIDENCE: 1}
    assert not (tmp_path / "receipts").exists()


def test_an_apply_pass_writes_the_receipt_before_the_first_close_and_honours_the_cap(tmp_path):
    board, _goals, query = _world(tmp_path)
    seen = {}

    def runner(argv):
        receipts = list((tmp_path / "receipts").glob("apply-self-close-*"))
        seen.setdefault("receipt_existed_at_first_close", bool(receipts and (receipts[0] / "RECEIPT.json").is_file()))
        seen.setdefault("calls", []).append(argv)
        return 0, "ok"

    out = agd.self_close_pass(dry_run=False, cap=1, board_dir=board, receipt_root=tmp_path / "receipts", query=query,
                              runner=runner, roster=ROSTER, now=datetime(2026, 12, 3, 10, 0, 0))
    assert seen["receipt_existed_at_first_close"] is True
    assert out["closed"] == 1 and out["failed"] == 0 and len(seen["calls"]) == 1
    assert out["closable"] == 2 and out["closable_over_cap"] == 1 and out["held"][agd.HELD_CAP] == 1
    receipt = json.loads((Path(out["receipt"]) / "RECEIPT.json").read_text(encoding="utf-8"))
    assert receipt["count"] == 1 and receipt["goal_ids"] == ["g-100-01"]
    assert json.loads((Path(out["receipt"]) / "outcomes.json").read_text(encoding="utf-8"))[0]["ok"] is True


def test_one_failed_close_does_not_strand_the_rest(tmp_path):
    board, _goals, query = _world(tmp_path)
    calls = []

    def runner(argv):
        calls.append(argv)
        return (1, "boom") if "g-100-01" in argv else (0, "ok")

    out = agd.self_close_pass(dry_run=False, cap=10, board_dir=board, receipt_root=tmp_path / "receipts", query=query,
                              runner=runner, roster=ROSTER)
    assert len(calls) == 2 and out["closed"] == 1 and out["failed"] == 1


def test_a_budget_stops_new_closes_but_the_first_always_starts(tmp_path):
    board, _goals, query = _world(tmp_path)
    calls = []

    def runner(argv):
        calls.append(argv)
        return 0, "ok"

    spent = agd.self_close_pass(dry_run=False, cap=10, budget_s=0, board_dir=board,
                                receipt_root=tmp_path / "r1", query=query, runner=runner, roster=ROSTER)
    assert len(calls) == 1 and spent["closed"] == 1 and spent["not_attempted"] == 1 and spent["failed"] == 0
    receipt = json.loads((Path(spent["receipt"]) / "RECEIPT.json").read_text(encoding="utf-8"))
    assert receipt["count"] == 2, "the receipt covers every goal the pass planned, so a later close is archived"
    calls.clear()
    roomy = agd.self_close_pass(dry_run=False, cap=10, budget_s=3600, board_dir=board,
                                receipt_root=tmp_path / "r2", query=query, runner=runner, roster=ROSTER)
    assert len(calls) == 2 and roomy["closed"] == 2 and roomy["not_attempted"] == 0
    calls.clear()
    unbounded = agd.self_close_pass(dry_run=False, cap=10, board_dir=board,
                                    receipt_root=tmp_path / "r3", query=query, runner=runner, roster=ROSTER)
    assert len(calls) == 2 and unbounded["budget_s"] is None and unbounded["not_attempted"] == 0


def test_cli_budget_flag_reaches_the_pass_and_the_summary_line(tmp_path, monkeypatch, capsys):
    board, _goals, query = _world(tmp_path)
    runner = Runner()
    monkeypatch.setattr(agd, "_rt_query", query)
    monkeypatch.setattr(agd, "default_roster", lambda: ROSTER)
    monkeypatch.setattr(agd, "default_board_dir", lambda: board)
    monkeypatch.setattr(agd, "default_receipt_root", lambda: tmp_path / "receipts")
    monkeypatch.setattr(agd, "default_runner", runner)
    assert agd.main(["--apply", "--budget-s", "0"]) == 0
    out = capsys.readouterr().out
    assert "closed=1 failed=0 not_attempted=1" in out and len(runner.calls) == 1


def test_a_pass_with_nothing_closable_writes_no_receipt(tmp_path):
    board = write_board(tmp_path, [mk_post(mid(1), tags=["requires_action_by:echo", "action_type:review-verdict"])])
    goals = [mk_goal("g-100-01", mid(1))]
    out = agd.self_close_pass(dry_run=False, board_dir=board, receipt_root=tmp_path / "receipts",
                              query=lambda p: goals, runner=lambda a: (_ for _ in ()).throw(AssertionError("closed")),
                              roster=ROSTER)
    assert out["closable"] == 0 and out["receipt"] is None and not (tmp_path / "receipts").exists()


def test_summarize_counts_by_kind_class_and_held_reason(tmp_path):
    board, _goals, query = _world(tmp_path)
    out = agd.self_close_pass(dry_run=True, board_dir=board, query=query, roster=ROSTER)
    assert out["by_kind"] == {"review-verdict": 2} and out["by_class"] == {"answer": 2}
    assert out["by_basis"] == {"disposed": 2} and out["by_status"] == {"candidate": 3}


def test_cli_dry_run_then_apply(tmp_path, monkeypatch, capsys):
    board, _goals, query = _world(tmp_path)
    monkeypatch.setattr(agd, "_rt_query", query)
    monkeypatch.setattr(agd, "default_roster", lambda: ROSTER)
    monkeypatch.setattr(agd, "default_board_dir", lambda: board)
    monkeypatch.setattr(agd, "default_receipt_root", lambda: tmp_path / "receipts")
    runner = Runner()
    monkeypatch.setattr(agd, "default_runner", runner)
    assert agd.main(["--json"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["mode"] == "dry-run" and dry["closable"] == 2 and not runner.calls
    assert agd.main(["--apply", "--cap", "5"]) == 0
    out = capsys.readouterr().out
    assert "mode=apply" in out and "closed=2" in out and len(runner.calls) == 2
    runner_bad = Runner(rc=1)
    monkeypatch.setattr(agd, "default_runner", runner_bad)
    assert agd.main(["--apply", "--goal", "g-100-01"]) == 1   # a failed close is a non-zero exit


def test_two_passes_in_one_second_get_distinct_receipts(tmp_path):
    """The directory is named to the second; a second pass in that second must not collide or overwrite."""
    goals = {"g-100-01": mk_goal("g-100-01", mid(1))}
    when = datetime(2026, 12, 3, 10, 0, 0)
    first = agd.write_receipt([_slate_verdict()], goals, tmp_path / "receipts", now=when)
    second = agd.write_receipt([_slate_verdict()], goals, tmp_path / "receipts", now=when)
    third = agd.write_receipt([_slate_verdict()], goals, tmp_path / "receipts", now=when)
    assert len({first, second, third}) == 3
    assert [p.name for p in (first, second, third)] == [
        "apply-self-close-20261203T100000", "apply-self-close-20261203T100000-2", "apply-self-close-20261203T100000-3"]
    for p in (first, second, third):   # each one is whole, and the first was not overwritten
        assert json.loads((p / "RECEIPT.json").read_text(encoding="utf-8"))["count"] == 1


def test_an_unwritable_receipt_root_blocks_every_close_and_exits_1(tmp_path, monkeypatch, capsys):
    board, _goals, query = _world(tmp_path)
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("a file where the receipt root should be", encoding="utf-8")
    runner = Runner()
    monkeypatch.setattr(agd, "_rt_query", query)
    monkeypatch.setattr(agd, "default_roster", lambda: ROSTER)
    monkeypatch.setattr(agd, "default_board_dir", lambda: board)
    monkeypatch.setattr(agd, "default_receipt_root", lambda: blocker / "receipts")
    monkeypatch.setattr(agd, "default_runner", runner)
    rc = agd.main(["--apply"])
    err = capsys.readouterr().err
    assert rc == 1 and not runner.calls, "no close may follow a receipt that could not be written"
    assert "pre-close archive failed" in err and "could not read the board" not in err


def test_cli_exit_3_when_the_queue_cannot_be_read(monkeypatch, capsys):
    def broken(_params):
        raise RuntimeError("daemon unreachable")
    monkeypatch.setattr(agd, "_rt_query", broken)
    assert agd.main([]) == 3
    assert "could not read" in capsys.readouterr().err


# --- the sweep wiring ---------------------------------------------------------------------------------------

SWEEP_PATH = CORE_SCRIPTS / "insight-trigger-sweep.py"
_spec = importlib.util.spec_from_file_location("its_self_close", SWEEP_PATH)
its = importlib.util.module_from_spec(_spec)
sys.modules["its_self_close"] = its
_spec.loader.exec_module(its)


@pytest.fixture
def sweep(monkeypatch, tmp_path):
    """The conservation suite's sandbox shape: an empty board and queue, no live paths."""
    world = tmp_path / "world"
    (world / "board").mkdir(parents=True)
    agents = tmp_path / "agents"
    (agents / "zeta-test").mkdir(parents=True)
    (agents / "zeta-test" / "aspirations.jsonl").write_text("", encoding="utf-8")
    (world / "aspirations.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(its, "WORLD_ASPS", world / "aspirations.jsonl")
    monkeypatch.setattr(its, "SWEEP_LOCK", tmp_path / "insight-trigger-sweep.lock")
    monkeypatch.setattr(its, "BOARD_DIR", world / "board")
    monkeypatch.setattr(its, "_agents_root", lambda: agents)
    monkeypatch.setattr(its, "ENV_REGISTRY_DIR", tmp_path / "no-environments")
    monkeypatch.setattr(its, "_self_env", lambda: "test-env")
    monkeypatch.setattr(its, "_local_roster", lambda: (set(), "empty"))
    calls = []

    def fake_pass(**kw):
        calls.append(kw)
        return {"mode": "apply", "considered": 4, "closable": 2, "closed": 2, "failed": 0, "slate": [{"goal_id": "g-1-1"}],
                "receipt": "/r/apply-self-close-x"}
    monkeypatch.setattr(agd, "self_close_pass", fake_pass)
    return calls


def _run_sweep(argv, capsys):
    saved = sys.argv
    sys.argv = ["insight-trigger-sweep.py"] + argv
    try:
        rc = its.main()
    finally:
        sys.argv = saved
    return rc, capsys.readouterr().out


def test_sweep_runs_the_lane_only_when_asked_and_live(sweep, capsys):
    rc, out = _run_sweep(["--json"], capsys)                            # a direct call: lane off
    assert rc == 0 and json.loads(out)["self_close"]["mode"] == "off" and sweep == []
    rc, out = _run_sweep(["--json", "--self-close", "--dry-run"], capsys)   # prime's dry run: lane skipped
    assert json.loads(out)["self_close"]["mode"] == "skipped-dry-run" and sweep == []
    rc, out = _run_sweep(["--json", "--self-close"], capsys)            # the wrapper's live tick
    summary = json.loads(out)
    assert rc == 0 and len(sweep) == 1 and sweep[0] == {
        "dry_run": False, "cap": its.SELF_CLOSE_CAP_PER_RUN, "budget_s": its.SELF_CLOSE_BUDGET_S}
    assert 0 < its.SELF_CLOSE_BUDGET_S < 120, "a tick must stay inside a default tool timeout"
    assert summary["self_close"]["closed"] == 2 and "slate" not in summary["self_close"]
    assert summary["conservation"]["holds"] is True       # the lane is not a conservation term
    assert "self_close" not in summary["conservation"]["terms"]


def test_sweep_prints_a_self_close_line_and_survives_a_failing_lane(sweep, capsys, monkeypatch):
    rc, out = _run_sweep(["--self-close"], capsys)
    assert rc == 0 and "self-close: mode=apply considered=4 closable=2 closed=2 failed=0 receipt=/r/apply-self-close-x" in out

    monkeypatch.setattr(agd, "self_close_pass", lambda **kw: {
        "mode": "apply", "considered": 9, "closable": 9, "closed": 1, "failed": 0, "not_attempted": 3})
    rc, out = _run_sweep(["--self-close"], capsys)
    assert rc == 0 and "closed=1 failed=0 not_attempted=3" in out

    def boom(**_kw):
        raise RuntimeError("daemon unreachable")
    monkeypatch.setattr(agd, "self_close_pass", boom)
    rc, out = _run_sweep(["--self-close"], capsys)
    assert rc == 0, "a failing lane must not fail the filing lane"
    assert "self-close: mode=failed" in out and "daemon unreachable" in out


def test_wrapper_passes_the_flag():
    text = (CORE_SCRIPTS / "insight-trigger-sweep.sh").read_text(encoding="utf-8")
    assert 'insight-trigger-sweep.py" --self-close "$@"' in text


# --- rule M reads what a survivor absorbed, not only its own post (, foxtrot's note 1) ----------------

def _digest_carrying(tmp_path, own, progress_note, *, extra_posts=(), reads=(), extra_goals=()):
    """A digest goal whose own post carries `own` and whose progress_note records what was merged or folded in."""
    d = mid(9, "alpha")
    post = mk_post(d, author="alpha", tags=["requires_action_by:echo", "action_type:triage-aged-triggers"]
                   + [agd.OOW_TAG_PREFIX + c for c in own])
    goal = mk_goal("g-100-09", d, kind="triage-aged-triggers", progress_note=progress_note)
    board = write_board(tmp_path, [post, *extra_posts], reads)
    idx = agd.collect_index([goal], board)            # the real index build, which must load the merged ids too
    apply_by_mid = {}
    for g in [goal, *extra_goals]:
        apply_by_mid.setdefault(agd.source_msg_id(g), []).append(g)
    return agd.classify(goal, idx, ROSTER, lambda _g: None, apply_by_mid)


def _groom_merge_note(*triggers):
    listing = "; ".join("%s action=fix severity=informs age=25.6h" % t for t in triggers)
    return ("MERGED IN by grooming (2026-12-12T19:16:03): candidate g-100-02 (Apply: triage-aged-triggers) folds "
            "into this goal. Evidence: Same holder echo (id overlap measured across the holder's digests: 0): "
            "%s. Folding keeps them on the survivor. Not closed as moot.\nAuto-signed: test\n"
            "[appended:groom-merge-g-100-02]" % listing)


def _open_post(m):
    return mk_post(m, author="foxtrot", tags=["requires_action_by:echo", "action_type:fix"])


def test_a_digest_that_absorbed_another_stays_open_while_a_merged_in_trigger_is_undisposed(tmp_path):
    """The measured failure:  closed on '1 of 1 carried triggers disposed' while holding 25 more."""
    own, merged = mid(11, "foxtrot"), mid(12, "foxtrot")
    posts = [_open_post(own), _open_post(merged)]
    reads = [mk_handled(own, "echo", OTHER)]                          # only its own post's trigger is answered
    held = _digest_carrying(tmp_path, [own], _groom_merge_note(merged), extra_posts=posts, reads=reads)
    assert not held["closable"] and held["held"] == agd.HELD_DIGEST_OPEN
    # the control: the same digest with no merged-in note is closed on its own member, as before
    alone = _digest_carrying(tmp_path, [own], "", extra_posts=posts, reads=reads)
    assert alone["closable"] and alone["basis"] == "digest-members"
    assert "1 of 1 carried triggers disposed" in alone["evidence"][0]


def test_a_digest_that_absorbed_another_closes_once_every_merged_in_trigger_is_disposed(tmp_path):
    own, merged = mid(11, "foxtrot"), mid(12, "foxtrot")
    v = _digest_carrying(tmp_path, [own], _groom_merge_note(merged),
                         extra_posts=[_open_post(own), _open_post(merged)],
                         reads=[mk_handled(own, "echo", OTHER), mk_handled(merged, "echo", OTHER)])
    assert v["closable"] and v["basis"] == "digest-members"
    assert "2 of 2 carried triggers disposed" in v["evidence"][0]


def test_a_digest_the_gate_folded_into_is_held_by_its_fold_note_too(tmp_path):
    """The gate's own note (marker digest-fold-*) carries triggers exactly as a groom merge does."""
    from gates import detector_repeat as dr
    own, folded = mid(11, "foxtrot"), mid(12, "foxtrot")
    note = ("OCCURRENCE (2026-12-12T19:00:00): the triage-aged-triggers detector filed this finding again. "
            "Subject: digest post %s: %s  from foxtrot on #coordination  action=fix  severity=informs  age=3h.\n"
            "Auto-signed: test\n[appended:digest-fold-%s]" % (mid(8, "alpha"), folded, mid(8, "alpha")))
    assert dr.carried_trigger_ids(note) == [folded]
    v = _digest_carrying(tmp_path, [own], note, extra_posts=[_open_post(own), _open_post(folded)],
                         reads=[mk_handled(own, "echo", OTHER)])
    assert not v["closable"] and v["held"] == agd.HELD_DIGEST_OPEN
