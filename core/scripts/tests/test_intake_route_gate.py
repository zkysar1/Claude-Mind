"""test_intake_route_gate.py — B2: the candidate tier's routing gate ().

goal-intake-management.md §3 PARKS a new goal unless a row says it is needed
now, and §8 ships the flag dark. WHAT THIS SUITE PINS:

  1. THE ROUTING TABLE, one test per §3 row: flag off, world-source user
     context, every exempt origin, every candidate origin, a goal filed already
     over (kept as filed), a resolve goal (hypothesis_id, or skill
     /review-hypotheses as its first token) and a recurring goal filed pending
     whatever their head (g-353-185), a HIGH goal filed pending whatever its
     head (owner 2026-10-28: HIGH is never parked), an owner head only when the
     stamp shows the owner's own words, a goal that waits on the owner, a new
     aspiration's seeds, and every other head, listed or not, PARKED (owner
     2026-12-26).
  2. ONLY `candidate` CHANGES A GOAL: apply() leaves every other verdict's
     goal exactly as it arrived, and with the flag off it changes nothing for
     any head or status (the flag-off byte-identity the goal asks for).
  3. CONFIG: only a literal `enabled: true` with both origin lists turns the
     gate on; a missing file, block or key reads as off silently (rb-1918), and a
     config that cannot be USED (unreadable, unparseable, not a mapping, or
     enabled with origin lists that are not lists) reads as off WITH a stderr
     warning (I1, guard-424). The repo config's flag is asserted to be a literal
     bool, NOT pinned to a value (g-353-164: B6 flips it in that very file), and
     its lists are the §3 sets.
  4. ONE USER-CONTEXT PREDICATE, shared with the origin-signal gate.
  5. PLACEMENT: both daemon write sites call the routing step AFTER the
     origin-signal gate.
  6. BOTH PRODUCTION DOORS (add-goal, and a whole aspiration through add): a
     fixture daemon files an investigate goal as `candidate` and an
     alert-email goal as `pending` with the flag on, and the investigate goal
     as `pending` with the flag off. A resolve goal under an `idea` head files
     `pending` in both states (g-353-185).
  7. NO UNROUTED DOOR (owner directive 2026-10-28): every direct goal append
     in the daemon and its CLI twin passes the goal through a routing call
     first, unless the function is a named MOVE of an existing record; and a
     goal NEW to the queue that arrives through a whole-aspiration rewrite is
     routed while the goals already there keep their status.
  8. THE QUEUE'S LOAD IS NOT READ HERE: a `pressured` reading (§3a) changes no
     verdict at the door.

Run: py -3 -m pytest core/scripts/tests/test_intake_route_gate.py -q
"""

from __future__ import annotations

import ast
import copy
import json
import re
import shlex
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
DAEMON_PATH = (PROJECT_ROOT / "mind_api" / "src" / "endpoints"
               / "aspirations_write.py")
CONFIG_PATH = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"

sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))

import _goal_source  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
from gates import intake_route as ir  # noqa: E402
from gates.origin_signal import world_user_context  # noqa: E402

AGENT = "alpha"

# §3, verbatim.
# insight_trigger moved from exempt to candidate on 2026-11-13 (owner in chat, "tighten
# these too"; goal-intake-management.md §3): 17 filed in 72 h, 0 completed.
SPEC_CANDIDATE = {"investigate", "idea", "maintain", "insight_trigger"}
# P4 (owner in chat, 2026-11-29): the owner's own lanes (user-directed, chat-goal) and the
# Review Gate's ask (review_request) are exempt. failing_test, drift_detected and
# pending_question left the list on 2026-12-26: a filer that wanted past the tier typed one
# (below HIGH, 10 such goals done and 93 dropped); a question for the owner names the owner.
SPEC_EXEMPT = {"unblock", "alert-email", "user_directive", "user_directed", "decomposition",
               "user-directed", "chat-goal", "review_request"}

ON = {"enabled": True, "candidate_origins": frozenset(SPEC_CANDIDATE),
      "exempt_origins": frozenset(SPEC_EXEMPT)}

# The shape the sq-009 handler files (aspirations-spark SKILL.md): `skill` WITH args.
RESOLVE_SKILL = "/review-hypotheses --hypothesis 2026-10-02_x"


def _route(origin_signal, status=None, *, config=ON, user_context=False, seed=False, **fields):
    goal = {"title": "t", "origin_signal": origin_signal, **fields}
    if status is not None:
        goal["status"] = status
    return ir.route_intake(goal, config=config, user_context=user_context, seed=seed)


# ---------------------------------------------------------------------------
# 1. The routing table, row by row
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status,expected", [(None, "pending"),
                                             ("pending", "pending"),
                                             ("completed", "completed")])
def test_flag_off_files_the_filers_status(status, expected):
    assert _route("investigate:x", status, config=ir.OFF) == expected


def test_user_context_files_pending_even_for_a_candidate_origin():
    assert _route("investigate:x", user_context=True) == "pending"


