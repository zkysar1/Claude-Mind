"""owner_ask_provenance (P7): the add path records what it saw behind an owner label, and
intake routing parks a label nothing backs (observed from 2026-11-30, enforced 2026-12-01).

An owner head in origin_signal (user_directive, user_directed:..., chat-goal:...) is a label the
filer chose. These tests pin the stamp both routing twins write BEFORE routing: interactive when
the filing session's binding is assistant or reader AND bound to the filing agent, with
quotes_owner saying whether the goal quotes what the owner typed there (2026-12-26), user_context
for the owner's own world filing, cited when owner_cites proves the ask (_owner_cite: an owner
goal on the same aspiration in the same store, the live booking of the goal's own aspiration, a
directive this box's inbound drain claimed; a board message never), question for a
pending_question: goal, none otherwise; never on a non-owner goal; never the caller's own value.
Routing parks `none` as a candidate, HIGH included, gives an interactive label that quotes nothing
no exemption, and keeps a completed record completed.
update-goal never writes the stamp; after filing an owner head enters origin_signal only from an
interactive session (a goals rewrite may retype one within its class), and a goals rewrite never
moves a candidate to an open status. names_goal is the owner-promote proof (P5).

owner_approval (g-378-18048) is the third owner field: the marker that lets the strategic-focus
floor treat one goal as the owner's pick. A board record is no proof of who spoke, so the marker
is written only from an interactive session or with a prompt cite naming the owner's own message
in the writing session's log, add-goal never takes one from its caller, and a goals rewrite keeps
the stored one.
"""

from __future__ import annotations

import ast
import json
import sys
import tempfile
import types
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _goal_fields  # noqa: E402
import _goal_source  # noqa: E402
import _owner_cite  # noqa: E402
import _owner_prompt  # noqa: E402
import _session_binding  # noqa: E402
import inbound_drain  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
from _typed_prompt import row, typed  # noqa: E402
from gates import intake_route  # noqa: E402

SID = "0123abcd-0000-4000-8000-0000000000a1"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
YES = lambda goal: True  # noqa: E731
NO = lambda goal: False  # noqa: E731


def _goal(origin, **kw):
    g = {"id": "g-1-1", "title": "t", "origin_signal": origin}
    g.update(kw)
    return g


def _km(goal):
    """The stamp's kind and session mode; its reason is pinned where the reason is the subject."""
    p = goal["owner_ask_provenance"]
    assert isinstance(p.get("reason"), str) and 0 < len(p["reason"]) <= _goal_source.REASON_MAX_CHARS, p
    return p["kind"], p["session_mode"]


def _bind(project_root: Path, sid: str, mode: str, agent: str = "alpha") -> None:
    d = project_root / "agents" / agent / "sessions" / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "binding.yaml").write_text(
        f"session_id: {sid}\nagent: {agent}\nmode: {mode}\nstarted_at: 2026-11-30T00:00:00\n",
        encoding="utf-8")


# -- the stamp ---------------------------------------------------------------------------

def test_an_owner_label_filed_from_an_interactive_session_reads_interactive():
    for mode in ("assistant", "reader"):
        g = _goal("user_directive")
        _goal_source.apply_owner_provenance(g, mode, cite_check=NO)
        assert g["owner_ask_provenance"] == {
            "kind": "interactive", "session_mode": mode, "quotes_owner": False,
            "reason": f"filed from an interactive session ({mode} mode) bound to the filing agent"}


ASKED = "please make the filing door park every goal that nobody needs right now"
UNASKED = "the owner would surely want this too"


def test_an_interactive_stamp_says_whether_the_goal_quotes_what_the_owner_typed(tmp_path):
    """2026-12-26: 278 of 278 owner labels from interactive sessions in 72 h were taken as the
    owner's ask, and 7 of 34 read by hand pointed to one. A person at the session is no ask."""
    log_dir, other = tmp_path / "s1", tmp_path / "s2"
    typed(log_dir, "an earlier message about something else entirely", now=NOW)
    assert typed(log_dir, ASKED, now=NOW)
    quotes = lambda text, d=log_dir, now=NOW: _owner_prompt.quotes_any(  # noqa: E731
        d, _goal("user_directive", description=text), now=now)
    assert quotes(f"Owner: {ASKED}") and quotes("Owner: " + ASKED[5:50])   # 45 characters in a row
    assert quotes(f'Owner: "{ASKED[7:46]}".')    # 39: 40 was the rule, and a real quote had 39
    assert not quotes("the owner wants the door to park more")          # a paraphrase is no quote
    assert quotes(ASKED[:24]) and not quotes(ASKED[:23])
    assert not quotes(ASKED, d=other) and not quotes(ASKED, d=None)     # another session, or none
    assert not quotes(ASKED, now=NOW + timedelta(hours=25))             # over a day old
    for text, asked in ((f"Owner: {ASKED}", True), ("the owner wants this", False)):
        g = _goal("user_directive", description=text)
        typed(log_dir, ASKED)                                           # now, for the live clock
        _goal_source.apply_owner_provenance(g, "assistant", session_dir=log_dir)
        assert g["owner_ask_provenance"]["quotes_owner"] is asked, text
    # only an interactive stamp carries the reading: every other kind names its own proof
    g = _goal("user_directive", description=ASKED)
    _goal_source.apply_owner_provenance(g, "autonomous", session_dir=log_dir)
    assert g["owner_ask_provenance"]["kind"] == "none" and "quotes_owner" not in g["owner_ask_provenance"]


def test_a_label_is_unproven_when_nothing_showed_the_owner_asked():
    unproven = _goal_source.owner_label_unproven
    assert unproven({"kind": "none"}) and unproven({"kind": "interactive", "quotes_owner": False})
    for prov in ({"kind": "interactive", "quotes_owner": True}, {"kind": "cited"},
                 {"kind": "question"}, {"kind": "user_context"},
                 {"kind": "interactive"},                               # stamped before 2026-12-26
                 None, "none"):
        assert not unproven(prov), prov


def test_a_cite_counts_only_when_it_resolves():
    g = _goal("user_directed:x")
    _goal_source.apply_owner_provenance(g, "autonomous", cite_check=YES)
    assert _km(g) == ("none", "autonomous")  # no cite
    assert g["owner_ask_provenance"]["reason"].endswith("owner_cites is empty")
    for check, kind in ((None, "none"), (NO, "none"), (YES, "cited")):
        g = _goal("user_directed:x", owner_cites="msg-20261130-031414-bravo-1804")
        _goal_source.apply_owner_provenance(g, "autonomous", cite_check=check)
        assert _km(g) == (kind, "autonomous"), check


def test_the_owners_own_context_reads_user_context_and_a_session_or_a_question_still_wins():
    g = _goal("user_directive")
    _goal_source.apply_owner_provenance(g, None, cite_check=NO, user_context=True)
    assert _km(g) == ("user_context", None)
    g = _goal("user_directive")
    _goal_source.apply_owner_provenance(g, "assistant", user_context=True)
    assert g["owner_ask_provenance"]["kind"] == "interactive"
    g = _goal("pending_question:pq-1")
    _goal_source.apply_owner_provenance(g, None, user_context=True)
    assert g["owner_ask_provenance"]["kind"] == "question"


def test_no_session_seen_reads_none_with_no_mode():
    g = _goal("chat-goal:x")
    _goal_source.apply_owner_provenance(g, None)
    assert _km(g) == ("none", None)
    assert "(mode not seen)" in g["owner_ask_provenance"]["reason"]


def test_a_pending_question_is_an_agent_asking_the_owner_not_an_owner_ask():
    g = _goal("pending_question:pq-1")
    _goal_source.apply_owner_provenance(g, "autonomous")
    assert g["owner_ask_provenance"]["kind"] == "question"


