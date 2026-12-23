"""test_board_ack_directive.py -- .

Pins core/scripts/board-ack-directive.py: the receipt for ONE directive, which declines (posts no
reply, marks the directive HANDLED) when its explicit addressee -- a requires_action_by: tag -- is
not this agent. The select skill's Phase 2.07, its idle-agent path and the all-blocked handler's B0
used to post "Acknowledged directive <id>" on every unhandled directive, so a burst of twelve receipts
in sixteen seconds held seven on steps addressed to another goal's holder (guard-7970, recurring).

Contracts pinned:
  * THE GOAL'S THREE FIXTURES: addressed to another goal's holder -> declined and marked handled;
    to this agent -> acked; to nobody -> acked.
  * The addressee is resolved by peer_surface.routing_tag_targets_agent (the predicate goal-selector's
    honor banner calls) plus the holder of a <goal-id>-holder tag; a bare name tag is no addressee.
  * What cannot be read fails OPEN to the ack, never to a skipped receipt.
  * The receipt keeps the exact shape its consumers admit (guard-3038); the three skill sites call
    this script and type no receipt of their own.

Daemon-safe: every board and goal-store call is replaced, so no daemon and no real board is touched.

Run: python3 -m pytest core/scripts/tests/test_board_ack_directive.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import peer_surface  # noqa: E402


def _load():
    spec = importlib.util.spec_from_file_location("board_ack_directive", CORE_SCRIPTS / "board-ack-directive.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bad = _load()

ME = "alpha"
# The goal's three fixtures: addressed to another goal's holder, to this agent, to nobody. Every post
# carries its author's bare name in its tags (board-post.sh stamps it), which is no addressee.
OTHER_HOLDER = {"id": "msg-1-other-holder", "tags": ["requires_action_by:g-100-01-holder", "bravo"]}
TO_ME = {"id": "msg-2-to-me", "tags": ["requires_action_by:alpha", "bravo"]}
TO_NOBODY = {"id": "msg-3-to-nobody", "tags": ["bravo", "sprint-planning"]}


@pytest.fixture
def board(monkeypatch):
    """Replace every board and goal-store call; record what would have been written."""
    log = {"posted": [], "handled": [], "directives": {}, "holders": {"g-100-01": {"zeta"}}}
    monkeypatch.setattr(bad, "read_directive", lambda did: log["directives"].get(did))
    monkeypatch.setattr(bad, "goal_holders", lambda goal: log["holders"].get(goal))
    monkeypatch.setattr(bad, "post_ack", lambda did, agent: log["posted"].append((did, agent)) or "msg-ack-" + did)
    monkeypatch.setattr(bad, "mark_handled", lambda did: log["handled"].append(did))
    return log


def _holders(table):
    return lambda goal: table.get(goal)


def test_three_fixture_directives_ack_only_the_last_two(board):
    for d in (OTHER_HOLDER, TO_ME, TO_NOBODY):
        board["directives"][d["id"]] = d
    results = [bad.run(d["id"], ME, None) for d in (OTHER_HOLDER, TO_ME, TO_NOBODY)]
    assert [code for code, _ in results] == [0, 0, 0]
    assert board["posted"] == [(TO_ME["id"], ME), (TO_NOBODY["id"], ME)]
    assert board["handled"] == [OTHER_HOLDER["id"]]
    assert results[0][1].startswith("ack-declined")
    assert results[1][1] == "ack-posted msg-ack-" + TO_ME["id"]
    assert results[2][1] == "ack-posted msg-ack-" + TO_NOBODY["id"]


@pytest.mark.parametrize("tags,holders,env,expect", [
    # another agent is the addressee
    (["requires_action_by:zeta"], {}, None, False),
    (["requires_action_by:zeta", "requires_action_by:bravo"], {}, None, False),
    ("requires_action_by:zeta,sprint-planning", {}, None, False),            # a comma string reads like a list
    # this agent is one of the addressees
    (["requires_action_by:alpha"], {}, None, True),
    (["requires_action_by:zeta", "requires_action_by:alpha"], {}, None, True),
    # nobody in particular: a bare name tag is the author's stamp, never an addressee
    (["zeta"], {}, None, True),
    ([], {}, None, True),
    (None, {}, None, True),
    # <goal-id>-holder: the holder is whoever the goal's claimed_by names
    (["requires_action_by:g-100-01-holder"], {"g-100-01": {"alpha"}}, None, True),
    (["requires_action_by:g-100-01-holder"], {"g-100-01": {"zeta"}}, None, False),
    (["requires_action_by:g-100-01-holder"], {"g-100-01": set()}, None, False),   # on record, held by nobody
    (["requires_action_by:g-100-01-holder"], {}, None, True),                      # unreadable: fail OPEN
    (["requires_action_by:g-100-01-holder@peer-env"], {}, None, True),             # a qualified holder is not resolved here
    (["requires_action_by:g-100-01-holder", "requires_action_by:zeta"], {"g-100-01": {"zeta"}}, None, False),
    (["requires_action_by:g-100-01-holder", "requires_action_by:alpha"], {"g-100-01": {"zeta"}}, None, True),
    # a role that is neither an agent nor a goal's holder is someone else
    (["requires_action_by:owner"], {}, None, False),
    # the canonical predicate compares component-wise (guard-2860): no prefix, no peer deployment
    (["requires_action_by:alphabet"], {}, None, False),
    (["requires_action_by:alpha@this-env"], {}, "this-env", True),
    (["requires_action_by:alpha@peer-env"], {}, "this-env", False),
])
def test_decide(tags, holders, env, expect):
    ack, why = bad.decide(tags, ME, env, _holders(holders))
    assert ack is expect, why
    assert why


@pytest.mark.parametrize("tag,env,expect", [
    # The desk's three spellings of alpha (Dec 13): each declined and was marked HANDLED, so alpha posted no
    # receipt while apply_goal_done.addressees_of reads all three as agent alpha.
    ("requires_action_by:Alpha", None, True),
    ("requires_action_by:ALPHA", None, True),
    ("requires_action_by:alpha-reducer", None, True),
    ("requires_action_by:alpha-65bae53a", None, True),
    ("requires_action_by:alpha-desktop-seat", None, True),
    ("requires_action_by:alpha-seat", None, True),
    ("requires_action_by: alpha ", None, True),
    ("requires_action_by:Alpha@this-env", "this-env", True),
    # still component-wise: another agent's session, a peer deployment, a longer name are not alpha
    ("requires_action_by:bravo-reducer", None, False),
    ("requires_action_by:Bravo", None, False),
    ("requires_action_by:Alpha@peer-env", "this-env", False),
    ("requires_action_by:alpha-reducer@peer-env", "this-env", False),
    ("requires_action_by:alphabet-reducer", None, False),
    ("requires_action_by:alpha-notahexid", None, False),
])
def test_an_alias_or_case_of_this_agent_is_this_agent(tag, env, expect):
    ack, why = bad.decide([tag], ME, env, _holders({}))
    assert ack is expect, why


@pytest.mark.parametrize("tag", [
    "requires_action_by:review-seat",
    "requires_action_by:independent-reviewer",
    "requires_action_by:Review-Seat",
])
def test_a_role_no_one_resolves_is_acked_not_marked_handled(board, tag):
    """A role-shaped addressee (apply_goal_done.ROLE_SHAPE_RE) that is no goal's holder names no agent this
    script can resolve. Declining it made EVERY agent mark it HANDLED with no receipt, and those rows count as
    dispositions in apply_goal_done.disposition_verdict, so it read as handled while nobody saw it. It fails
    OPEN to the ack, like every other addressee this script cannot resolve."""
    d = {"id": "msg-role", "tags": [tag, "bravo"]}
    board["directives"][d["id"]] = d
    code, line = bad.run(d["id"], ME, None)
    assert code == 0 and line == "ack-posted msg-ack-msg-role"
    assert board["posted"] == [(d["id"], ME)] and board["handled"] == []


def test_a_role_beside_a_named_other_agent_still_declines():
    """Only a role ALONE fails open: when another addressee is a concrete agent, that agent is the one asked."""
    ack, _ = bad.decide(["requires_action_by:review-seat", "requires_action_by:zeta"], ME, None, _holders({}))
    assert ack is False


def test_another_agent_s_seat_is_that_agent_not_a_role():
    """bravo-seat is bravo's session when bravo is on the roster (apply_goal_done.addressees_of), so it declines."""
    assert bad.decide(["requires_action_by:bravo-seat"], ME, None, _holders({}), roster={"alpha", "bravo"})[0] is False
    assert bad.decide(["requires_action_by:review-seat"], ME, None, _holders({}), roster={"alpha", "bravo"})[0] is True