@pytest.mark.parametrize("head", sorted(SPEC_EXEMPT))
def test_exempt_origins_file_pending(head):
    assert _route(f"{head}:x", **(_stamp("cited") if head in ir.OWNER_HEADS else {})) == "pending"


@pytest.mark.parametrize("signal", ["investigate:x", "idea:forge-ready-y",
                                    "maintain:z"])
def test_candidate_origins_file_candidate(signal):
    assert _route(signal) == "candidate"


@pytest.mark.parametrize("status", [None, "pending"])
def test_maintain_not_completed_files_candidate(status):
    assert _route("maintain:z", status) == "candidate"


@pytest.mark.parametrize("head", ["maintain", "investigate", "spark", "unblock"])
@pytest.mark.parametrize("status", sorted(ir.KEPT_STATUSES))
def test_a_goal_filed_over_keeps_its_status(head, status):
    """A record is no queue work: parking it would reopen it."""
    assert _route(f"{head}:z", status) == status
    assert ir.KEPT_STATUSES.isdisjoint({"pending", "in-progress", "blocked", "candidate"})


@pytest.mark.parametrize("fields, verdict, stored", [
    ({}, "candidate", "candidate"), ({"priority": "HIGH"}, "pending", "in-progress"),
    ({"recurring": True}, "pending", "in-progress")])
def test_the_word_in_progress_commits_nothing(fields, verdict, stored):
    """Nobody holds a goal that is being filed. The word kept its goal out of the tier, and the
    no-claim sweep made it pending work minutes later. What says "needed now" still counts."""
    goal = {"title": "t", "origin_signal": "idea:x", "status": "in-progress", **fields}
    assert ir.apply(goal, config=ON, source="world", agent_name=AGENT) == verdict
    assert goal["status"] == stored


@pytest.mark.parametrize("who, expected", [
    (["user"], "pending"), (["agent", "user"], "pending"),
    (["agent"], "candidate"), ([], "candidate"), (None, "candidate")])
def test_a_goal_that_waits_on_the_owner_is_kept_in_their_sight(who, expected):
    """The owner cannot answer what is parked. Who it waits on says so, not its label."""
    for signal in ("pending_question:x", "idea:x"):
        assert _route(signal, participants=who) == expected, signal
    # an owner label nothing backs is still no ask (P7)
    assert _route("user_directive:x", participants=who, **_stamp("none")) == "candidate"


@pytest.mark.parametrize("head", sorted(SPEC_CANDIDATE))
@pytest.mark.parametrize("fields", [{"hypothesis_id": "2026-10-02_x"},
                                    {"skill": RESOLVE_SKILL},
                                    {"skill": "/review-hypotheses"},
                                    {"hypothesis_id": "2026-10-02_x",
                                     "skill": RESOLVE_SKILL}])
def test_resolve_goals_file_pending_whatever_their_candidate_head(head, fields):
    """: the sq-009 handler must file `idea:sq-009-<slug>`, so the head alone
    parked every resolve goal as a candidate (21 stranded, 3 past resolves_by)."""
    assert _route(f"{head}:sq-009-x", **fields) == "pending"


@pytest.mark.parametrize("fields", [{}, {"hypothesis_id": ""}, {"hypothesis_id": None},
                                    {"skill": ""}, {"skill": None},
                                    {"skill": "/forge-skill"},
                                    {"skill": "/review-hypotheses-x"},
                                    {"skill": "run /review-hypotheses"}])
def test_a_goal_without_the_resolve_markers_still_files_candidate(fields):
    assert _route("idea:x", **fields) == "candidate"


def test_a_completed_maintain_goal_stays_completed_with_a_hypothesis_id():
    assert _route("maintain:z", "completed", hypothesis_id="2026-10-02_x") == "completed"


@pytest.mark.parametrize("head", sorted(SPEC_CANDIDATE))
@pytest.mark.parametrize("priority", ["HIGH", "high", "High"])
def test_high_goals_file_pending_whatever_their_candidate_head(head, priority):
    """Owner 2026-10-28: "Highs should always be visible". Before this row the base
    tier parked HIGH investigate/idea/maintain goals by origin alone (59 sat parked)."""
    assert _route(f"{head}:x", priority=priority) == "pending"


@pytest.mark.parametrize("priority", ["MEDIUM", "LOW", "", None, "HIGHEST"])
def test_the_high_exemption_is_exact(priority):
    """Positive control for the row above (guard-7059): what is not HIGH still parks."""
    assert _route("investigate:x", priority=priority) == "candidate"


def test_a_completed_maintain_goal_stays_completed_when_high():
    assert _route("maintain:z", "completed", priority="HIGH") == "completed"


UNLISTED = ["spark:x", "successor:g-1-1", "residual:g-1-1", "parent_aspiration:asp-1",
            "failing_test:x", "drift_detected:x", "pending_question:x",
            "investigatex:y", "Idea:x", "", None]