def test_a_non_owner_goal_gets_no_stamp_and_a_caller_supplied_stamp_never_survives():
    g = _goal("idea:x", owner_ask_provenance={"kind": "interactive", "session_mode": "assistant"})
    _goal_source.apply_owner_provenance(g, "assistant")
    assert "owner_ask_provenance" not in g
    g = _goal("user_directive", owner_ask_provenance={"kind": "interactive", "session_mode": "assistant",
                                                      "reason": "trust me"})
    _goal_source.apply_owner_provenance(g, "autonomous")
    assert _km(g) == ("none", "autonomous")
    assert g["owner_ask_provenance"]["reason"] != "trust me"


def test_the_stamp_reason_names_what_decided_and_is_bounded():
    """P7 review (2026-12-01): the stamp says why, so a reader of a parked goal can see which
    route failed without re-running the check."""
    g = _goal("user_directive", owner_cites="g-5-1")
    _goal_source.apply_owner_provenance(g, "autonomous",
                                        cite_check=lambda goal: (True, "g-5-1 proves the ask"))
    assert g["owner_ask_provenance"] == {"kind": "cited", "session_mode": "autonomous",
                                         "reason": "g-5-1 proves the ask"}
    long_why = "; ".join(f"g-{i}-1: not a goal the owner filed" for i in range(100))
    g = _goal("user_directive", owner_cites="g-5-1")
    _goal_source.apply_owner_provenance(g, "autonomous", cite_check=lambda goal: (False, long_why))
    r = g["owner_ask_provenance"]["reason"]
    assert g["owner_ask_provenance"]["kind"] == "none"
    assert len(r) == _goal_source.REASON_MAX_CHARS and r.endswith("...")
    assert r.startswith("nothing backs the owner label: no interactive session (mode autonomous), "
                        "not the owner's own context, g-0-1: not a goal the owner filed")
    g = _goal("pending_question:pq-1")
    _goal_source.apply_owner_provenance(g, "autonomous")
    assert g["owner_ask_provenance"]["reason"] == "a pending_question: goal, an agent asking the owner"


def test_binding_mode_reads_the_binding_only_for_the_agent_it_names(tmp_path):
    for agent in ("alpha", "bravo"):
        (tmp_path / "agents" / agent).mkdir(parents=True)
        (tmp_path / "agents" / agent / "local-paths.conf").write_text("", encoding="utf-8")
    _bind(tmp_path, SID, "assistant")
    assert _session_binding.binding_mode(SID, tmp_path) is None             # names no agent
    assert _session_binding.binding_mode(SID, tmp_path, agent="alpha") == "assistant"
    assert _session_binding.binding_mode(SID, tmp_path, agent="bravo") is None   # borrowed id
    assert _session_binding.binding_mode("", tmp_path) is None
    assert _session_binding.binding_mode(None, tmp_path) is None
    assert _session_binding.binding_mode("0123abcd-0000-4000-8000-0000000000b2", tmp_path) is None


def test_the_filing_session_dir_is_found_only_through_a_binding_of_the_filing_agent(tmp_path):
    for agent in ("alpha", "bravo"):
        (tmp_path / "agents" / agent).mkdir(parents=True)
        (tmp_path / "agents" / agent / "local-paths.conf").write_text("", encoding="utf-8")
    _bind(tmp_path, SID, "autonomous")
    d = _session_binding.session_dir(SID, tmp_path, "alpha")
    assert d is not None and d.name == SID and d.parent.parent.name == "alpha"
    assert _session_binding.session_dir(SID, tmp_path, "bravo") is None      # a borrowed id
    assert _session_binding.session_dir(SID, tmp_path) is None               # names no agent
    assert _session_binding.session_dir("0123abcd-0000-4000-8000-0000000000b2", tmp_path, "alpha") is None
    assert _session_binding.session_dir("", tmp_path, "alpha") is None


# -- routing -----------------------------------------------------------------------------

CFG = {"enabled": True, "candidate_origins": frozenset({"idea"}),
       "exempt_origins": frozenset({"user_directive", "user_directed", "chat-goal"})}


def _routed(kind, priority="MEDIUM", config=CFG, user_context=False, **stamp):
    g = _goal("user_directive", status="pending", priority=priority)
    if kind is not None:
        g["owner_ask_provenance"] = {"kind": kind, "session_mode": None, **stamp}
    return intake_route.route_intake(g, config=config, user_context=user_context)


def test_routing_parks_an_owner_label_nothing_backs_high_included():
    assert _routed("none") == "candidate"
    assert _routed("none", priority="HIGH") == "candidate"
    for kind in ("user_context", "cited", "question"):
        assert _routed(kind) == "pending", kind
        assert _routed(kind, priority="HIGH") == "pending", kind


def test_routing_exempts_an_interactive_label_only_when_it_quotes_the_owner():
    """Without the owner's words the label is worth nothing, and the goal routes on what is
    left: MEDIUM parks, HIGH is still the filer's word (owner 2026-10-28: HIGH is never parked)."""
    assert _routed("interactive", quotes_owner=True) == "pending"
    assert _routed("interactive", quotes_owner=False) == "candidate"
    assert _routed("interactive", priority="HIGH", quotes_owner=False) == "pending"


def test_routing_without_a_stamp_exempts_nothing_and_flag_off_or_owner_context_is_unchanged():
    assert _routed(None) == "candidate"                    # no stamp is no proof
    off = dict(intake_route.OFF)
    assert _routed("none", config=off) == "pending"         # flag off: the filer's status
    assert _routed("none", user_context=True) == "pending"  # the owner's own world write


def test_routing_keeps_a_completed_record_completed_whatever_backs_its_label():
    g = _goal("user_directive", status="completed",
              owner_ask_provenance={"kind": "none", "session_mode": None})
    assert intake_route.route_intake(g, config=CFG, user_context=False) == "completed"


# -- update-goal and whole-aspiration rewrites -------------------------------------------

def test_update_goal_never_writes_the_stamp():
    for mode in ("assistant", "autonomous", None):
        assert _goal_source.owner_field_refusal(
            "owner_ask_provenance", {"kind": "interactive"}, mode)
        assert _goal_source.owner_field_refusal("owner_ask_provenance", None, mode)


def test_an_owner_head_enters_origin_signal_only_from_an_interactive_session():
    for sig in ("user_directive", "user_directed:x", "user-directed:x", "chat-goal:x",
                "pending_question:pq-1"):
        assert _goal_source.owner_field_refusal("origin_signal", sig, "autonomous"), sig
        assert _goal_source.owner_field_refusal("origin_signal", sig, None), sig
        assert _goal_source.owner_field_refusal("origin_signal", sig, "assistant") is None, sig
    assert _goal_source.owner_field_refusal("origin_signal", "idea:x", "autonomous") is None
    assert _goal_source.owner_field_refusal("priority", "HIGH", "autonomous") is None


def test_a_goals_rewrite_keeps_stored_stamps_and_refuses_a_relabel_from_a_loop():
    stamp = {"kind": "interactive", "session_mode": "assistant"}
    queue = [_goal("user_directive", id="g-1-1", owner_ask_provenance=stamp),
             _goal("idea:x", id="g-1-2")]
    forged = {"kind": "interactive", "session_mode": "assistant"}
    new = [_goal("user_directive", id="g-1-1", owner_ask_provenance={"kind": "cited"}),
           _goal("idea:x", id="g-1-2", owner_ask_provenance=forged),
           _goal("user_directive", id="g-1-9", owner_ask_provenance=forged)]
    assert _goal_source.guard_goals_rewrite(queue, new, "autonomous") is None
    assert new[0]["owner_ask_provenance"] == stamp
    assert "owner_ask_provenance" not in new[1] and "owner_ask_provenance" not in new[2]
    relabel = [_goal("user_directive", id="g-1-1"), _goal("user_directed:x", id="g-1-2")]
    why = _goal_source.guard_goals_rewrite(queue, relabel, "autonomous")
    assert why and why.startswith("g-1-2:")
    relabel = [_goal("user_directive", id="g-1-1"), _goal("user_directed:x", id="g-1-2")]
    assert _goal_source.guard_goals_rewrite(queue, relabel, "assistant") is None


