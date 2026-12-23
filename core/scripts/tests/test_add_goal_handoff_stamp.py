"""test_add_goal_handoff_stamp.py — the write endpoints stamp the handoff fields.

The model used to type `handoff_from` and `handoff_created_at` into every
handoff goal by hand (aspirations-spark's Handoff Goal Protocol template), and
about half the time it did not (_goal_fields.py's census: handoff_to on 49
goals, handoff_created_at on 25). goal-selector criterion 13c needs that field for
the target's aging bonus and for the sender penalty, which fails open (0) on a
missing age, and the outbound aging escalation skips a goal without it.

Contracts pinned here (_goal_fields.stamp_handoff is the one definition):
  1. add-goal with a non-empty handoff_to stamps handoff_from = the filing
     agent and handoff_created_at = the goal's created_at.
  2. add-goal keeps explicit handoff_from / handoff_created_at (setdefault).
  3. add-goal with no handoff_to, or an empty one, stamps neither.
  4. The aspiration add stamps embedded goals the same way (parity, g-115-6599).
  5. update-goal handoff_to to a NEW target resets handoff_created_at to the
     write's moment and fills handoff_from only when the goal has none (it is
     the spec's author to pre-apply-consult-gate, which a re-route does not
     change).
  6. update-goal writing the same handoff_to, or clearing it, changes neither
     field (handoff-aging-check's re-route clears handoff_to and leaves both as
     the routing history).
  7. cmd_update_goal (the CLI twin, guard-742) does the same as 5.
  8. An empty agent leaves handoff_from unset (the HTTP endpoints resolve a
     missing X-Mind-Agent to "system", so this is pinned on the helper).

Pattern: DaemonFixture + direct HTTP POST, as in
test_add_goal_filed_by_agent_stamp.py. intended_agent is set explicitly so the
capability-route gate (Phase D) does not consult the box's roster.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
CLI_PATH = CORE_SCRIPTS / "aspirations.py"
sys.path.insert(0, str(CORE_SCRIPTS))

from _daemon_fixture import DaemonFixture  # noqa: E402
from _goal_fields import stamp_handoff  # noqa: E402

OLD = "2026-07-01T00:00:00"


def _goal(gid=None, **extra) -> dict:
    g = {
        "title": f"Apply: handoff stamp fixture {gid or extra.get('title', '')}",
        "description": "handoff stamp regression",
        "status": "pending",
        "priority": "MEDIUM",
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive",
        "participants": ["agent"],
        "intended_agent": "either",
    }
    if gid:
        g["id"] = gid
    g.update(extra)
    return g


def _make_world(tmp: Path, seeds=()) -> Path:
    world = tmp / "world"
    world.mkdir()
    asp = {
        "id": "asp-100", "title": "handoff stamp regression",
        "motivation": "Test handoff field stamping", "scope": "project",
        "priority": "MEDIUM", "status": "active",
        "created": "2026-05-01T00:00:00", "goals": list(seeds),
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    agent_dir = tmp / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _post(port: int, path: str, query: dict, body, agent="alpha"):
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _add_goal(port, body):
    return _post(port, "/v1/aspirations/add-goal",
                 {"asp_id": "asp-100", "source": "world"}, body)


def _update(port, goal_id, field, value):
    return _post(port, "/v1/aspirations/update-goal",
                 {"id": goal_id, "field": field, "source": "world"}, value)


def _stored(world: Path, *, title=None, gid=None) -> dict | None:
    for line in (world / "aspirations.jsonl").read_text(
            encoding="utf-8").splitlines():
        if not line.strip():
            continue
        for g in json.loads(line).get("goals", []):
            if (title and g.get("title") == title) or (gid and g.get("id") == gid):
                return g
    return None


# -- add-goal -----------------------------------------------------------------

def test_add_goal_with_handoff_to_stamps_both():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            body = _goal(title="Apply: routed to zeta", handoff_to="zeta")
            status, out = _add_goal(df.port, body)
            assert status == 200, f"add-goal status={status}; body={out!r}"
            g = _stored(world, title=body["title"])
            assert g is not None, out
            assert g.get("handoff_from") == "alpha", g
            assert g.get("handoff_created_at") == g.get("created_at"), g
            assert g.get("handoff_created_at"), g


def test_add_goal_keeps_explicit_handoff_fields():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            body = _goal(title="Apply: explicit handoff fields", handoff_to="zeta",
                         handoff_from="bravo", handoff_created_at=OLD)
            status, out = _add_goal(df.port, body)
            assert status == 200, f"add-goal status={status}; body={out!r}"
            g = _stored(world, title=body["title"])
            assert g is not None, out
            assert g.get("handoff_from") == "bravo", g
            assert g.get("handoff_created_at") == OLD, g


def test_add_goal_without_handoff_to_stamps_neither():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            plain = _goal(title="Investigate: no handoff")
            empty = _goal(title="Investigate: empty handoff", handoff_to="")
            for body in (plain, empty):
                status, out = _add_goal(df.port, body)
                assert status == 200, f"add-goal status={status}; body={out!r}"
                g = _stored(world, title=body["title"])
                assert g is not None, out
                # positive control: the add-time stamps did run on this goal
                assert g.get("filed_by_agent") == "alpha", g
                assert "handoff_from" not in g, g
                assert "handoff_created_at" not in g, g


def test_aspiration_add_stamps_embedded_handoff_goals():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            routed = _goal(title="Apply: embedded routed goal", handoff_to="zeta")
            plain = _goal(title="Investigate: embedded plain goal")
            asp = {"title": "Embedded handoff", "motivation": "bulk path",
                   "scope": "project", "priority": "MEDIUM", "status": "active",
                   "origin_signal": "user_directive", "goals": [routed, plain]}
            status, out = _post(df.port, "/v1/aspirations/add",
                                {"source": "world"}, asp)
            assert status == 200, f"add status={status}; body={out!r}"
            g = _stored(world, title=routed["title"])
            assert g is not None, out
            assert g.get("handoff_from") == "alpha", g
            assert g.get("handoff_created_at") == g.get("created_at"), g
            p = _stored(world, title=plain["title"])
            assert p is not None and "handoff_created_at" not in p, p


# -- update-goal (daemon) ------------------------------------------------------

def test_update_reroute_resets_clock_and_keeps_author():
    seed = _goal("g-100-01", handoff_to="bravo", handoff_from="charlie",
                 handoff_created_at=OLD)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [seed])
        with DaemonFixture(world) as df:
            status, out = _update(df.port, "g-100-01", "handoff_to", "zeta")
            assert status == 200, f"update status={status}; body={out!r}"
            g = _stored(world, gid="g-100-01")
            assert g["handoff_to"] == "zeta", g
            assert g["handoff_created_at"] != OLD, g
            assert g["handoff_created_at"] == g["last_modified"], g
            assert g["handoff_from"] == "charlie", (
                "a re-route must not rewrite the spec's author", g)


def test_update_first_handoff_stamps_both():
    seed = _goal("g-100-01")
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [seed])
        with DaemonFixture(world) as df:
            status, out = _update(df.port, "g-100-01", "handoff_to", "zeta")
            assert status == 200, f"update status={status}; body={out!r}"
            g = _stored(world, gid="g-100-01")
            assert g["handoff_from"] == "alpha", g
            assert g["handoff_created_at"] == g["last_modified"], g


def test_update_same_target_or_clear_changes_nothing():
    seed = _goal("g-100-01", handoff_to="bravo", handoff_from="charlie",
                 handoff_created_at=OLD)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [seed])
        with DaemonFixture(world) as df:
            status, out = _update(df.port, "g-100-01", "handoff_to", "bravo")
            assert status == 200, f"update status={status}; body={out!r}"
            g = _stored(world, gid="g-100-01")
            assert g["handoff_created_at"] == OLD, g
            assert g["handoff_from"] == "charlie", g
            # positive control: the write itself landed
            assert g.get("last_modified"), g

            status, out = _update(df.port, "g-100-01", "handoff_to", None)
            assert status == 200, f"update status={status}; body={out!r}"
            g = _stored(world, gid="g-100-01")
            assert g["handoff_to"] is None, g
            assert g["handoff_created_at"] == OLD, g
            assert g["handoff_from"] == "charlie", g


# -- update-goal (CLI twin, guard-742) ----------------------------------------

def test_cli_update_goal_reroute_resets_clock():
    seed = _goal("g-100-01", handoff_to="bravo", handoff_created_at=OLD)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [seed])
        (Path(tmpd) / "meta").mkdir()
        env = dict(os.environ)
        # STORAGE_BACKEND=local is mandatory (guard-955); META and AGENT_DIR keep
        # every side write (history, changelog, gate log) inside the tmp dir.
        env["STORAGE_BACKEND"] = "local"
        env["MIND_WORLD"] = str(world)
        env["MIND_META"] = str(Path(tmpd) / "meta")
        env["MIND_AGENT_DIR"] = str(Path(tmpd) / "alpha")
        env["MIND_AGENT"] = "alpha"
        env.pop("MIND_SID", None)
        res = subprocess.run(
            [sys.executable, str(CLI_PATH), "update-goal", "g-100-01",
             "handoff_to", "zeta"],
            capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT),
            timeout=120)
        assert res.returncode == 0, (res.returncode, res.stderr[-2000:])
        g = _stored(world, gid="g-100-01")
        assert g["handoff_to"] == "zeta", g
        assert g["handoff_created_at"] == g["last_modified"] != OLD, g
        assert g["handoff_from"] == "alpha", g


# -- the shared helper ----------------------------------------------------------

def test_helper_empty_agent_leaves_handoff_from_unset():
    g = {"handoff_to": "zeta", "created_at": OLD}
    assert stamp_handoff(g, "", OLD) is True
    assert g["handoff_created_at"] == OLD
    assert "handoff_from" not in g

    g = {"handoff_to": "zeta"}
    assert stamp_handoff(g, "", "2026-07-02T00:00:00", replaced="bravo") is True
    assert "handoff_from" not in g


def test_helper_whitespace_target_is_no_handoff():
    g = {"handoff_to": "   "}
    assert stamp_handoff(g, "alpha", OLD) is False
    assert g == {"handoff_to": "   "}