@pytest.mark.parametrize("status", [None, "", "pending", "blocked"])
@pytest.mark.parametrize("signal", UNLISTED)
def test_a_head_no_row_names_is_parked(signal, status):
    """Owner 2026-12-26: "only commit to it if we actually need it". Until that day an unlisted
    head was committed, so the label decided, and 78 of 100 filings went straight into the queue."""
    assert _route(signal, status) == "candidate"


@pytest.mark.parametrize("fields", [{"priority": "HIGH"}, {"hypothesis_id": "2026-10-02_x"},
                                    {"skill": RESOLVE_SKILL}, {"recurring": True}])
@pytest.mark.parametrize("signal", UNLISTED)
def test_what_says_it_is_needed_now_commits_an_unlisted_head(signal, fields):
    """The positive control for the row above: the head was never the reason."""
    assert _route(signal, **fields) == "pending"


def _stamp(kind, **more):
    return {"owner_ask_provenance": {"kind": kind, **more}}


@pytest.mark.parametrize("head", sorted(ir.OWNER_HEADS))
@pytest.mark.parametrize("fields, expected", [
    ({}, "candidate"),                                        # a label the stamp does not know
    ({"priority": "HIGH"}, "pending"),                        # ... and what else commits still does
    (_stamp("cited"), "pending"),
    (_stamp("question"), "pending"),
    (_stamp("user_context"), "pending"),
    (_stamp("interactive", quotes_owner=True), "pending"),
    (_stamp("interactive", quotes_owner=False), "candidate"),
    (_stamp("interactive"), "pending"),                       # stamped before anything looked
    (dict(_stamp("interactive", quotes_owner=False), priority="HIGH"), "pending"),
    (dict(_stamp("none"), priority="HIGH"), "candidate"),     # P7 outranks the filer's HIGH
])
def test_an_owner_label_commits_only_on_the_owners_own_words(head, fields, expected):
    assert _route(f"{head}:x", **fields) == expected


def test_a_label_the_stamp_does_not_know_exempts_nothing():
    """Every filing site stamps before it routes, so a missing stamp is a head infer() does not take
    for the owner's: "user_directive:<msg-id>" went into the queue with no proof asked."""
    for origin in ("user_directive:msg-1", "user_directed", "chat-goal"):
        goal = {"id": "g-1-1", "title": "t", "priority": "MEDIUM", "origin_signal": origin}
        _goal_source.apply_owner_provenance(goal, "autonomous", cite_check=lambda g: False)
        assert "owner_ask_provenance" not in goal, origin
        assert ir.apply(goal, config=ON, source="world", agent_name=AGENT) == "candidate", origin


def test_a_lane_that_is_no_owner_label_needs_no_owner_proof():
    """Every other exempt head commits on the head alone, whatever the stamp says of a session."""
    for head in sorted(SPEC_EXEMPT - ir.OWNER_HEADS):
        assert _route(f"{head}:x", **_stamp("interactive", quotes_owner=False)) == "pending", head


@pytest.mark.parametrize("signal, expected", [
    ("parent_aspiration:asp-1", "pending"), ("spark:x", "pending"),
    ("investigate:x", "candidate"), ("idea:x", "candidate")])
def test_a_new_aspirations_seeds_commit_unless_their_head_is_an_idea(signal, expected):
    """The aspiration passed its own gates and its seeds are its plan. The same goal added later
    is a filing like any other."""
    assert _route(signal, seed=True) == expected
    assert _route(signal) == "candidate"
    assert _route(signal, seed=True, **_stamp("none")) == "candidate"


# ---------------------------------------------------------------------------
# 2. Only "candidate" changes a goal
# ---------------------------------------------------------------------------

def test_apply_writes_candidate():
    goal = {"title": "t", "origin_signal": "idea:x"}
    assert ir.apply(goal, config=ON, source="world", agent_name=AGENT) == "candidate"
    assert goal["status"] == "candidate"


def test_apply_leaves_a_resolve_goal_exactly_as_it_arrived():
    goal = {"title": "t", "origin_signal": "idea:sq-009-x",
            "hypothesis_id": "2026-10-02_x", "skill": RESOLVE_SKILL}
    before = copy.deepcopy(goal)
    assert ir.apply(goal, config=ON, source="world", agent_name=AGENT) == "pending"
    assert goal == before


@pytest.mark.parametrize("signal,status", [("unblock:g-1-1", None),
                                           ("maintain:z", "completed"),
                                           ("unblock:g-1-1", "in-progress"),
                                           ("alert-email:x", "pending")])
def test_apply_leaves_every_other_verdict_untouched(signal, status):
    goal = {"title": "t", "origin_signal": signal}
    if status is not None:
        goal["status"] = status
    before = copy.deepcopy(goal)
    ir.apply(goal, config=ON, source="world", agent_name=AGENT)
    assert goal == before


@pytest.mark.parametrize("status", [None, "pending"])
def test_apply_leaves_a_high_goal_exactly_as_it_arrived(status):
    goal = {"title": "t", "origin_signal": "investigate:x", "priority": "HIGH"}
    if status is not None:
        goal["status"] = status
    before = copy.deepcopy(goal)
    assert ir.apply(goal, config=ON, source="world", agent_name=AGENT) == "pending"
    assert goal == before