def test_a_goals_rewrite_may_retype_an_owner_head_within_its_class_only():
    queue = [_goal("user_directive", id="g-1-1"), _goal("pending_question:pq-1", id="g-1-2")]
    ok = [_goal("user_directed:x", id="g-1-1"), _goal("pending_question:pq-2", id="g-1-2")]
    assert _goal_source.guard_goals_rewrite(queue, ok, "autonomous") is None
    to_q = [_goal("pending_question:pq-9", id="g-1-1"), _goal("pending_question:pq-1", id="g-1-2")]
    assert (_goal_source.guard_goals_rewrite(queue, to_q, "autonomous") or "").startswith("g-1-1:")
    from_q = [_goal("user_directive", id="g-1-1"), _goal("user_directive", id="g-1-2")]
    assert (_goal_source.guard_goals_rewrite(queue, from_q, "autonomous") or "").startswith("g-1-2:")
    # update-goal passes no stored value, so it keeps refusing from a loop
    assert _goal_source.owner_field_refusal("origin_signal", "user_directed:x", "autonomous")


def test_a_goals_rewrite_never_moves_a_candidate_to_an_open_status():
    queue = [_goal("idea:x", id="g-1-1", status="candidate")]
    for status in ("pending", "in-progress", "blocked", None):
        why = _goal_source.guard_goals_rewrite(
            queue, [_goal("idea:x", id="g-1-1", status=status)], "assistant")
        assert why and why.startswith("g-1-1:"), status
    for status in ("candidate", "completed", "skipped", "expired", "superseded"):
        assert _goal_source.guard_goals_rewrite(
            queue, [_goal("idea:x", id="g-1-1", status=status)], "assistant") is None, status


# -- owner_approval () --------------------------------------------------------

APPROVAL = {"ref": "msg-20261210-182123-agent-693", "quote": "yes, go ahead and run the update",
            "approved_at": "2026-12-10T18:21:23"}
APPROVAL_MESSAGE = "yes, go ahead and run the update now please"
APPROVAL_NOW = datetime(2026, 12, 10, 20, 0, 0)    # naive, read as UTC by both sides


def test_owner_approval_is_a_registered_structured_goal_field():
    assert _goal_fields.is_known("owner_approval")
    assert "owner_approval" in _goal_fields.GOAL_STRUCTURED_FIELDS
    assert "malformed_structured_value" in _goal_fields.malformed_structured_error(
        "owner_approval", '{"ref": "msg-1"')
    assert _goal_fields.malformed_structured_error("owner_approval", dict(APPROVAL)) is None


def test_a_loop_may_not_write_an_owner_approval_but_an_interactive_session_may():
    for mode in ("autonomous", None):
        why = _goal_source.owner_field_refusal("owner_approval", dict(APPROVAL), mode)
        assert why and "interactive" in why, mode
    for mode in ("assistant", "reader"):
        assert _goal_source.owner_field_refusal("owner_approval", dict(APPROVAL), mode) is None, mode
    # a value that is not a whole marker is refused from every session
    for mode in ("assistant", "autonomous"):
        assert _goal_source.owner_field_refusal(
            "owner_approval", dict(APPROVAL, ref="board-1"), mode), mode
        assert _goal_source.owner_field_refusal("owner_approval", "approved", mode), mode


def test_any_session_may_take_an_owner_approval_away():
    for mode in ("autonomous", None, "assistant"):
        for cleared in (None, "", {}):
            assert _goal_source.owner_field_refusal("owner_approval", cleared, mode) is None, (
                mode, cleared)


def test_a_prompt_cite_lets_a_loop_write_the_approval_the_owner_typed(tmp_path):
    session = tmp_path / "sessions" / "s1"
    session.mkdir(parents=True)
    pid = typed(session, APPROVAL_MESSAGE, now=APPROVAL_NOW)
    assert pid, "the fixture message must qualify as an owner prompt"
    marker = dict(APPROVAL, cite=f"prompt:{pid}")
    for mode in ("autonomous", None):
        assert _goal_source.owner_field_refusal(
            "owner_approval", marker, mode, session_dir=session, now=APPROVAL_NOW) is None, mode
    # no session, or another session's log, proves nothing
    other = tmp_path / "sessions" / "s2"
    other.mkdir()
    for session_dir in (None, other):
        assert _goal_source.owner_field_refusal(
            "owner_approval", marker, "autonomous", session_dir=session_dir,
            now=APPROVAL_NOW), session_dir


def test_add_goal_drops_an_owner_approval_its_caller_supplied():
    for origin, mode in (("idea:x", "assistant"), ("user_directive", "assistant"),
                         ("user_directive", "autonomous"), ("idea:x", None)):
        g = _goal(origin, owner_approval=dict(APPROVAL))
        _goal_source.apply_owner_provenance(g, mode)
        assert "owner_approval" not in g, (origin, mode)


def test_a_goals_rewrite_keeps_a_stored_owner_approval_and_drops_a_new_one():
    queue = [_goal("idea:x", id="g-1-1", owner_approval=dict(APPROVAL)), _goal("idea:x", id="g-1-2")]
    other_words = dict(APPROVAL, quote="a different set of words entirely")
    new = [_goal("idea:x", id="g-1-1", owner_approval=other_words),
           _goal("idea:x", id="g-1-2", owner_approval=dict(APPROVAL)),
           _goal("idea:x", id="g-1-9", owner_approval=dict(APPROVAL))]
    assert _goal_source.guard_goals_rewrite(queue, new, "autonomous") is None
    assert new[0]["owner_approval"] == APPROVAL, "the stored marker, not the rewrite's"
    assert "owner_approval" not in new[1] and "owner_approval" not in new[2]
    omitted = [_goal("idea:x", id="g-1-1"), _goal("idea:x", id="g-1-2")]
    assert _goal_source.guard_goals_rewrite(queue, omitted, "autonomous") is None
    assert omitted[0]["owner_approval"] == APPROVAL, "a rewrite cannot clear a marker"


# -- _owner_cite -------------------------------------------------------------------------

def _stores(tmp: Path):
    project, world, agents = tmp / "repo", tmp / "world", tmp / "repo" / "agents"
    for d in (project, world, agents / "alpha", agents / "bravo"):
        d.mkdir(parents=True, exist_ok=True)
    return project, world, agents


def _verified(goal, project, store, asp_id=None, now=NOW):
    return _owner_cite.verified(goal, project_root=project, store_dir=store, asp_id=asp_id,
                                now=now)


def _write(store: Path, *asps, name="aspirations.jsonl"):
    (store / name).write_text("".join(json.dumps(a) + "\n" for a in asps), encoding="utf-8")


def _owner(gid, kind="interactive", sig="user_directive", quotes_owner=None, **kw):
    stamp = {"kind": kind} if quotes_owner is None else {"kind": kind, "quotes_owner": quotes_owner}
    return _goal(sig, id=gid, owner_ask_provenance=stamp, **kw)


def test_the_inbound_names_are_the_drains_own():
    assert _owner_cite.INBOUND_LANES == (inbound_drain.PROCESSING, inbound_drain.PROCESSED)
    assert _owner_cite.SPOOL_ROOT_ENV == inbound_drain.SPOOL_ROOT_ENV
    sh = (CORE_SCRIPTS / "inbound-drain-default.sh").read_text(encoding="utf-8")
    assert "${" + _owner_cite.ENVIRONMENT_KEY_ENV + ":-}" in sh


def test_the_goal_the_drain_files_for_a_claimed_directive_verifies(tmp_path, monkeypatch):
    """The seam, producer to consumer: inbound_drain's own filing of a claimed directive is
    a goal _owner_cite proves, on the box whose spool it is and on no other."""
    spool = tmp_path / "spool"
    claimed = spool / "env-1" / inbound_drain.PROCESSING / "r1.json"
    claimed.parent.mkdir(parents=True)
    rec = {"kind": "directive", "text": "plant the herb garden", "environmentKey": "env-1"}
    claimed.write_text(json.dumps(rec), encoding="utf-8")
    filed = []
    stub = types.ModuleType("_rt")
    stub.aspirations_add_goal = lambda asp_id, goal, source=None: (
        filed.append(goal) or {"goal_id": "g-5-9"})
    monkeypatch.setitem(sys.modules, "_rt", stub)
    monkeypatch.setattr(inbound_drain, "_destination_fence", lambda root: None)
    status, _ = inbound_drain._apply_directive(rec, "world", "asp-5", spool_root=spool,
                                               record_path=claimed)
    assert status == inbound_drain.PROCESSED and len(filed) == 1, (status, filed)
    assert filed[0]["owner_cites"] == "inbound:r1.json"     # the record's name, not its path
    monkeypatch.setenv(_owner_cite.SPOOL_ROOT_ENV, str(spool))
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-1")
    assert _owner_cite.verified(filed[0], project_root=tmp_path)
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-2")
    assert not _owner_cite.verified(filed[0], project_root=tmp_path)