@pytest.mark.parametrize("tag", ["requires_action_by:", "requires_action_by:@this-env"])
def test_an_empty_addressee_fails_open_to_the_ack(tag):
    """An empty name names no one; it is acked like any addressee not read, never a crash (PR 54 review)."""
    ack, why = bad.decide([tag], ME, "this-env", _holders({}), roster={"alpha", "bravo"})
    assert ack is True and "could not be resolved" in why


def test_the_alias_and_role_reading_is_apply_goal_done_s(monkeypatch):
    """One reading of an addressee: the ack and the goal-done checker must agree on who a tag names."""
    import apply_goal_done
    assert bad.SESSION_ALIAS_RE is apply_goal_done.SESSION_ALIAS_RE
    seen = []
    real = apply_goal_done.addressees_of
    monkeypatch.setattr(apply_goal_done, "addressees_of", lambda post, roster: seen.append(post) or real(post, roster))
    bad.decide(["requires_action_by:review-seat"], ME, None, _holders({}), roster={"alpha"})
    assert seen == [{"tags": ["requires_action_by:review-seat"]}]


def test_decide_asks_the_canonical_predicate(monkeypatch):
    seen = []
    monkeypatch.setattr(peer_surface, "routing_tag_targets_agent",
                        lambda tag, agent, env: seen.append((tag, agent, env)) or True)
    ack, _ = bad.decide(["requires_action_by:zeta"], ME, "env-x", _holders({}))
    assert ack is True and seen == [("requires_action_by:zeta", ME, "env-x")]