@pytest.mark.parametrize("typed, stored, status", [("high", "HIGH", "pending"), ("High", "HIGH", "pending"),
                                                   (" medium", "MEDIUM", "candidate"), ("low", "LOW", "candidate")])
def test_apply_stores_the_priority_in_the_spelling_the_selector_reads(typed, stored, status):
    """The door read "high" as HIGH while the selector ranks a word it does not know as MEDIUM:
    the goal walked in as urgent and then waited its turn."""
    goal = {"title": "t", "origin_signal": "investigate:x", "priority": typed}
    assert ir.apply(goal, config=ON, source="world", agent_name=AGENT) == status
    assert goal["priority"] == stored


@pytest.mark.parametrize("word", ["URGENT", "", None])
def test_apply_leaves_a_word_that_is_no_priority_as_it_was_typed(word):
    goal = {"title": "t", "origin_signal": "investigate:x", "priority": word}
    ir.apply(goal, config=ON, source="world", agent_name=AGENT)
    assert goal["priority"] == word


def test_apply_with_the_flag_off_changes_nothing_for_any_head_or_status():
    for head in sorted(SPEC_CANDIDATE | SPEC_EXEMPT | {"spark", ""}):
        for status in (None, "pending", "completed", "in-progress"):
            for source, agent in (("world", AGENT), ("world", ""),
                                  ("agent", AGENT)):
                goal = {"title": "t", "origin_signal": f"{head}:x"}
                if status is not None:
                    goal["status"] = status
                before = copy.deepcopy(goal)
                ir.apply(goal, config=ir.OFF, source=source, agent_name=agent)
                assert goal == before, (head, status, source, agent)


def test_apply_files_the_owner_pending_through_the_shared_predicate():
    goal = {"title": "t", "origin_signal": "investigate:x"}
    assert ir.apply(goal, config=ON, source="world", agent_name="") == "pending"
    assert "status" not in goal


def test_apply_passes_the_seed_through():
    goal = {"title": "t", "origin_signal": "spark:x"}
    assert ir.apply(goal, config=ON, source="world", agent_name=AGENT, seed=True) == "pending"
    assert "status" not in goal
    assert ir.apply(goal, config=ON, source="world", agent_name=AGENT) == "candidate"


@pytest.mark.parametrize("path", ["CLAUDE.md", "core/config/cognitive-primitives-digest.md"])
def test_high_is_defined_in_the_same_words_where_goals_are_written(path):
    """HIGH is the one word that commits a goal, so the texts an agent files from must say it as
    the door does, whole: the part about the fleet's own tools is the part that gets forgotten.
    They write `HIGH` in backticks."""
    root = Path(__file__).resolve().parents[3]
    text = " ".join((root / path).read_text(encoding="utf-8").replace("`", "").split())
    assert ir.HIGH_MEANS in text


def test_the_notice_says_what_would_have_committed_the_goal():
    plain = ir.parked_notice({"title": "t", "origin_signal": "spark:x"})
    assert "parked as a candidate" in plain and "a goal you hold, do it there" in plain
    for stamp in (_stamp("interactive", quotes_owner=False), _stamp("none")):
        owner = ir.parked_notice(dict({"origin_signal": "user_directive:x"}, **stamp))
        assert "quotes nothing the owner typed" in owner and "their own words" in owner, stamp
        # guard-5593: neither names the one word that walks past the door
        assert "HIGH" not in plain + owner


def test_the_notice_names_a_way_back_that_the_tool_takes_and_that_needs_proof():
    """What a parked goal holds up is known to its filer only (2026-12-27: a goal the owner had
    asked for waited eight hours for a parked one). The command must be one groom.py takes, in the
    queue the goal is in, and it works for a goal under way that records the wait."""
    import groom
    for source in ("world", "agent"):
        notice = ir.parked_notice({"title": "t", "origin_signal": "spark:x"}, source)
        for said in ("in this queue", "add it to the blocked_by of the goal that waits", "replaces the list"):
            assert said in notice, said
        command = re.search(r": bash core/scripts/groom-verdict\.sh (.+)\.$", notice).group(1)
        args = groom.build_parser().parse_args(
            ["verdict", *shlex.split(re.sub(r"<[^>]+>", "g-1-2", command))])
        assert (args.source, args.goal, args.verdict, args.cites, args.evidence) == (
            source, "g-1-2", "promote", "g-1-2", "g-1-2")

    def check(waiter_status, blocked_by):
        asps = [{"id": "asp-1", "status": "active", "goals": [
            {"id": "g-1-2", "priority": "MEDIUM", "status": waiter_status, "blocked_by": blocked_by}]}]
        return groom.check_necessity({"id": "g-1-1", "priority": "MEDIUM"}, args.necessity,
                                     args.cites, asps)
    assert check("in-progress", ["g-1-1"]) == "NECESSITY blocker cites g-1-2"
    for waiter in (("pending", ["g-1-1"]), ("in-progress", [])):    # can wait itself; waits for nothing
        with pytest.raises(groom.GroomError):
            check(*waiter)