def test_a_drained_directive_whose_path_holds_a_space_still_verifies(tmp_path, monkeypatch):
    """P7 review (2026-12-01): the drain's cite named the record's absolute path, and a
    cite list splits on whitespace, so a spool under a path with a space never resolved."""
    spool = tmp_path / "spool root"
    claimed = spool / "env-1" / inbound_drain.PROCESSING / "r 1.json"
    claimed.parent.mkdir(parents=True)
    rec = {"kind": "directive", "text": "plant the herb garden", "environmentKey": "env-1"}
    claimed.write_text(json.dumps(rec), encoding="utf-8")
    filed = []
    stub = types.ModuleType("_rt")
    stub.aspirations_add_goal = lambda asp_id, goal, source=None: (
        filed.append(goal) or {"goal_id": "g-5-9"})
    monkeypatch.setitem(sys.modules, "_rt", stub)
    monkeypatch.setattr(inbound_drain, "_destination_fence", lambda root: None)
    status, _ = inbound_drain._apply_directive(rec, "world", "asp-5", spool_root=spool,
                                               record_path=claimed)
    assert status == inbound_drain.PROCESSED and filed[0]["owner_cites"] == "inbound:r%201.json"
    monkeypatch.setenv(_owner_cite.SPOOL_ROOT_ENV, str(spool))
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-1")
    assert _owner_cite.verified(filed[0], project_root=tmp_path)


def test_a_goal_cite_resolves_only_to_an_owner_goal_on_the_same_aspiration_and_store(tmp_path):
    project, world, agents = _stores(tmp_path)
    _write(world, {"id": "asp-5", "goals": [
               _owner("g-5-1"), _owner("g-5-2", "none"), _owner("g-5-3", sig="idea:x"),
               _goal("user_directive", id="g-5-4"), _owner("g-5-5", "user_context"),
               _owner("g-5-6", "question", "pending_question:pq-1"),
               _owner("g-5-7", quotes_owner=False), _owner("g-5-10", quotes_owner=True)]},
           {"id": "asp-6", "goals": [_owner("g-6-1")]})
    _write(agents / "bravo", {"id": "asp-5", "goals": [_owner("g-5-8")]})
    cite = lambda c, store=world, asp="asp-5": _verified(  # noqa: E731
        _goal("user_directive", id="g-5-9", owner_cites=c), project, store, asp)
    assert cite("g-5-1") and cite("g-5-5")
    assert not cite("g-5-2")              # its own label was unproven
    assert not cite("g-5-3")              # not an owner head
    assert not cite("g-5-4")              # filed before the stamp existed
    assert not cite("g-5-6")              # an agent asking the owner
    assert not cite("g-5-7")              # quotes nothing the owner typed, so it backs no other
    assert cite("g-5-10")
    assert not cite("g-6-1")              # an owner ask on ANOTHER aspiration
    assert not cite("g-5-8")              # an owner ask in ANOTHER store
    assert cite("g-5-8", store=agents / "bravo")
    assert not cite("g-7-7")              # no such goal
    assert cite("g-7-7, g-5-1")           # one resolving token is enough
    assert not cite("g-7-1 g-7-2 g-7-3 g-7-4 g-7-5 g-5-1")   # the sixth token is never read
    own = _goal("user_directive", id="g-5-1", owner_cites="g-5-1")
    assert not _verified(own, project, world, "asp-5")       # a goal never cites itself
    # the aspiration defaults to the one the goal's id names; nothing binds without both
    assert _verified(_goal("user_directive", id="g-5-9", owner_cites="g-5-1"), project, world)
    assert not _verified(_goal("user_directive", id="x", owner_cites="g-5-1"), project, world)
    assert not _verified(_goal("user_directive", id="g-5-9", owner_cites="g-5-1"), project, None)


def test_a_cite_list_is_read_only_so_far():
    assert _owner_cite.cite_tokens("a, b c,d e f g") == ["a", "b", "c", "d", "e"]
    assert _owner_cite.cite_tokens("x" * 5000) == ["x" * _owner_cite.MAX_CITE_CHARS]
    assert _owner_cite.cite_tokens(None) == [] and _owner_cite.cite_tokens("") == []


def test_a_board_message_never_proves_an_owner_ask(tmp_path):
    """Removed 2026-12-01: the board takes a post's author from its caller, so a message no
    agent seems to have written proves nothing about who asked."""
    project, world, agents = _stores(tmp_path)
    (world / "board").mkdir()
    (world / "board" / "decisions.jsonl").write_text(json.dumps(
        {"id": "msg-20261201-010102-zak-1", "author": "zak", "text": "do x"}) + "\n",
        encoding="utf-8")
    goal = _goal("user_directive", id="g-5-9", owner_cites="msg-20261201-010102-zak-1")
    assert not _verified(goal, project, world, "asp-5")


def test_a_booking_cite_resolves_only_to_the_live_booking_of_its_own_aspiration(tmp_path,
                                                                                monkeypatch):
    monkeypatch.delenv("BOOKED_RUN_FILE", raising=False)
    project, world, agents = _stores(tmp_path)
    (project / "booking").mkdir()
    (project / "booking" / "booking.json").write_text(json.dumps({
        "training_id": "run-1", "statement": "learn x", "booked_seconds": 86400,
        "launched_at": (NOW - timedelta(hours=1)).isoformat()}), encoding="utf-8")
    _write(world, {"id": "asp-7", "tags": ["booked-run", "booked-run:run-1"], "goals": []},
           {"id": "asp-8", "tags": ["booked-run"], "goals": []})
    cite = lambda c, asp="asp-7", now=NOW: _verified(  # noqa: E731
        _goal("user_directive", owner_cites=c), project, world, asp, now)
    assert cite("booking:run-1")
    assert not cite("booking:run-2")                               # another booking
    assert not cite("booking:run-1", now=NOW + timedelta(days=2))  # the booking has ended
    assert not cite("booking:run-1", asp="asp-8")                  # not the booking's aspiration
    elsewhere = tmp_path / "elsewhere" / "booking.json"            # the tick's own env seam
    elsewhere.parent.mkdir()
    (project / "booking" / "booking.json").replace(elsewhere)
    assert not cite("booking:run-1")
    monkeypatch.setenv("BOOKED_RUN_FILE", str(elsewhere))
    assert cite("booking:run-1")


