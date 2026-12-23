"""test_intake_route_gate.py — B2: the candidate tier's routing gate ().

goal-intake-management.md §3 routes a NEW goal by the head of its
origin_signal, and §8 ships the flag dark. WHAT THIS SUITE PINS:

  1. THE ROUTING TABLE, one test per §3 row: flag off, world-source user
     context, every exempt origin, every candidate origin, maintain filed
     completed, a resolve goal (hypothesis_id, or skill /review-hypotheses as
     its first token) filed pending whatever its head (g-353-185), a HIGH goal
     filed pending whatever its head (owner 2026-10-28: HIGH is never parked),
     and the unknown head that FAILS OPEN to pending (I1).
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
  8. INTAKE PRESSURE (§3a, owner directive 2026-10-28): while a fresh shared
     reading says `pressured`, a park origin filed pending parks as a candidate
     unless it is HIGH, names the user or is a resolve goal; every other row is
     unchanged, the flag still governs, and a fixture daemon parks only under a
     fresh pressured reading. A bad pressure block switches off pressure alone.

Run: py -3 -m pytest core/scripts/tests/test_intake_route_gate.py -q
"""

from __future__ import annotations

import ast
import copy
import datetime as dt
import json
import re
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

from _daemon_fixture import DaemonFixture  # noqa: E402
from gates import intake_route as ir  # noqa: E402
from gates.origin_signal import world_user_context  # noqa: E402

AGENT = "alpha"

# §3, verbatim.
# insight_trigger moved from exempt to candidate on 2026-11-13 (owner in chat, "tighten
# these too"; goal-intake-management.md §3): 17 filed in 72 h, 0 completed.
SPEC_CANDIDATE = {"investigate", "idea", "maintain", "insight_trigger"}
# P4 (owner in chat, 2026-11-29): the owner's own lanes (user-directed, chat-goal,
# pending_question) and the Review Gate's ask (review_request) are exempt. They were
# already committed through the fail-open branch; the label is now explicit.
SPEC_EXEMPT = {"unblock", "alert-email", "failing_test", "drift_detected",
               "user_directive", "user_directed", "decomposition",
               "user-directed", "chat-goal", "pending_question", "review_request"}

ON = {"enabled": True, "candidate_origins": frozenset(SPEC_CANDIDATE),
      "exempt_origins": frozenset(SPEC_EXEMPT)}

# The shape the sq-009 handler files (aspirations-spark SKILL.md): `skill` WITH args.
RESOLVE_SKILL = "/review-hypotheses --hypothesis 2026-10-02_x"


def _route(origin_signal, status=None, *, config=ON, user_context=False, **fields):
    goal = {"title": "t", "origin_signal": origin_signal, **fields}
    if status is not None:
        goal["status"] = status
    return ir.route_intake(goal, config=config, user_context=user_context)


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
    assert _route(f"{head}:x") == "pending"


@pytest.mark.parametrize("signal", ["investigate:x", "idea:forge-ready-y",
                                    "maintain:z"])
def test_candidate_origins_file_candidate(signal):
    assert _route(signal) == "candidate"


@pytest.mark.parametrize("status", [None, "pending"])
def test_maintain_not_completed_files_candidate(status):
    assert _route("maintain:z", status) == "candidate"


def test_maintain_filed_completed_stays_completed():
    assert _route("maintain:z", "completed") == "completed"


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


@pytest.mark.parametrize("signal", ["spark:x", "investigatex:y", "Idea:x", "",
                                    None])
def test_unknown_heads_fail_open_to_pending(signal):
    assert _route(signal) == "pending"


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
                                           ("spark:x", None),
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
    body = {"title": title,
            "description": "seeded by test_intake_route_gate (g-353-64)",
            "priority": "MEDIUM", "participants": ["agent"],
            "origin_signal": origin_signal,
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
            **extra}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/add-goal?asp_id=asp-994&source=world",
        data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def _status_of(world: Path, title: str):
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("title") == title:
                    return g.get("status")
    return None