# ---------------------------------------------------------------------------
# 3. Config
# ---------------------------------------------------------------------------

def _root_with_config(tmp_path: Path, text: str | None) -> Path:
    cfg = tmp_path / "core" / "config"
    cfg.mkdir(parents=True)
    if text is not None:
        (cfg / "aspirations.yaml").write_text(text, encoding="utf-8")
    return tmp_path


LISTS = ("  candidate_origins: [investigate, idea, maintain]\n"
         "  exempt_origins: [unblock, alert-email]\n")


@pytest.mark.parametrize("text", [
    None,                                               # no file
    "other_block: {a: 1}\n",                            # no block
    "candidate_tier:\n" + LISTS,                        # no enabled key
    "candidate_tier:\n  enabled: false\n" + LISTS,
    "candidate_tier:\n  enabled: 'true'\n" + LISTS,     # a string is not true
    "candidate_tier:\n  enabled: true\n  candidate_origins: investigate\n"
    "  exempt_origins: [unblock]\n",                    # a list that is not a list
    "candidate_tier: [\n",                              # unparseable
    "- candidate_tier\n- enabled\n",                    # a list document ()
    "just a scalar\n",                                  # a scalar document ()
])
def test_config_reads_off_unless_literally_enabled(tmp_path, text):
    assert ir.load_config(_root_with_config(tmp_path, text)) == ir.OFF


def test_config_with_non_utf8_bytes_reads_off_and_says_so(tmp_path, capsys):
    """A 0xff byte raised UnicodeDecodeError out of the loader, and the loader
    runs on every add-goal (g-353-164)."""
    root = _root_with_config(tmp_path, None)
    (root / "core" / "config" / "aspirations.yaml").write_bytes(
        b"candidate_tier:\n  enabled: true\n\xff\xfe\n")
    assert ir.load_config(root) == ir.OFF
    assert "[intake-route] WARN" in capsys.readouterr().err


@pytest.mark.parametrize("text", [
    "candidate_tier: [\n",                              # unparseable
    "- candidate_tier\n- enabled\n",                    # a list document
    "just a scalar\n",                                  # a scalar document
    "candidate_tier:\n  enabled: true\n  candidate_origins: investigate\n"
    "  exempt_origins: [unblock]\n",                    # enabled, origin list not a list
])
def test_a_config_that_cannot_be_used_reads_off_and_says_so(tmp_path, text, capsys):
    """OFF is the right answer (I1), but it must not be BYTE-IDENTICAL to a flag
    that is simply off (guard-424, rb-6115): one line on stderr."""
    assert ir.load_config(_root_with_config(tmp_path, text)) == ir.OFF
    err = capsys.readouterr().err
    assert "[intake-route] WARN" in err and "reads OFF" in err


@pytest.mark.parametrize("text", [
    None,                                               # no file
    "",                                                 # an empty file
    "other_block: {a: 1}\n",                            # no block
    "candidate_tier:\n" + LISTS,                        # no enabled key
    "candidate_tier:\n  enabled: false\n" + LISTS,
])
def test_a_config_that_is_simply_off_stays_silent(tmp_path, text, capsys):
    """The positive control for the warning above: off by configuration is not noise."""
    assert ir.load_config(_root_with_config(tmp_path, text)) == ir.OFF
    assert capsys.readouterr().err == ""


def test_config_on(tmp_path):
    cfg = ir.load_config(_root_with_config(
        tmp_path, "candidate_tier:\n  enabled: true\n" + LISTS))
    assert cfg["enabled"] is True
    assert cfg["candidate_origins"] == {"investigate", "idea", "maintain"}
    assert cfg["exempt_origins"] == {"unblock", "alert-email"}


def _add_body(root: Path) -> None:
    """Put the vessel's body verb beside the workspace `root` (body_manners.body_present)."""
    verb = root.parent / "bin" / "body.sh"
    verb.parent.mkdir()
    verb.write_text("#!/bin/sh\n", encoding="utf-8")


def test_a_mind_with_a_body_has_no_candidate_tier(tmp_path):
    root = _root_with_config(tmp_path / "workspace", "candidate_tier:\n  enabled: true\n" + LISTS)
    assert _route("idea:a-subject", config=ir.load_config(root), priority="MEDIUM") == "candidate"
    _add_body(root)
    assert ir.load_config(root) == ir.OFF
    assert _route("idea:a-subject", config=ir.load_config(root), priority="MEDIUM") == "pending"


def test_repo_config_flag_is_a_literal_bool_with_the_spec_lists():
    """The shipped flag VALUE is not pinned here. B6 () flips it in this
    very file, and a test that hard-codes False goes red on the flip and invites
    the "fix" that turns the flag back off (g-353-164). The loader must agree with
    the literal whichever way it ships."""
    import yaml
    block = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))["candidate_tier"]
    assert isinstance(block["enabled"], bool)
    assert set(block["candidate_origins"]) == SPEC_CANDIDATE
    assert set(block["exempt_origins"]) == SPEC_EXEMPT
    assert ir.load_config(PROJECT_ROOT)["enabled"] is block["enabled"]


