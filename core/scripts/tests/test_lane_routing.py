"""test_lane_routing.py — the shared routing breadcrumb (LLM-reduction item 329).

Precheck 0.5b.12 posted its own routing breadcrumb under a shared, durable
cooldown (g-115-3414) because a hand-posted one was duplicated once per agent
per iteration. Lanes 0.5b.13 and 0.5b.15-0.5b.18 and 0.5b.23 still told the model
to "route by lane exactly as 0.5b.12" by hand, with no cooldown. `_lane_routing`
is 0.5b.12's mechanism moved so every lane takes it through `--post-routing`.

Hermetic: posts go to an injected recorder or `no_board`, board reads come from
a JSON fixture (`board_log_path`) or an injected reader, and no test touches a
daemon, a board, or live agent state.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SCRIPTS.parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _lane_routing as lr  # noqa: E402

NOW = dt.datetime(2026, 12, 20, 12, 0, 0)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class Board:
    """An injected transport: records posts, serves them back as a board read."""

    def __init__(self, read_ok=True):
        self.posts, self.read_ok = [], read_ok

    def read(self, window):
        return list(self.posts), self.read_ok

    def post(self, tags, body):
        self.posts.append({"timestamp": NOW.isoformat(timespec="seconds"),
                           "tags": tags.split(","), "body": body})
        return True, "posted"


def _route(hits, board, self_agent="alpha", **kw):
    return lr.route_hits(hits, lane="test-lane", owner_of=lr.owner_of_goal,
                         describe=lambda h, lane: "body %s %s" % (h["goal_id"], lane),
                         self_agent=self_agent, now=NOW, post=True,
                         transport=(board.read, board.post), **kw)


def test_another_agents_hit_posts_once_then_the_cooldown_suppresses_it():
    board = Board()
    hit = {"goal_id": "g-1-1", "intended_agent": "bravo"}
    first = _route([hit], board)
    assert [p["goal_id"] for p in first["routing_posted"]] == ["g-1-1"]
    assert board.posts[0]["tags"] == ["test-lane-routed", "g-1-1", "lane:bravo"]
    # A second agent's run inside 24 h reads that post and does not re-post it.
    second = _route([hit], board, self_agent="charlie")
    assert second["routing_posted"] == [] and second["routing_suppressed_count"] == 1
    assert len(board.posts) == 1


def test_a_self_owned_or_claimable_hit_never_posts():
    board = Board()
    out = _route([{"goal_id": "g-1-1", "intended_agent": "alpha"},
                  {"goal_id": "g-1-2", "intended_agent": "either"},
                  {"goal_id": "g-1-3"},
                  {"goal_id": "g-1-4", "intended_agent": "bravo", "claimed_by": "alpha"}],
                 board)
    assert board.posts == [] and out["routing_eligible_count"] == 0
    assert out["routing_self_owned_count"] == 4


def test_an_unreadable_board_degrades_and_still_posts():
    """Fail-OPEN: a cooldown that failed closed would hide routing behind a board fault."""
    board = Board(read_ok=False)
    out = _route([{"goal_id": "g-1-1", "intended_agent": "bravo"}], board)
    assert out["routing_cooldown_degraded"] is True and out["routing_cooldown_read_ok"] is False
    assert [p["goal_id"] for p in out["routing_posted"]] == ["g-1-1"]


def test_a_post_stamped_30_days_ahead_does_not_suppress(tmp_path):
    log = tmp_path / "future.json"
    log.write_text(json.dumps([{
        "timestamp": (NOW + dt.timedelta(days=30)).isoformat(timespec="seconds"),
        "tags": ["test-lane-routed", "g-1-1"]}]), encoding="utf-8")
    out = lr.route_hits([{"goal_id": "g-1-1", "intended_agent": "bravo"}],
                        lane="test-lane", owner_of=lr.owner_of_goal,
                        describe=lambda h, lane: "", self_agent="alpha", now=NOW,
                        post=True, board_log_path=log, no_board=True)
    assert out["routing_suppressed_count"] == 0
    assert out["routing_posted"] == [{"goal_id": "g-1-1", "lane": "bravo", "detail": "no_board"}]


def test_ownership_reads_the_claim_then_the_queue_then_intended():
    assert lr.owner_of_goal({"claimed_by": "bravo", "intended_agent": "either"}) == "bravo"
    assert lr.owner_of_goal({"intended_agent": "either"}, queue_agent="echo") == "echo"
    assert lr.owner_of_goal({"intended_agent": "delta"}) == "delta"
    assert lr.owner_of_goal({"intended_agent": "Either"}) is None
    assert lr.owner_of_goal({}) is None


def test_an_unbound_agent_posts_nothing():
    board = Board()
    out = _route([{"goal_id": "g-1-1", "intended_agent": "bravo"}], board, self_agent="")
    assert board.posts == [] and out["routing_unbound"] is True


def test_a_goal_seen_twice_routes_once():
    board = Board()
    hit = {"goal_id": "g-1-1", "intended_agent": "bravo"}
    out = _route([hit, dict(hit)], board)
    assert len(out["routing_posted"]) == 1 and len(board.posts) == 1


def test_a_lane_breadcrumb_reads_as_metadata_not_as_an_address():
    """`lane:<agent>` is attributive (test_routing_tag_addressing); the new lane tags
    must stay silent exactly as `blocked-signal-routed` does."""
    import peer_surface as ps
    for lane in ("reclaim-defer", "human-blocked", "dependency-cycle",
                 "hypothesis-terminal", "locus", "abandoned-claim"):
        assert ps.suspected_routing_tags([lr.routing_tag(lane), "g-1-1", "lane:bravo"]) == []


def test_blocked_signal_keeps_its_names_and_posts_every_hit():
    """0.5b.12's tests import ROUTING_TAG / _read_recent_routings from the old module,
    and the lane posted for every unsuppressed hit, its own lane's included."""
    bsrc = _load("bsrc_for_lane_routing", "blocked-signal-resolution-check.py")
    assert bsrc.ROUTING_TAG == "blocked-signal-routed"
    assert bsrc._routing_window_str(24.0) == lr.window_str(24.0) == "25h"
    board = Board()
    entry = {"goal_id": "g-2-2", "intended_agent": "either", "verdict": "all_resolved",
             "resolution_basis": "referent_terminal", "days_blocked": 3, "title": "t"}
    out = lr.route_hits([entry], lane="blocked-signal", markers=bsrc._ROUTING_MARKERS,
                        owner_of=lambda e: e.get("intended_agent") or "unknown",
                        describe=bsrc._routing_message, self_agent="alpha", now=NOW,
                        post=True, transport=(board.read, board.post),
                        foreign_only=False, annotate=True)
    assert [p["goal_id"] for p in out["routing_posted"]] == ["g-2-2"]
    assert board.posts[0]["tags"] == ["blocked-signal-routed", "g-2-2", "lane:either"]
    assert "Blocked-signal sweep (0.5b.12): [g-2-2]" in board.posts[0]["body"]
    assert entry["routing_suppressed"] is False and "routing_self_owned_count" not in out