def _add_aspiration(port: int, goals: list) -> int:
    body = {"title": "intake routing batch fixture",
            "motivation": "g-353-64 B2 regression", "scope": "project",
            "priority": "MEDIUM", "status": "active", "goals": goals}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/add?source=world",
        data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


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
    # Pressure (§3a) is forced on the same way, so no test here pins its shipped value.
    text, n = re.subn(r"(\n  pressure:\n    enabled: )(?:true|false)", r"\g<1>true", text, count=1)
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
            assert _add_aspiration(df.port, [
                _embedded("intake batch investigate", "investigate:fixture"),
                _embedded("intake batch alert", "alert-email:fixture"),
                _embedded("intake batch resolve", "idea:sq-009-fixture",
                          hypothesis_id="2026-10-02_fixture",
                          skill=RESOLVE_SKILL)]) == 200
        assert _status_of(world, "intake batch investigate") == (
            "candidate" if flag_on else "pending")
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
# 8. Intake pressure (§3a)
# ---------------------------------------------------------------------------

PARK = frozenset({"successor", "investigation", "program-change-proposal"})
PRESSED = dict(ON, park_origins=PARK, pressured=True)


@pytest.mark.parametrize("head", sorted(PARK))
@pytest.mark.parametrize("status", [None, "", "pending"])
def test_pressure_parks_a_park_origin_filed_pending(head, status):
    assert _route(f"{head}:x", status, config=PRESSED) == "candidate"


@pytest.mark.parametrize("fields", [
    {"priority": "HIGH"}, {"priority": "high"},
    {"participants": ["agent", "user"]}, {"participants": [" User "]},
    {"participants": "user"},
    {"hypothesis_id": "2026-10-02_x"}, {"skill": RESOLVE_SKILL},
])
def test_pressure_never_parks_high_work_the_users_or_a_resolve_goal(fields):
    assert _route("successor:x", config=PRESSED, **fields) == "pending"


@pytest.mark.parametrize("fields", [
    {"priority": "MEDIUM"}, {"priority": None}, {"participants": ["agent"]},
    {"participants": []}, {"participants": "agent"}, {"participants": ["users"]},
])
def test_the_pressure_exemptions_are_exact(fields):
    """Positive control for the row above: what is not HIGH and not the user's parks."""
    assert _route("successor:x", config=PRESSED, **fields) == "candidate"


@pytest.mark.parametrize("status", ["completed", "in-progress", "blocked", "candidate"])
def test_pressure_parks_only_goals_filed_pending(status):
    goal = {"title": "t", "origin_signal": "successor:x", "status": status}
    before = copy.deepcopy(goal)
    assert ir.apply(goal, config=PRESSED, source="world", agent_name=AGENT) != "candidate"
    assert goal == before


def test_without_pressure_a_park_origin_files_pending():
    assert _route("successor:x", config=dict(PRESSED, pressured=False)) == "pending"
    assert _route("successor:x", config=ON) == "pending"    # a config without the keys


@pytest.mark.parametrize("head", sorted(SPEC_EXEMPT))
def test_an_exempt_row_outranks_pressure(head):
    """I3: even a park list that named a detection lane could not park it."""
    assert _route(f"{head}:x", config=dict(PRESSED, park_origins=PARK | {head})) == "pending"


def test_pressure_leaves_the_candidate_rows_as_they_were():
    assert _route("idea:x", config=PRESSED) == "candidate"
    assert _route("maintain:z", "completed", config=PRESSED) == "completed"
    assert _route("idea:sq-009-x", config=PRESSED, hypothesis_id="2026-10-02_x") == "pending"


@pytest.mark.parametrize("signal", ["spark:x", "residual:g-1-1", "parent_aspiration:asp-1",
                                    "Successor:x", "", None])
def test_heads_outside_the_park_list_still_fail_open_under_pressure(signal):
    assert _route(signal, config=PRESSED) == "pending"


def test_the_owner_files_pending_under_pressure():
    assert _route("successor:x", config=PRESSED, user_context=True) == "pending"


def test_flag_off_ignores_pressure():
    off = dict(ir.OFF, park_origins=PARK, pressured=True)
    for status in (None, "pending", "completed"):
        assert _route("successor:x", status, config=off) == (status or "pending")


PRESSURE = ("  pressure:\n    enabled: true\n    enter_depth_days: 21\n"
            "    exit_depth_days: 14\n    recompute_hours: 6\n    stale_after_hours: 24\n"
            "    park_origins: [successor, investigation]\n"
            "    promote_cap_under_pressure: 0\n")
EVICTION = "aspirations_eviction:\n  age_days: 3\n"


def _pressure_root(tmp_path: Path, pressure: str = PRESSURE) -> Path:
    return _root_with_config(tmp_path, "candidate_tier:\n  enabled: true\n" + LISTS
                             + pressure + EVICTION)