# ---------------------------------------------------------------------------
# 4. One user-context predicate
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("source,agent,expected", [
    ("world", "", True), (" World ", None, True), ("world", AGENT, False),
    ("agent", "", False), (None, "", False)])
def test_world_user_context(source, agent, expected):
    assert world_user_context(source, agent) is expected


# ---------------------------------------------------------------------------
# 5. Placement: after the origin-signal gate, at both daemon write sites
# ---------------------------------------------------------------------------

def _span(text: str, start_marker: str) -> str:
    start = text.index(start_marker)
    end = text.find("\ndef ", start + 1)
    return text[start:end if end != -1 else len(text)]


@pytest.mark.parametrize("fn", ["def _run_add_goal_pipeline(", "def add(ctx)"])
def test_both_write_sites_route_after_the_origin_signal_gate(fn):
    body = _span(DAEMON_PATH.read_text(encoding="utf-8"), fn)
    assert "_origin_signal_eval(" in body
    assert "_intake_route_apply(" in body
    assert body.index("_origin_signal_eval(") < body.index("_intake_route_apply(")


CLI_PATH = CORE_SCRIPTS / "aspirations.py"
# The calls that route a goal: the add-goal pipeline, the shared helper the
# direct-append sites use, and the hook the defer-gate Unblock filers receive.
_ROUTING_CALLS = {"_run_add_goal_pipeline", "_route_new_goal", "route"}
# These MOVE a goal that already exists, so it keeps the status it has:
# routing it again would park a pending goal as a candidate just for moving.
_MOVE_ONLY = {"_rehome_recurring_goals", "rehome_goal"}