def test_an_inbound_cite_resolves_only_to_a_directive_this_boxs_drain_claimed(tmp_path,
                                                                              monkeypatch):
    project, world, agents = _stores(tmp_path)
    spool = tmp_path / "spool"
    env = spool / "env-1"
    rec = {"kind": "directive", "text": "plant the herb garden"}
    for lane in ("processing", "inbound"):
        (env / lane).mkdir(parents=True)
        (env / lane / "r1.json").write_text(json.dumps(rec), encoding="utf-8")
    (env / "processing" / "r2.json").write_text(json.dumps(dict(rec, text="p")), encoding="utf-8")
    fake = tmp_path / "agent-temp" / "processed"        # any folder named processed
    fake.mkdir(parents=True)
    (fake / "r1.json").write_text(json.dumps(rec), encoding="utf-8")
    footer = _owner_cite.DRAIN_FOOTER + " from the inbound spool. environmentKey=env-1"
    goal = lambda p, d="plant the herb garden" + footer: _goal(  # noqa: E731
        "user_directive", owner_cites=f"inbound:{p}", description=d)
    v = lambda g: _verified(g, project, None)  # noqa: E731 - an inbound cite binds to no store
    claimed = (env / "processing" / "r1.json").resolve()
    monkeypatch.delenv(_owner_cite.SPOOL_ROOT_ENV, raising=False)
    monkeypatch.delenv(_owner_cite.ENVIRONMENT_KEY_ENV, raising=False)
    assert not v(goal(claimed))                                    # no spool on this box
    monkeypatch.setenv(_owner_cite.SPOOL_ROOT_ENV, str(spool))
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-1")
    assert v(goal(claimed))
    assert not v(goal((fake / "r1.json").resolve()))               # a lane name outside the spool
    assert not v(goal((env / "inbound" / "r1.json").resolve()))    # not claimed
    assert not v(goal((env / "processing" / "r2.json").resolve()))  # a record that only opens it
    assert not v(goal(claimed, d="dig a moat" + footer))           # another text
    assert not v(goal(claimed, d="plant the herb garden"))         # no drain footer
    assert not v(goal(Path("processing/r1.json")))                 # relative
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-2")
    assert not v(goal(claimed))                                    # another environment's spool
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-1")
    claimed.write_text(json.dumps(dict(rec, kind="verb")), encoding="utf-8")
    assert not v(goal(claimed))                                    # not a directive
    claimed.write_bytes(b"\xef\xbb\xbf" + json.dumps(rec).encode("utf-8"))
    assert v(goal(claimed))                                        # a BOM is read, not refused


def test_an_unknown_cite_shape_verifies_nothing(tmp_path):
    project, world, agents = _stores(tmp_path)
    for c in ("the owner said so", "pq-12", "https://example.invalid/x", "", "asp-5"):
        assert not _verified(_goal("user_directive", owner_cites=c), project, world, "asp-5"), c


def test_check_says_why_each_cite_failed_and_which_one_proved(tmp_path):
    project, world, agents = _stores(tmp_path)
    _write(world, {"id": "asp-5", "goals": [_owner("g-5-1"), _owner("g-5-2", "none")]})
    chk = lambda c: _owner_cite.check(  # noqa: E731
        _goal("user_directive", id="g-5-9", owner_cites=c), project_root=project, store_dir=world,
        asp_id="asp-5", now=NOW)
    assert chk("") == (False, "owner_cites names no record")
    assert chk("g-5-2, g-5-1") == (True, "g-5-1 proves the ask")
    assert chk("g-5-2 g-7-7 pq-3") == (False, (
        "g-5-2: not a goal the owner filed; g-7-7: no such goal on asp-5 in this store; "
        "pq-3: not a cite (g-NNN-NN, booking:<key>, inbound:<name>, prompt:<id>)"))
    assert _owner_cite.verified(_goal("user_directive", id="g-5-9", owner_cites="g-5-1"),
                                project_root=project, store_dir=world, asp_id="asp-5") is True


def test_an_inbound_cite_names_its_record_so_a_space_survives(tmp_path, monkeypatch):
    """P7 review (2026-12-01): a cite list splits on whitespace, so an absolute record path
    with a space never resolved. The drain now cites the record's percent-encoded NAME,
    looked up in this box's processing/ and processed/ lanes."""
    project, world, agents = _stores(tmp_path)
    env = tmp_path / "spool root" / "env-1"
    rec = {"kind": "directive", "text": "plant the herb garden"}
    for lane, name in (("processed", "r 1.json"), ("processing", "r2.json"), ("inbound", "r3.json")):
        (env / lane).mkdir(parents=True, exist_ok=True)
        (env / lane / name).write_text(json.dumps(rec), encoding="utf-8")
    footer = _owner_cite.DRAIN_FOOTER + " from the inbound spool. environmentKey=env-1"
    ok = lambda cite: _owner_cite.check(_goal(  # noqa: E731
        "user_directive", owner_cites=cite, description="plant the herb garden" + footer),
        project_root=project)[0]
    monkeypatch.setenv(_owner_cite.SPOOL_ROOT_ENV, str(tmp_path / "spool root"))
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-1")
    assert ok("inbound:" + quote("r 1.json", safe=""))           # processed/, by encoded name
    assert ok("inbound:r2.json")                                 # processing/
    assert not ok("inbound:r3.json")                             # inbound/: never claimed
    assert not ok("inbound:r 1.json")                            # unencoded, the space splits it
    assert not ok("inbound:" + quote("../processing/r2.json", safe=""))   # a name is one segment
    assert not ok("inbound:" + quote("processing/r2.json", safe=""))
    assert ok("inbound:" + quote(str((env / "processing" / "r2.json").resolve()), safe=""))  # legacy path
    monkeypatch.setenv(_owner_cite.ENVIRONMENT_KEY_ENV, "env-2")
    assert not ok("inbound:r2.json")                             # another environment's spool


def test_a_prompt_cite_proves_an_owner_message_typed_into_the_filing_session(tmp_path):
    """P7 review B3 (2026-12-01): an owner message typed into a session that runs the loop
    is recorded by the UserPromptSubmit hook; a goal filed for it cites prompt:<id> and
    quotes the owner's words. Looked up only in the filing session's own log."""
    project, world, agents = _stores(tmp_path)
    log_dir = agents / "alpha" / "sessions" / SID
    msg = "please harden the intake route so a typed owner message is never parked"
    pid = typed(log_dir, msg, now=NOW - timedelta(hours=1))
    goal = lambda cite=f"prompt:{pid}", d=msg: _goal(  # noqa: E731
        "user_directive", owner_cites=cite, description=d)
    chk = lambda g, sd=log_dir, now=NOW: _owner_cite.check(  # noqa: E731
        g, project_root=project, session_dir=sd, now=now)
    assert chk(goal()) == (True, f"prompt:{pid} proves the ask")
    assert chk(goal(d="Owner asked: " + msg[5:50] + " ..."))[0]   # 45 characters in a row
    assert chk(goal(d=msg[:24]))[0] and not chk(goal(d=msg[:23]))[0]
    assert chk(goal(), sd=None) == (False, f"prompt:{pid}: no filing session bound to this "
                                           "agent to look it up in")
    assert not chk(goal(), sd=agents / "alpha" / "sessions" / "another-sid")[0]
    assert not chk(goal(cite="prompt:p-000000000000"))[0]
    assert "older than 24 h" in chk(goal(), now=NOW + timedelta(hours=24))[1]
    short = "fix the board read lanes"                           # 24: the shortest on record
    spid = typed(log_dir, short, now=NOW)
    assert chk(goal(cite=f"prompt:{spid}", d=f"Owner: {short}."))[0]
    assert not chk(goal(cite=f"prompt:{spid}", d=short[:-1]))[0]
    for machine in ("<<autonomous-loop-dynamic>> plus more text here", short[:-1],
                    "[perception — from your vessel, not from a person] envelope=e1 x",
                    "[operator relaunch 2026-12-27] your session was restarted, take up your loop again"):
        assert _owner_prompt.record(log_dir, machine, now=NOW) is None, machine


def test_a_message_is_kept_only_while_it_can_prove_an_ask(tmp_path, monkeypatch):
    """A session can stay open for weeks, and the owner's words would pile up in its folder."""
    log_dir = tmp_path / SID
    kept = lambda: [r["id"] for r in _owner_prompt._records(log_dir)]  # noqa: E731
    say = lambda text, hours_ago: typed(log_dir, text, now=NOW - timedelta(hours=hours_ago))  # noqa: E731
    old, young = say("yesterday's ask, long since done", 25), say("an ask of one hour less than a day", 23)
    assert kept() == [old, young]                                # the first was two hours old then
    with monkeypatch.context() as m:                             # Windows, while a reader has the log open
        m.setattr(_owner_prompt.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError()))
        now = say("a new ask, which must not be lost", 0)
        assert kept() == [old, young, now]
        m.setattr(_owner_prompt, "_records", lambda d: iter(()))  # a log that can't be read is left alone
        more = say("one more new ask, typed at once", 0)
    assert kept() == [old, young, now, more]
    last = say("the message that clears the old one away", 0)
    assert kept() == [young, now, more, last]
    assert sorted(p.name for p in log_dir.iterdir()) == [_owner_prompt.LOG_NAME, "transcript.jsonl"]