def _world(tmp_path, goals):
    world = tmp_path / "world"
    world.mkdir()
    (world / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-9", "goals": goals}) + "\n", encoding="utf-8")
    return world


def _ago(days):
    return (dt.datetime.now() - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")


def test_surface_returns_only_stale_structured_and_category_c_rows(tmp_path, monkeypatch, capsys):
    add = _load("add_for_lane_routing", "audit-deferred-defers.py")
    goals = [
        {"id": "g-3-1", "status": "pending", "intended_agent": "bravo", "title": "stale",
         "defer_reason": "precondition_unmet: x", "defer_reason_set_at": _ago(40)},
        {"id": "g-3-2", "status": "pending", "title": "fresh",
         "defer_reason": "precondition_unmet: x", "defer_reason_set_at": _ago(1)},
        {"id": "g-3-3", "status": "pending", "intended_agent": "either", "title": "narr",
         "defer_reason": "user must approve this first", "defer_reason_set_at": _ago(2)},
    ]
    monkeypatch.setattr(add, "WORLD_DIR", _world(tmp_path, goals))
    monkeypatch.setattr(add, "_enumerate_agents", lambda: [])
    monkeypatch.setenv("MIND_AGENT", "alpha")
    empty = tmp_path / "board.json"
    empty.write_text("[]", encoding="utf-8")
    assert add.main(["--surface", "--post-routing", "--no-board",
                     "--board-routing-log", str(empty)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "records" not in out and out["stale_structured_count"] == 1
    assert [r["goal_id"] for r in out["stale_structured"]] == ["g-3-1"]
    assert [r["goal_id"] for r in out["narrative_only"]] == ["g-3-3"]
    stale = out["stale_structured"][0]
    assert 39.5 < stale["age_days"] < 40.5 and stale["owner"] == "bravo"
    assert out["narrative_only"][0]["owner"] is None
    # Only the row another agent owns is routed; the `either` row is this agent's.
    assert [p["goal_id"] for p in out["routing_posted"]] == ["g-3-1"]


def test_default_output_keeps_every_record_and_adds_the_stale_count(tmp_path, monkeypatch, capsys):
    add = _load("add_for_lane_routing_default", "audit-deferred-defers.py")
    monkeypatch.setattr(add, "WORLD_DIR", _world(tmp_path, [
        {"id": "g-4-1", "status": "pending", "defer_reason": "precondition_unmet: x",
         "defer_reason_set_at": _ago(40)}]))
    monkeypatch.setattr(add, "_enumerate_agents", lambda: [])
    assert add.main([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["records"]] == ["g-4-1"]
    assert out["stale_structured_count"] == 1 and "routing_posted" not in out


def test_a_queue_row_is_owned_by_the_agent_whose_queue_holds_it():
    add = _load("add_for_lane_routing_owner", "audit-deferred-defers.py")
    assert add._owner({"src": "agent", "agent": "echo", "intended_agent": "either"}) == "echo"
    assert add._owner({"src": "world", "agent": None, "intended_agent": "either"}) is None


def test_hypothesis_terminal_routes_a_partners_claim(monkeypatch, capsys, tmp_path):
    htgc = _load("htgc_for_lane_routing", "hypothesis-terminal-goal-check.py")
    goal = {"id": "g-5-1", "status": "pending", "hypothesis_id": "h1",
            "intended_agent": "either", "claimed_by": "bravo", "title": "t",
            "verification": {"outcomes": ["one"]}}

    def rt_call(method, path, query=None, **kw):
        stage = re.search(r"stage=(\w+)", str(query)).group(1)
        recs = [{"id": "h1", "stage": "resolved", "outcome": "CONFIRMED",
                 "outcome_date": "2026-12-01"}] if stage == "resolved" else []
        return json.dumps({"records": recs})

    monkeypatch.setattr(htgc._rt, "rt_call", rt_call)
    monkeypatch.setattr(htgc._rt, "aspirations_read", lambda source, **k: json.dumps(
        {"aspirations": [{"id": "asp-5", "goals": [dict(goal)]}] if source == "world" else []}))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    empty = tmp_path / "board.json"
    empty.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["x", "--post-routing", "--no-board",
                                      "--board-routing-log", str(empty)])
    assert htgc.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hypothesis_terminal"][0]["action"] == "board-post"
    assert out["routing_posted"] == [{"goal_id": "g-5-1", "lane": "bravo", "detail": "no_board"}]


def test_abandoned_claim_routes_report_only_rows_and_nothing_on_a_mirror_read(tmp_path, monkeypatch):
    acc = _load("acc_for_lane_routing", "abandoned-claim-check.py")
    empty = tmp_path / "board.json"
    empty.write_text("[]", encoding="utf-8")

    class Args:
        cooldown_hours, board_routing_log, no_board = 24.0, str(empty), True

    held = {"goal_id": "g-6-1", "claimed_by": "bravo", "releasable": False,
            "age_minutes": 400.0, "hold_reasons": ["holder carrier live"], "title": "t"}
    gone = dict(held, goal_id="g-6-2", releasable=True)
    report = {"abandoned": [held, gone], "dead_holders": [], "authoritative": True,
              "team_state_readable": True, "scanned_goals": 5}
    monkeypatch.setenv("MIND_AGENT", "alpha")
    out = acc._route(report, Args, lr)
    assert [p["goal_id"] for p in out["routing_posted"]] == ["g-6-1"]
    # A mirror read shows the whole fleet abandoned (guard-980): it routes nothing.
    mirror = acc._route(dict(report, authoritative=False), Args, lr)
    assert mirror["routing_posted"] == [] and mirror["routing_eligible_count"] == 0


LANES = {"reclaim-defer-audit": "audit-deferred-defers.py",
         "human-blocked-defer-join": "human-blocked-defer-join.py",
         "dependency-cycle-check": "dependency-cycle-check.py",
         "hypothesis-terminal-goal-check": "hypothesis-terminal-goal-check.py",
         "locus-sweep": "locus-sweep.py",
         "abandoned-claim-check": "abandoned-claim-check.py"}


def test_every_named_lane_takes_the_flag_and_the_battery_passes_it_under_apply_only():
    db = _load("db_for_lane_routing", "precheck-deferrable-battery.py")
    by_name = {lane["name"]: lane for lane in db.LANES}
    for name, script in LANES.items():
        src = (SCRIPTS / script).read_text(encoding="utf-8")
        assert "_lr.add_arguments(" in src and "route_hits(" in src, script
        assert "--post-routing" in by_name[name]["apply_args"], name
        assert "--post-routing" not in by_name[name]["args"], name
    assert "stale_structured_count" in db._FINDS["reclaim-defer-audit"]["counts"]


def test_no_named_lane_body_still_asks_for_a_hand_posted_breadcrumb():
    digest = (PROJECT_ROOT / "core" / "config" / "aspirations-precheck-digest.md").read_text(
        encoding="utf-8")
    assert "Route by lane exactly as" not in digest
    assert "Route exactly as 0.5b.12" not in digest
    for script in ("audit-deferred-defers.sh --surface --post-routing",
                   "human-blocked-defer-join.sh --post-routing",
                   "dependency-cycle-check.sh --post-routing",
                   "hypothesis-terminal-goal-check.sh --post-routing",
                   "locus-sweep.sh --post-routing",
                   "abandoned-claim-check.sh --apply --post-routing"):
        assert script in digest, script
    assert "frozen {age}" not in digest