def _goal_appends(path: Path):
    """Yield (function, appended name) for every `<x>.setdefault("goals",
    []).append(n)` or `<x>["goals"].append(n)` (or .extend) in a top-level
    function of `path`."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("append", "extend") and node.args):
                continue
            recv = node.func.value
            on_goals = (
                (isinstance(recv, ast.Call) and isinstance(recv.func, ast.Attribute)
                 and recv.func.attr == "setdefault" and recv.args
                 and isinstance(recv.args[0], ast.Constant)
                 and recv.args[0].value == "goals")
                or (isinstance(recv, ast.Subscript)
                    and isinstance(recv.slice, ast.Constant)
                    and recv.slice.value == "goals"))
            if on_goals:
                arg = node.args[0]
                yield fn, (arg.id if isinstance(arg, ast.Name) else None)


def _routed_names(fn: ast.FunctionDef) -> set:
    names = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            called = (f.id if isinstance(f, ast.Name)
                      else f.attr if isinstance(f, ast.Attribute) else None)
            if called in _ROUTING_CALLS:
                names.update(a.id for a in node.args if isinstance(a, ast.Name))
    return names


@pytest.mark.parametrize("path", [DAEMON_PATH, CLI_PATH], ids=["daemon", "cli"])
def test_every_direct_goal_append_is_routed_or_a_named_move(path):
    sites = list(_goal_appends(path))
    assert sites, f"no goal-append site found in {path.name}: the scan is broken"
    unrouted = [(fn.name, name) for fn, name in sites
                if fn.name not in _MOVE_ONLY
                and (name is None or name not in _routed_names(fn))]
    assert not unrouted, (
        f"{path.name} appends a goal the routing check never saw: {unrouted}. "
        f"Pass it through _route_new_goal before appending; only a function "
        f"that MOVES an existing record belongs in _MOVE_ONLY.")


def test_the_move_only_names_are_real_append_sites():
    named = ({fn.name for fn, _ in _goal_appends(DAEMON_PATH)}
             | {fn.name for fn, _ in _goal_appends(CLI_PATH)})
    assert _MOVE_ONLY <= named, f"stale _MOVE_ONLY entries: {_MOVE_ONLY - named}"


# ---------------------------------------------------------------------------
# 6. The production door: a fixture daemon, flag on and off
# ---------------------------------------------------------------------------

def _make_world(tmp: Path) -> Path:
    world = tmp / "world"
    world.mkdir(parents=True, exist_ok=True)
    asp = {"id": "asp-994", "title": "intake routing fixtures",
           "motivation": "g-353-64 B2 regression", "scope": "project",
           "priority": "MEDIUM", "status": "active",
           "created": "2026-10-01T00:00:00", "goals": []}
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _add_goal(port: int, title: str, origin_signal: str, **extra) -> int:
    return _post_goal(port, title, origin_signal, **extra)[0]


def _post_goal(port: int, title: str, origin_signal: str, source: str = "world", **extra):
    """(HTTP code, response body) of one add-goal."""
    body = {"title": title,
            "description": "seeded by test_intake_route_gate (g-353-64)",
            "priority": "MEDIUM", "participants": ["agent"],
            "origin_signal": origin_signal,
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
            **extra}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/add-goal?asp_id=asp-994&source={source}",
        data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, {}


def _status_of(world: Path, title: str):
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("title") == title:
                    return g.get("status")
    return None


def _add_aspiration(port: int, goals: list, source: str = "world"):
    """(HTTP code, response body) of one whole aspiration."""
    body = {"title": "intake routing batch fixture",
            "motivation": "g-353-64 B2 regression", "scope": "project",
            "priority": "MEDIUM", "status": "active", "goals": goals}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/add?source={source}",
        data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, {}


def _embedded(title: str, origin_signal: str, **extra) -> dict:
    return {"title": title, "description": "embedded by test_intake_route_gate",
            "status": "pending", "priority": "MEDIUM", "blocked_by": [],
            "participants": ["agent"], "origin_signal": origin_signal,
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
            **extra}


def _write_config(df, flag_on: bool) -> None:
    """The repo's own config in the fixture, with only the flag varied. It is
    read per request, so writing it after the daemon starts is enough."""
    text = CONFIG_PATH.read_text(encoding="utf-8")
    want = "true" if flag_on else "false"
    # Set the flag explicitly in BOTH directions: the repo ships it either way, and
    # a one-way false->true replace goes red once B6 flips it ().
    text, n = re.subn(r"(candidate_tier:\n  enabled: )(?:true|false)", r"\g<1>" + want,
                      text, count=1)
    assert n == 1
    cfg = df.project_root / "core" / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "aspirations.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def local_backend(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")  # guard-955: never the live store


@pytest.mark.parametrize("flag_on", [True, False])
def test_fixture_daemon_routes_by_origin(local_backend, flag_on):
    with tempfile.TemporaryDirectory() as tmp:
        world = _make_world(Path(tmp))
        with DaemonFixture(world, agent=AGENT) as df:
            _write_config(df, flag_on)
            assert _add_goal(df.port, "intake fixture investigate",
                             "investigate:fixture") == 200
            assert _add_goal(df.port, "intake fixture alert",
                             "alert-email:fixture") == 200
            assert _add_goal(df.port, "intake fixture resolve", "idea:sq-009-fixture",
                             hypothesis_id="2026-10-02_fixture",
                             skill=RESOLVE_SKILL) == 200
            assert _add_goal(df.port, "intake fixture high", "investigate:fixture-high",
                             priority="HIGH") == 200
            code, unlisted = _post_goal(df.port, "intake fixture unlisted", "successor:g-1-1")
            assert code == 200
            _code, high = _post_goal(df.port, "intake fixture unlisted high", "successor:g-1-1",
                                     priority="HIGH")
            shutil.copy(world / "aspirations.jsonl", df.project_root / "agents" / AGENT)
            code, own = _post_goal(df.port, "intake fixture own queue", "successor:g-1-2", source="agent")
            assert code == 200
        # the filer is told, and only when the goal was parked, with the command for its own queue
        told = lambda r: "".join(w for w in r.get("warnings") or [] if "parked as a candidate" in w)  # noqa: E731
        assert bool(told(unlisted)) is bool(told(own)) is flag_on and not told(high)
        assert "groom-verdict.sh --goal" in told(unlisted) or not flag_on
        assert "groom-verdict.sh --source agent --goal" in told(own) or not flag_on
        assert _status_of(world, "intake fixture unlisted") == (
            "candidate" if flag_on else "pending")
        assert _status_of(world, "intake fixture unlisted high") == "pending"
        assert _status_of(world, "intake fixture investigate") == (
            "candidate" if flag_on else "pending")
        assert _status_of(world, "intake fixture alert") == "pending"
        assert _status_of(world, "intake fixture resolve") == "pending"
        assert _status_of(world, "intake fixture high") == "pending"


def test_fixture_daemon_files_a_medium_goal_pending_in_a_mind_with_a_body(local_backend):
    """: the resident's own goal is offered at once, with the flag on."""
    with tempfile.TemporaryDirectory() as tmp:
        world = _make_world(Path(tmp))
        with DaemonFixture(world, agent=AGENT) as df:
            _write_config(df, True)
            _add_body(df.project_root)
            assert _add_goal(df.port, "intake fixture own subject", "idea:fixture",
                             priority="MEDIUM") == 200
        assert _status_of(world, "intake fixture own subject") == "pending"