#: how a message reaches a session, and whether a person sent it: the transcript alone tells
SENDERS = {
    "typed": ({}, True),
    "typed while the session works": ({"midturn": True}, True),
    "scheduled by the session itself": ({"origin": None}, False),
    "scheduled, delivered while it works": ({"origin": None, "midturn": True}, False),
    "a subagent's report in a turn a person began": (
        {"origin": {"kind": "task-notification"}, "turnOrigin": "human"}, False),
    "a mark of another shape": ({"origin": "human"}, False),
    "typed a day earlier, and scheduled again now": ({"when": NOW - timedelta(hours=25)}, False),
}


@pytest.mark.parametrize("how, person", SENDERS.values(), ids=list(SENDERS))
def test_only_words_a_person_sent_prove_an_ask(tmp_path, how, person):
    """2026-12-27: the hook also runs on what a session schedules for itself, and 54 of the 55
    records read on six sessions were such texts. A reminder an agent had set itself would have
    proved its own goal to be the owner's ask."""
    log_dir = tmp_path / SID
    pid = typed(log_dir, ASKED, now=NOW, **how)
    goal = _goal("user_directive", description=f"Owner: {ASKED}")
    assert _owner_prompt.quotes_any(log_dir, goal, now=NOW) is person
    why = _owner_prompt.miss(log_dir, pid, goal, now=NOW)
    assert why == (None if person else "the session's transcript shows no person sending those words")


def test_the_quote_is_looked_for_in_the_persons_own_message(tmp_path):
    """Pictures and pastes come with a message in parts, and what the app puts around them is not
    the person's text. A machine's row that carries the mark in its text is still a machine's, and
    a person's other words, which the goal happens to hold too, do not vouch for the quoted ones.
    The line an operator's script types is marked as a person's, and is none."""
    other = "something else a person typed"
    goal = _goal("user_directive", description=f"{ASKED[18:42]} | {other}")   # 24 characters of ASKED
    parts = [{"type": "image", "source": {"data": "aGk="}}, {"type": "text", "text": "<note>of the app</note>"},
             {"type": "text", "text": ASKED}]
    pasted = f'<pasted_content id="1">\n{ASKED[:27]}\n</pasted_content id="1">{ASKED[28:]}'
    forged = 'the app writes "origin":{"kind":"human"} for a person: ' + ASKED
    person_row = lambda text, **how: row(text, when=NOW, **how)  # noqa: E731
    for n, (line, person) in enumerate((
            (person_row(parts), True), (person_row(pasted), True), (person_row(other), False),
            (person_row(f"[operator relaunch 2026-12-27] {ASKED}"), False),
            (person_row(f"/note {ASKED}"), False),
            (person_row(forged, origin=None), False), (person_row(ASKED, timestamp=None), False),
            ('{"origin":{"kind":"human"}', False), ('{"origin":{"kind":"human"},"message":null}\n', False),
            ("\n", False))):
        log_dir = tmp_path / str(n)
        log_dir.mkdir()
        (log_dir / "t.jsonl").write_text(line, encoding="utf-8")
        assert _owner_prompt.record(log_dir, ASKED, now=NOW, transcript=str(log_dir / "t.jsonl"))
        assert _owner_prompt.quotes_any(log_dir, goal, now=NOW) is person, line[:80]


def test_the_transcript_is_read_from_the_messages_place_on(tmp_path, monkeypatch):
    """A transcript grows by hundreds of MB a day: the record names the place, and what stands long
    before it is not read. The row may stand a little before the place, since it can be written
    before the hook runs, and the first line read is a cut one."""
    monkeypatch.setattr(_owner_prompt, "_ROW_BYTES", 2000)
    goal = _goal("user_directive", description=f"Owner: {ASKED}")
    for name, between, person in (("just before the hook", 1000, True), ("long before", 3000, False)):
        log_dir = tmp_path / name
        log_dir.mkdir()
        transcript = log_dir / "t.jsonl"
        transcript.write_text(row(ASKED, when=NOW) + row("x" * between, origin=None), encoding="utf-8")
        pid = _owner_prompt.record(log_dir, ASKED, now=NOW, transcript=str(transcript))
        assert _owner_prompt.find(log_dir, pid)["size"] == transcript.stat().st_size
        with open(transcript, "a", encoding="utf-8") as f:
            f.write(row(ASKED, origin=None))
        assert _owner_prompt.quotes_any(log_dir, goal, now=NOW) is person, name


def test_all_records_a_goal_quotes_are_judged_in_one_reading(tmp_path, monkeypatch):
    """A session that wakes itself leaves the same text again and again, and one reading of a day's
    transcript can take a second. The reading starts at the earliest of the records, so what a
    person sent first is found behind whatever the session repeated later, quoted in the goal too."""
    monkeypatch.setattr(_owner_prompt, "_ROW_BYTES", 2000)
    opened, real_open = [], open
    monkeypatch.setattr(_owner_prompt, "open", raising=False,
                        value=lambda path, *a, **kw: opened.append(Path(path).name) or real_open(path, *a, **kw))
    goal = _goal("user_directive", description=f"Owner: {ASKED}. Reminder: {UNASKED}")
    for first, person in (({}, True), ({"origin": None}, False)):
        log_dir = tmp_path / str(person)
        typed(log_dir, ASKED, now=NOW - timedelta(hours=2), **first)
        for minutes in range(60, 0, -5):
            typed(log_dir, UNASKED + " x" * 500, now=NOW - timedelta(minutes=minutes), origin=None)
        opened.clear()
        assert _owner_prompt.quotes_any(log_dir, goal, now=NOW) is person
        assert opened == [_owner_prompt.LOG_NAME, "transcript.jsonl"]


def test_without_a_readable_transcript_nothing_is_proven(tmp_path):
    goal = _goal("user_directive", description=f"Owner: {ASKED}")
    for n, transcript in enumerate((None, str(tmp_path / "gone.jsonl"), str(tmp_path), 7)):
        log_dir = tmp_path / str(n)
        pid = _owner_prompt.record(log_dir, ASKED, now=NOW, transcript=transcript)
        assert not _owner_prompt.quotes_any(log_dir, goal, now=NOW)
        assert "cannot be read" in _owner_prompt.miss(log_dir, pid, goal, now=NOW), transcript
    log = tmp_path / "0" / _owner_prompt.LOG_NAME       # a record from before 2026-12-27
    log.write_text(json.dumps({"id": "p-1", "ts": "2026-12-01T11:00:00", "text": ASKED}) + "\n", encoding="utf-8")
    assert not _owner_prompt.quotes_any(tmp_path / "0", goal, now=NOW)


def test_a_workers_own_wakeups_are_not_recorded(tmp_path):
    """The worker's deadman net, and a parked worker's timer, resume it with a prompt of their own,
    through the same hook. Judged on the texts the directive and the skill give today."""
    from test_schedule_wakeup_gate import worker_net_prompt
    skill = (REPO / ".claude" / "skills" / "worker-loop" / "SKILL.md").read_text(encoding="utf-8")
    park = skill.split('THE PARK PROMPT: "', 1)[1].split('"', 1)[0]
    for wakeup in (worker_net_prompt(), park):
        assert len(wakeup) > _owner_prompt.QUOTE_CHARS
        assert _owner_prompt.record(tmp_path / SID, wakeup, now=NOW) is None, wakeup[:60]
        assert _owner_prompt.record(tmp_path / SID, "Is it true? " + wakeup, now=NOW)   # quoted by a person