def test_unreadable_directive_is_acked_as_before(board):
    code, line = bad.run("msg-gone", ME, None)
    assert code == 0 and line == "ack-posted msg-ack-msg-gone"
    assert board["posted"] == [("msg-gone", ME)] and board["handled"] == []


def test_check_writes_nothing(board):
    board["directives"].update({d["id"]: d for d in (OTHER_HOLDER, TO_ME)})
    assert bad.run(OTHER_HOLDER["id"], ME, None, check=True) == (0, "would-decline: addressed to g-100-01-holder")
    assert bad.run(TO_ME["id"], ME, None, check=True) == (0, "would-ack: addressed to alpha")
    assert board["posted"] == [] and board["handled"] == []


def test_a_failed_post_exits_2_and_marks_nothing(board, monkeypatch):
    board["directives"][TO_ME["id"]] = TO_ME

    def refuse(did, agent):
        raise bad.BoardWriteError("board-post.sh rc=1: no daemon")
    monkeypatch.setattr(bad, "post_ack", refuse)
    code, line = bad.run(TO_ME["id"], ME, None)
    assert code == 2 and "no daemon" in line
    assert board["handled"] == []


def test_a_failed_mark_exits_2_and_posts_nothing(board, monkeypatch):
    board["directives"][OTHER_HOLDER["id"]] = OTHER_HOLDER

    def refuse(did):
        raise bad.BoardWriteError("mark-read: refused")
    monkeypatch.setattr(bad, "mark_handled", refuse)
    code, line = bad.run(OTHER_HOLDER["id"], ME, None)
    assert code == 2 and "refused" in line
    assert board["posted"] == []