@pytest.mark.parametrize("flag_on", [True, False])
def test_fixture_daemon_files_the_optional_product_outcome_in_every_lane(local_backend, flag_on):
    """ (a) and the lanes check. `product_outcome` is optional and never required: a goal that
    carries it is filed, not refused, and files exactly where the same goal without it files, in the
    candidate lane and in both exempt lanes. It was refused 400 unknown_goal_field until it was
    registered in _goal_fields (gate goal-field-allowlist, which --override-all does not cover), so
    routing, which never reads it, was never reached."""
    outcome = "shortens the time from a change to a measured product effect"
    lanes = [("investigate", "investigate:fixture-po", "candidate" if flag_on else "pending"),
             ("alert", "alert-email:fixture-po", "pending"),
             ("unblock", "unblock:fixture-po", "pending")]
    with tempfile.TemporaryDirectory() as tmp:
        world = _make_world(Path(tmp))
        with DaemonFixture(world, agent=AGENT) as df:
            _write_config(df, flag_on)
            for lane, origin, _expected in lanes:
                assert _add_goal(df.port, f"po {lane} without", origin) == 200
                assert _add_goal(df.port, f"po {lane} with", origin, product_outcome=outcome) == 200
        for lane, _origin, expected in lanes:
            assert _status_of(world, f"po {lane} without") == expected
            assert _status_of(world, f"po {lane} with") == expected
        kept = {g["title"]: g.get("product_outcome") for g in _goals_of(world)}
        assert kept["po investigate with"] == outcome and kept["po investigate without"] is None


@pytest.mark.parametrize("flag_on", [True, False])
def test_fixture_daemon_routes_a_whole_aspiration_by_origin(local_backend, flag_on):
    with tempfile.TemporaryDirectory() as tmp:
        world = _make_world(Path(tmp))
        with DaemonFixture(world, agent=AGENT) as df:
            _write_config(df, flag_on)
            code, answer = _add_aspiration(df.port, [
                _embedded("intake batch investigate", "investigate:fixture"),
                _embedded("intake batch seed", "parent_aspiration:fixture"),
                _embedded("intake batch alert", "alert-email:fixture"),
                _embedded("intake batch resolve", "idea:sq-009-fixture",
                          hypothesis_id="2026-10-02_fixture",
                          skill=RESOLVE_SKILL)])
            assert code == 200, answer
            shutil.copy(world / "aspirations.jsonl", df.project_root / "agents" / AGENT)
            code, own = _add_aspiration(
                df.port, [_embedded("intake batch own queue", "investigate:own")], source="agent")
            assert code == 200, own
        # the filer is told which seed was parked, by its title, and of no other
        for response, title, queue in ((answer, "intake batch investigate", ""),
                                       (own, "intake batch own queue", " --source agent")):
            told = [w for w in response.get("warnings") or [] if "parked as a candidate" in w]
            assert [w.split(":")[0] for w in told] == ([title] if flag_on else [])
            assert all(f"groom-verdict.sh{queue} --goal" in w for w in told)
        assert _status_of(world, "intake batch investigate") == (
            "candidate" if flag_on else "pending")
        assert _status_of(world, "intake batch seed") == "pending"      # its aspiration's plan
        assert _status_of(world, "intake batch alert") == "pending"
        assert _status_of(world, "intake batch resolve") == "pending"


def _rewrite_goals(port: int, goals: list):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/update?asp_id=asp-994&source=world",
        data=json.dumps({"goals": goals}).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, {}


def _goals_of(world: Path) -> list:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            return json.loads(line).get("goals", [])
    return []


@pytest.mark.parametrize("flag_on", [True, False])
def test_fixture_daemon_routes_a_goal_added_by_a_rewrite(local_backend, flag_on):
    """A goal NEW to the queue that arrives through a whole-aspiration rewrite
    (aspirations-update.sh) is routed as add-goal would route it; the goal that
    was already there keeps its status even though its head is a candidate
    origin, and the response says the new goal used the wrong door."""
    with tempfile.TemporaryDirectory() as tmp:
        world = _make_world(Path(tmp))
        with DaemonFixture(world, agent=AGENT) as df:
            _write_config(df, flag_on)
            assert _add_goal(df.port, "rewrite existing", "alert-email:fixture") == 200
            existing = [dict(g, origin_signal="investigate:fixture-existing")
                        for g in _goals_of(world)]
            code, body = _rewrite_goals(df.port, existing + [
                dict(_embedded("rewrite new", "investigate:fixture-rewrite"),
                     id="g-994-90")])
        assert code == 200
        assert _status_of(world, "rewrite existing") == "pending"
        assert _status_of(world, "rewrite new") == (
            "candidate" if flag_on else "pending")
        assert any("g-994-90" in w for w in body.get("warnings", []))


# ---------------------------------------------------------------------------
# 8. The queue's load is not read at the door
# ---------------------------------------------------------------------------

def test_a_full_queue_changes_nothing_at_the_door(tmp_path):
    """Parking is the default, so a full queue has nothing left to park here: the reading that
    says `pressured` is groom.py's to obey, before a promote."""
    import intake_pressure as ip
    root = _root_with_config(tmp_path, "candidate_tier:\n  enabled: true\n" + LISTS
                             + "  pressure:\n    enabled: true\n    target_depth_days: 2\n")
    world = tmp_path / "world"
    empty = ir.load_config(root, world)
    path = ip.reading_path(world)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema": ip.SCHEMA, "state": "pressured"}), encoding="utf-8")
    assert ir.load_config(root, world) == empty
    assert set(empty) == {"enabled", "candidate_origins", "exempt_origins", "world_dir"}