def test_the_script_twin_looks_a_prompt_cite_up_through_this_process_session(tmp_path, monkeypatch):
    """aspirations.py's twin of the daemon check (guard-2323 parity): the session is
    MIND_SID, and it counts only when bound to MIND_AGENT."""
    import aspirations
    (tmp_path / "agents" / "alpha").mkdir(parents=True)
    (tmp_path / "agents" / "alpha" / "local-paths.conf").write_text("", encoding="utf-8")
    _bind(tmp_path, SID, "autonomous")
    msg = "please make the owner prompt cite work through the script twin as well"
    pid = typed(tmp_path / "agents" / "alpha" / "sessions" / SID, msg)
    monkeypatch.setattr(aspirations, "CORE_ROOT", tmp_path / "core")
    goal = _goal("user_directive", owner_cites=f"prompt:{pid}", description=msg)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert aspirations._cli_owner_cite_check("world", "asp-5")(goal) == (True, f"prompt:{pid} proves the ask")
    monkeypatch.setenv("MIND_AGENT", "bravo")
    assert not aspirations._cli_owner_cite_check("world", "asp-5")(goal)[0]


def test_the_script_twin_routes_a_new_goal_on_the_same_quote(tmp_path, monkeypatch):
    """aspirations.py mints a goal through its own _route_new_goal: the stamp it writes looks for
    the quote in this process's session, and the door reads that stamp."""
    import aspirations
    (tmp_path / "core" / "config").mkdir(parents=True)
    (tmp_path / "core" / "config" / "aspirations.yaml").write_text(TIER, encoding="utf-8")
    (tmp_path / "agents" / "alpha").mkdir(parents=True)
    (tmp_path / "agents" / "alpha" / "local-paths.conf").write_text("", encoding="utf-8")
    _bind(tmp_path, SID, "assistant")
    _type(tmp_path)
    monkeypatch.setattr(aspirations, "CORE_ROOT", tmp_path / "core")
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    for description, quotes, status in ((f"Owner: {ASKED}", True, None), (UNASKED, False, "candidate")):
        goal = _goal("user_directive", description=description)
        aspirations._route_new_goal(goal, "world")
        assert goal["owner_ask_provenance"]["quotes_owner"] is quotes, goal
        assert goal.get("status") == status, goal


def test_an_owner_promote_needs_an_owner_goal_that_names_the_promoted_goal(tmp_path):
    project, world, agents = _stores(tmp_path)
    _write(world, {"id": "asp-5", "goals": [
        _owner("g-5-1", title="promote g-9-9 now"), _owner("g-5-2", title="unrelated"),
        _owner("g-5-3", "none", title="promote g-9-9"), _owner("g-5-4", title="promote g-9-99"),
        _owner("g-5-5", sig="idea:x", title="promote g-9-9")]})
    _write(agents / "bravo", {"id": "asp-6", "goals": [
        _owner("g-6-1", description="the owner asked: g-9-9, please")]},
           name="aspirations-archive.jsonl")
    names = lambda c, gid="g-9-9": _owner_cite.names_goal(  # noqa: E731
        gid, c, world_dir=world, agents_root=agents)
    assert names("g-5-1")
    assert names("g-6-1")                 # any store, archived included
    assert names("g-7-7 g-5-1")
    assert not names("g-5-2")             # an owner ask that does not name it
    assert not names("g-5-3")             # its own label was unproven
    assert not names("g-5-4")             # g-9-99 is not g-9-9
    assert not names("g-5-5")             # not an owner head
    assert not names("g-9-9")             # a goal never proves its own promote
    assert not names("msg-20261201-010102-zak-1")   # a board post proves nothing
    assert not names(None) and not names("")
    assert not names("g-5-1", gid="not-a-goal-id")


# -- the daemon --------------------------------------------------------------------------

TIER = ("candidate_tier:\n  enabled: true\n  candidate_origins: [idea]\n"
        "  exempt_origins: [user_directive, user_directed, chat-goal]\n")


def _make_world(tmp: Path) -> Path:
    world = tmp / "world"
    world.mkdir()
    asp = {"id": "asp-100", "title": "owner-ask provenance", "motivation": "m", "scope": "project",
           "priority": "MEDIUM", "status": "active", "created": "2026-11-30T00:00:00", "goals": []}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _post(port: int, path: str, body, sid: str | None,
          agent: str | None = "alpha") -> tuple[int, str]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:   # None sends no agent header: the daemon's paths fall back to their first agent
        req.add_header("X-Mind-Agent", agent)
    req.add_header("X-Mind-Override-All", "test-fixture")
    if sid:
        req.add_header("X-Mind-Sid", sid)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _goal_by_title(world: Path, title: str) -> dict | None:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("title") == title:
                    return g
    return None


def _type(project_root: Path, text: str = ASKED, sid: str = SID, agent: str = "alpha") -> None:
    """The owner types `text` into the session."""
    assert typed(project_root / "agents" / agent / "sessions" / sid, text)


def _body(title, priority="MEDIUM", description=f"Owner: {ASKED}"):
    return {"title": title, "description": description, "priority": priority, "status": "pending",
            "blocked_by": [], "participants": ["agent"], "origin_signal": "user_directive",
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
            "owner_ask_provenance": {"kind": "interactive", "session_mode": "assistant"}}


def test_the_daemon_stamps_before_routing_and_parks_an_unbacked_owner_label():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            (df.project_root / "core" / "config").mkdir(parents=True)
            (df.project_root / "core" / "config" / "aspirations.yaml").write_text(TIER, encoding="utf-8")
            _bind(df.project_root, SID, "assistant")
            _type(df.project_root)
            cases = (("asked in chat", SID, "interactive", "pending"),
                     ("noticed in chat", SID, "interactive", "candidate"),   # quotes nothing
                     ("no session", None, "none", "candidate"),
                     ("no session, HIGH", None, "none", "candidate"))
            for title, sid, kind, status in cases:
                prio = "HIGH" if "HIGH" in title else "MEDIUM"
                body = _body(title, prio)
                if title == "noticed in chat":
                    body["description"] = UNASKED
                code, out = _post(df.port, "/v1/aspirations/add-goal?asp_id=asp-100&source=world",
                                  body, sid)
                assert code == 200, f"add-goal {title}: status={code}; body={out!r}"
                g = _goal_by_title(world, title)
                assert g is not None, out
                assert g.get("owner_ask_provenance", {}).get("kind") == kind, g
                assert g.get("status") == status, g
                if sid:
                    assert g["owner_ask_provenance"]["quotes_owner"] is (status == "pending"), g
                    # the filer learns what was missing
                    assert ("quotes nothing the owner typed" in out) is (status == "candidate"), out
            # a loop's goal citing the ask that session filed is the owner's. The cite binds
            # to this store and aspiration, which the add path names before the goal has an id.
            asked = _goal_by_title(world, "asked in chat")["id"]
            noticed = _goal_by_title(world, "noticed in chat")["id"]
            for title, cite, kind, status in (("cites the ask", asked, "cited", "pending"),
                                              ("cites no ask", "g-999-1", "none", "candidate"),
                                              ("cites an unproven one", noticed, "none", "candidate")):
                code, out = _post(df.port, "/v1/aspirations/add-goal?asp_id=asp-100&source=world",
                                  dict(_body(title), owner_cites=cite), None)
                assert code == 200, f"add-goal {title}: status={code}; body={out!r}"
                g = _goal_by_title(world, title)
                assert g["owner_ask_provenance"]["kind"] == kind and g["status"] == status, g