def _put_reading(world: Path, block: dict, eviction: dict, **over) -> None:
    import intake_pressure as ip
    cfg = ip.parse_config({"pressure": dict(block, enabled=True)}, eviction)
    doc = {"schema": ip.SCHEMA, "computed_at": dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
           "computed_by": "fixture", "controls_pass": True, "config": ip.meaning(cfg),
           "state": "pressured", "depth_days": 60.0}
    doc.update(over)
    path = ip.reading_path(world)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _test_block():
    import yaml
    doc = yaml.safe_load("candidate_tier:\n" + PRESSURE + EVICTION)
    return doc["candidate_tier"]["pressure"], doc["aspirations_eviction"]


def test_config_reads_the_park_list_and_no_pressure_without_a_world(tmp_path):
    cfg = ir.load_config(_pressure_root(tmp_path))
    assert cfg["park_origins"] == {"successor", "investigation"} and cfg["pressured"] is False


@pytest.mark.parametrize("over,pressured", [
    ({}, True),
    ({"state": "normal"}, False),
    ({"computed_at": "2026-01-01T00:00:00"}, False),          # stale
    ({"controls_pass": False}, False),
    ({"config": {"enter_depth_days": 99.0}}, False),          # other thresholds
])
def test_config_obeys_only_a_fresh_valid_reading(tmp_path, over, pressured):
    root, world = _pressure_root(tmp_path), tmp_path / "world"
    _put_reading(world, *_test_block(), **over)
    assert ir.load_config(root, world)["pressured"] is pressured


def test_config_with_no_reading_is_not_pressured(tmp_path):
    assert ir.load_config(_pressure_root(tmp_path), tmp_path / "world")["pressured"] is False


def test_a_bad_pressure_block_switches_off_pressure_alone_and_says_so(tmp_path, capsys):
    root = _pressure_root(tmp_path, PRESSURE.replace("exit_depth_days: 14", "exit_depth_days: 30"))
    _put_reading(tmp_path / "world", *_test_block())
    cfg = ir.load_config(root, tmp_path / "world")
    # the fixture's own LISTS, not the repo spec: the two parted on 2026-11-13
    assert cfg["enabled"] is True and cfg["candidate_origins"] == {"investigate", "idea", "maintain"}
    assert cfg["park_origins"] == frozenset() and cfg["pressured"] is False
    assert "[intake-pressure] WARN" in capsys.readouterr().err


def test_repo_config_park_origins_are_the_spec_set():
    """§3a. parent_aspiration is not one: create-aspiration stamps it on the seeds of
    user-directed aspirations too. Changing this set is a reviewed step: update the
    config comment and the spec with it."""
    import yaml
    pressure = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))["candidate_tier"]["pressure"]
    assert set(pressure["park_origins"]) == PARK
    assert not PARK & (SPEC_CANDIDATE | SPEC_EXEMPT)


def _publish_repo_reading(world: Path, state: str) -> None:
    """A fresh shared reading in the fixture world, valid under the repo config."""
    import yaml
    doc = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    _put_reading(world, doc["candidate_tier"]["pressure"], doc["aspirations_eviction"],
                 state=state, depth_days=60.0 if state == "pressured" else 5.0)


@pytest.mark.parametrize("flag_on,reading,parked", [
    (True, "pressured", True), (True, "normal", False), (True, None, False),
    (False, "pressured", False),
])
def test_fixture_daemon_parks_optional_work_only_under_pressure(local_backend, flag_on,
                                                                 reading, parked):
    with tempfile.TemporaryDirectory() as tmp:
        world = _make_world(Path(tmp))
        if reading:
            _publish_repo_reading(world, reading)
        with DaemonFixture(world, agent=AGENT) as df:
            _write_config(df, flag_on)
            assert _add_goal(df.port, "pressure successor", "successor:asp-994") == 200
            assert _add_goal(df.port, "pressure successor high", "successor:asp-994-high",
                             priority="HIGH") == 200
            assert _add_goal(df.port, "pressure successor user", "successor:asp-994-user",
                             participants=["agent", "user"]) == 200
            assert _add_goal(df.port, "pressure alert", "alert-email:fixture") == 200
        assert _status_of(world, "pressure successor") == ("candidate" if parked else "pending")
        for title in ("pressure successor high", "pressure successor user", "pressure alert"):
            assert _status_of(world, title) == "pending", title