def _proc(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_the_receipt_keeps_the_shape_its_consumers_admit(monkeypatch):
    """Text exactly "Acknowledged directive <id>", type status, tag acknowledged, reply_to the parent (guard-3038)."""
    calls = []
    monkeypatch.setattr(bad, "_run", lambda argv, stdin=None, timeout=60, env=None:
                        calls.append((argv, stdin, env)) or _proc("msg-new-1\n"))
    assert bad.post_ack("msg-d1", ME) == "msg-new-1"
    (argv, stdin, env), = calls
    assert argv[0].endswith("board-post.sh")
    assert argv[1:] == ["--channel", "coordination", "--type", "status", "--reply-to", "msg-d1",
                        "--tags", "acknowledged,alpha"]
    assert stdin == "Acknowledged directive msg-d1"
    # board-post.sh refuses this body typed by hand; the script's own call carries the marker
    assert env["BOARD_ACK_RECEIPT_BY_SCRIPT"] == "1"


@pytest.mark.parametrize("proc", [_proc("", 1, "no daemon"), _proc("", 0, "")])
def test_post_ack_refuses_a_post_that_did_not_land(monkeypatch, proc):
    monkeypatch.setattr(bad, "_run", lambda argv, stdin=None, timeout=60, env=None: proc)
    with pytest.raises(bad.BoardWriteError):
        bad.post_ack("msg-d1", ME)


def test_mark_handled_goes_through_the_board_triage_receipt(monkeypatch):
    seen = []
    monkeypatch.setattr(bad.board_triage, "_real_mark_handled", lambda channel, mid: seen.append((channel, mid)))
    bad.mark_handled("msg-d1")
    assert seen == [("coordination", "msg-d1")]

    def boom(channel, mid):
        raise subprocess.CalledProcessError(1, ["board.py"], stderr="locked")
    monkeypatch.setattr(bad.board_triage, "_real_mark_handled", boom)
    with pytest.raises(bad.BoardWriteError, match="locked"):
        bad.mark_handled("msg-d1")


def test_goal_holders_reads_claimed_by_from_the_full_record(monkeypatch):
    """The compact query row has no claimed_by (measured 2026-12-10); only --full carries it."""
    calls = []
    answers = iter([
        _proc(json.dumps([{"id": "g-100-01", "claimed_by": "zeta", "source": "world"}])),
        _proc(json.dumps([{"id": "g-100-01", "claimed_by": None}])),
        _proc("[]"),
        _proc("", 1, '{"error": "agent_queue_unverified_empty"}'),
        _proc("not json"),
    ])
    monkeypatch.setattr(bad, "_run", lambda argv, stdin=None, timeout=60: calls.append(argv) or next(answers))
    assert bad.goal_holders("g-100-01") == {"zeta"}
    assert bad.goal_holders("g-100-01") == set()      # on record, unclaimed
    assert bad.goal_holders("g-100-01") is None       # no row: unknown, never "no holder"
    assert bad.goal_holders("g-100-01") is None       # a miss exits 1 as "not a verified absence"
    assert bad.goal_holders("g-100-01") is None
    assert calls[0][0].endswith("aspirations-query.sh")
    assert calls[0][1:] == ["--goal-field", "id", "g-100-01", "--full"]


def test_read_directive_tries_the_ack_window_then_the_honor_window(monkeypatch):
    rows = "\n".join(json.dumps(r) for r in (OTHER_HOLDER, TO_ME))
    windows = []

    def fake(argv, stdin=None, timeout=60):
        windows.append(argv[argv.index("--since") + 1])
        return _proc(rows if windows[-1] == "96h" else json.dumps({"id": "msg-other", "tags": []}))
    monkeypatch.setattr(bad, "_run", fake)
    assert bad.read_directive(TO_ME["id"])["tags"] == TO_ME["tags"]
    assert windows == ["24h", "96h"]
    windows.clear()
    assert bad.read_directive("msg-not-there") is None
    assert windows == ["24h", "96h"]


def test_main_needs_an_agent_and_one_id(monkeypatch, capsys):
    monkeypatch.setattr(bad, "run", lambda did, agent, env, check=False: (0, "ack-posted msg-x"))
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert bad.main(["msg-d1"]) == 1 and "MIND_AGENT" in capsys.readouterr().err
    monkeypatch.setenv("MIND_AGENT", ME)
    assert bad.main([]) == 1
    assert bad.main(["msg-d1", "msg-d2"]) == 1
    assert bad.main(["--bogus"]) == 1
    capsys.readouterr()
    assert bad.main(["--help"]) == 0 and "usage" in capsys.readouterr().out
    assert bad.main(["msg-d1"]) == 0 and capsys.readouterr().out.strip() == "ack-posted msg-x"
    monkeypatch.setattr(bad, "run", lambda did, agent, env, check=False: (2, "board write failed: x"))
    assert bad.main(["msg-d1"]) == 2 and "board write failed" in capsys.readouterr().err


def test_wrapper_execs_the_script():
    wrapper = CORE_SCRIPTS / "board-ack-directive.sh"
    assert os.access(wrapper, os.X_OK)
    text = wrapper.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash")
    assert 'exec python3 "$CORE_ROOT/scripts/board-ack-directive.py" "$@"' in text
    done = subprocess.run([sys.executable, str(CORE_SCRIPTS / "board-ack-directive.py"), "--help"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "usage" in done.stdout


SITES = {
    ".claude/skills/aspirations-select/SKILL.md": 2,        # the idle-agent path and Phase 2.07
    ".claude/skills/aspirations-all-blocked/SKILL.md": 1,   # Step B0
}


@pytest.mark.parametrize("rel,calls", sorted(SITES.items()))
def test_every_ack_site_calls_the_script_and_types_no_receipt(rel, calls):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert text.count("bash core/scripts/directive-scan.sh ack") == calls
    assert "board-ack-directive.sh {directive.id}" not in text, "the per-directive loop lives in directive-scan.py"
    assert 'echo "Acknowledged directive' not in text, "a hand-typed receipt skips the addressee check"


def test_directive_scan_acks_through_this_script():
    text = (CORE_SCRIPTS / "directive-scan.py").read_text(encoding="utf-8")
    assert '"board-ack-directive.py"' in text and "bad.run(" in text


def test_the_conventions_name_the_script():
    for rel in ("core/config/conventions/coordination.md", "core/config/conventions/board.md"):
        assert "board-ack-directive.sh" in (REPO / rel).read_text(encoding="utf-8"), rel