def test_the_daemons_other_two_doors_look_for_the_quote_in_the_filing_session():
    """A whole aspiration and a rewrite of the goals list file new goals too. Their stamps look in
    the same place: the log of the session the request names."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            (df.project_root / "core" / "config").mkdir(parents=True)
            (df.project_root / "core" / "config" / "aspirations.yaml").write_text(TIER, encoding="utf-8")
            _bind(df.project_root, SID, "assistant")
            _type(df.project_root)
            code, out = _post(df.port, "/v1/aspirations/add?source=world", {
                "title": "an aspiration with two seeds", "motivation": "m", "scope": "project",
                "priority": "MEDIUM", "status": "active",
                "goals": [_body("asked seed"), _body("unasked seed", description=UNASKED)]}, SID)
            assert code == 200, out
            code, out = _post(df.port, "/v1/aspirations/update?asp_id=asp-100&source=world", {"goals": [
                dict(_body("asked rewrite"), id="g-100-90"),
                dict(_body("unasked rewrite", description=UNASKED), id="g-100-91")]}, SID)
            assert code == 200, out
            for title, quotes, status in (("asked seed", True, "pending"),
                                          ("unasked seed", False, "pending"),   # its aspiration's plan
                                          ("asked rewrite", True, "pending"),
                                          ("unasked rewrite", False, "candidate")):
                g = _goal_by_title(world, title)
                assert g is not None, title
                assert g["owner_ask_provenance"]["quotes_owner"] is quotes, g
                assert g["status"] == status, g


def test_the_daemon_reads_a_session_only_for_the_agent_the_request_names():
    """A binding proves a session only for the agent the request names. With no agent header the
    daemon's paths fall back to its first agent, and that fallback is nobody's session (P7 review,
    2026-12-01): the same bound SID reads interactive with the header and none without it."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            (df.project_root / "core" / "config").mkdir(parents=True)
            (df.project_root / "core" / "config" / "aspirations.yaml").write_text(TIER, encoding="utf-8")
            _bind(df.project_root, SID, "assistant")
            _type(df.project_root)
            for title, agent, kind, status in (("named agent", "alpha", "interactive", "pending"),
                                               ("no agent header", None, "none", "candidate")):
                code, out = _post(df.port, "/v1/aspirations/add-goal?asp_id=asp-100&source=world",
                                  _body(title), SID, agent=agent)
                assert code == 200, f"add-goal {title}: status={code}; body={out!r}"
                g = _goal_by_title(world, title)
                assert g is not None, out
                assert g["owner_ask_provenance"]["kind"] == kind and g["status"] == status, g


def test_the_daemon_proves_a_prompt_cite_through_the_filing_sessions_own_log():
    """The seam, hook to add path: the log the hook writes is the one the daemon's cite check
    reads, through the request's session and agent."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            (df.project_root / "core" / "config").mkdir(parents=True)
            (df.project_root / "core" / "config" / "aspirations.yaml").write_text(TIER, encoding="utf-8")
            _bind(df.project_root, SID, "autonomous")
            msg = "please make the owner prompt cite work end to end through the daemon"
            pid = typed(df.project_root / "agents" / "alpha" / "sessions" / SID, msg)
            for title, desc, sid, kind, status in (("typed ask", msg, SID, "cited", "pending"),
                                                   ("no quote", "d", SID, "none", "candidate"),
                                                   ("no session", msg, None, "none", "candidate")):
                body = dict(_body(title), description=desc, owner_cites=f"prompt:{pid}")
                code, out = _post(df.port, "/v1/aspirations/add-goal?asp_id=asp-100&source=world",
                                  body, sid)
                assert code == 200, f"add-goal {title}: status={code}; body={out!r}"
                g = _goal_by_title(world, title)
                assert g is not None, out
                assert g["owner_ask_provenance"]["kind"] == kind and g["status"] == status, g


def test_the_daemon_update_goal_refuses_the_stamp_and_a_relabel_from_a_loop():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            _bind(df.project_root, SID, "assistant")
            body = dict(_body("plain idea"), origin_signal="idea:plain")
            code, out = _post(df.port, "/v1/aspirations/add-goal?asp_id=asp-100&source=world",
                              body, None)
            assert code == 200, out
            gid = _goal_by_title(world, "plain idea")["id"]
            upd = f"/v1/aspirations/update-goal?id={gid}&source=world&field="
            code, out = _post(df.port, upd + "owner_ask_provenance",
                              {"kind": "interactive", "session_mode": "assistant"}, SID)
            assert code == 400 and "owner_ask_field_refused" in out, (code, out)
            code, out = _post(df.port, upd + "origin_signal", "user_directive", None)
            assert code == 400 and "owner_ask_field_refused" in out, (code, out)
            g = _goal_by_title(world, "plain idea")   # read back, never trust the echo
            assert g["origin_signal"] == "idea:plain" and "owner_ask_provenance" not in g, g
            code, out = _post(df.port, upd + "origin_signal", "user_directive", SID)
            assert code == 200, (code, out)
            assert _goal_by_title(world, "plain idea")["origin_signal"] == "user_directive"


def test_the_daemon_writes_an_owner_approval_only_for_an_interactive_session_or_a_prompt_cite():
    """The seam, request to store: the binding of the writing session decides, and a prompt cite
    is looked up in that session's own log. add-goal never takes the marker from its caller."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            loop_sid = "0123abcd-0000-4000-8000-0000000000b1"
            _bind(df.project_root, SID, "assistant")
            _bind(df.project_root, loop_sid, "autonomous")
            title = "needs an owner approval"
            body = dict(_body(title), origin_signal="idea:plain", owner_approval=dict(APPROVAL))
            code, out = _post(df.port, "/v1/aspirations/add-goal?asp_id=asp-100&source=world",
                              body, None)
            assert code == 200, out
            g = _goal_by_title(world, title)
            assert g is not None and "owner_approval" not in g, g
            upd = f"/v1/aspirations/update-goal?id={g['id']}&source=world&field=owner_approval"

            code, out = _post(df.port, upd, dict(APPROVAL), loop_sid)
            assert code == 400 and "owner_ask_field_refused" in out, (code, out)
            assert "owner_approval" not in _goal_by_title(world, title)   # read back, not the echo

            pid = typed(
                df.project_root / "agents" / "alpha" / "sessions" / loop_sid, APPROVAL_MESSAGE)
            cited = dict(APPROVAL, cite=f"prompt:{pid}")
            code, out = _post(df.port, upd, cited, loop_sid)
            assert code == 200, (code, out)
            assert _goal_by_title(world, title)["owner_approval"] == cited
            code, out = _post(df.port, upd, {}, loop_sid)    # any session may take it away
            assert code == 200, (code, out)
            assert not _goal_by_title(world, title).get("owner_approval")

            code, out = _post(df.port, upd, dict(APPROVAL, ref="board-1"), SID)
            assert code == 400 and "owner_ask_field_refused" in out, (code, out)
            code, out = _post(df.port, upd, dict(APPROVAL), SID)
            assert code == 200, (code, out)
            assert _goal_by_title(world, title)["owner_approval"] == APPROVAL


def test_both_routing_twins_stamp_the_provenance_before_routing():
    """guard-2323 parity: the CLI twin and the daemon twin route a new goal the same way,
    and the stamp precedes the intake decision that reads it."""
    for path in (CORE_SCRIPTS / "aspirations.py",
                 REPO / "mind_api" / "src" / "endpoints" / "aspirations_write.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_route_new_goal")
        first = {}
        for c in ast.walk(fn):
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Name):
                first.setdefault(c.func.id, c.lineno)
                first[c.func.id] = min(first[c.func.id], c.lineno)
        assert {"_apply_goal_source_default", "_apply_owner_provenance",
                "_intake_route_apply"} <= set(first), (path.name, sorted(first))
        assert first["_apply_owner_provenance"] < first["_intake_route_apply"], path.name
        call = next(c for c in ast.walk(fn) if isinstance(c, ast.Call)
                    and isinstance(c.func, ast.Name) and c.func.id == "_apply_owner_provenance")
        assert {"cite_check", "user_context"} <= {k.arg for k in call.keywords}, path.name


def test_both_update_goal_twins_hand_the_writing_sessions_dir_to_the_owner_field_refusal():
    """guard-2323 parity: a prompt cite is proved only in the writing session's own log, so each
    twin passes that session's directory, and only for owner_approval."""
    for path in (CORE_SCRIPTS / "aspirations.py",
                 REPO / "mind_api" / "src" / "endpoints" / "aspirations_write.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call)
                 and isinstance(c.func, ast.Name) and c.func.id == "_owner_field_refusal"]
        assert len(calls) == 1, (path.name, len(calls))
        kw = {k.arg: ast.unparse(k.value) for k in calls[0].keywords}
        assert "session_dir" in kw and "owner_approval" in kw["session_dir"], (path.name, kw)
